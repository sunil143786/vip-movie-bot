"""Single Biisal-style history index worker with durable PostgreSQL checkpoints.

The controller confirms bot-owner/channel authorization before creating a job.
It uses the existing bot-token MTProto session, never a personal session.
"""
import asyncio
import logging
import os
import time

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from index_wizard import classify_message


async def history_worker(c, first, last, sql, channel, log_channel, access, admin_id, send_log, job, progress_message=None):
    counts = dict(fetched=0, saved=0, duplicates=0, missing=0, nonmedia=0, unsupported=0, errors=0)
    cursor = first
    started = time.monotonic()
    last_update = -100.0
    failure = ""
    paused = False
    stopped = False
    cancelled_by_shutdown = False
    progress = progress_message
    log_progress = None
    mt = None
    connected = False

    def should_stop():
        return c.bot_data.get("index_stop") or c.bot_data.get("index_job") != job

    async def wait_interruptibly(seconds):
        end = time.monotonic() + seconds
        while not should_stop() and time.monotonic() < end:
            await asyncio.sleep(min(1, max(0, end-time.monotonic())))

    async def progress_update(final=False):
        nonlocal progress, log_progress, last_update
        now = time.monotonic()
        if not final and now-last_update < 6:
            return
        last_update = now
        elapsed = int(now-started)
        if not final:
            state = "INDEXING"
        elif cursor > last:
            state = "INDEXING COMPLETE"
        elif paused:
            state = "INDEXING PAUSED"
        elif stopped:
            state = "INDEXING CANCELLED"
        else:
            state = "INDEXING INTERRUPTED"
        message = (
            f"📂 {state}\n\nChannel: {channel}\n"
            f"Messages checked: {min(last-first+1,max(0,cursor-first))}/{last-first+1}\n"
            f"Messages fetched: {counts['fetched']}\n"
            f"Files saved: {counts['saved']}\n"
            f"Duplicate files skipped: {counts['duplicates']}\n"
            f"Deleted / missing messages skipped: {counts['missing']}\n"
            f"Non-media messages skipped: {counts['nonmedia']}\n"
            f"Unsupported media skipped: {counts['unsupported']}\n"
            f"Errors: {counts['errors']}\n"
            f"Next message ID: {cursor}\n"
            f"Time taken: {elapsed//3600}h {(elapsed%3600)//60}m {elapsed%60}s"
        )
        if failure:
            message += "\nIssue: "+failure
        if final and paused:
            keyboard = [[InlineKeyboardButton("▶ Resume",callback_data=f"ixctl:resume:{job}"),
                         InlineKeyboardButton("❌ Cancel",callback_data=f"ixctl:cancel:{job}")]]
        elif not final:
            keyboard = [[InlineKeyboardButton("⏸ Pause",callback_data=f"ixctl:pause:{job}"),
                         InlineKeyboardButton("❌ Cancel",callback_data=f"ixctl:cancel:{job}")]]
        else:
            keyboard = []
        markup = InlineKeyboardMarkup(keyboard) if keyboard else None

        # Edit the YES confirmation message in the owner's private chat.
        try:
            if progress:
                await progress.edit_text(message,reply_markup=markup)
            else:
                progress = await c.bot.send_message(admin_id,message,reply_markup=markup)
        except Exception:
            logging.warning("Private index progress update failed")

        # A separate log-channel mirror is optional; private progress never depends on it.
        if log_channel and str(log_channel)!=str(admin_id):
            try:
                if log_progress:
                    await log_progress.edit_text(message,reply_markup=markup)
                else:
                    log_progress = await c.bot.send_message(int(log_channel),message,reply_markup=markup)
            except Exception:
                logging.warning("Log channel index progress update failed")

    try:
        from pyrogram import Client
        from pyrogram.errors import FloodWait
        api_id = os.getenv("API_ID","").strip()
        api_hash = os.getenv("API_HASH","").strip()
        if not api_id.isascii() or not api_id.isdecimal() or not api_hash:
            raise ValueError("MTProto credentials unavailable")
        if not str(channel).startswith("-100") or not str(channel)[1:].isdigit():
            raise ValueError("Invalid channel ID")
        await progress_update()
        if should_stop():
            stopped=True
            return
        mt=Client("vj-bot-history",api_id=int(api_id),api_hash=api_hash,
                  bot_token=os.environ["BOT_TOKEN"],in_memory=True,no_updates=True)
        await mt.start()
        connected=True

        # Scan the exact inclusive message-ID range in batches, including deleted IDs.
        while cursor <= last:
            if should_stop():
                stopped=True
                break
            end=min(cursor+99,last)
            requested=list(range(cursor,end+1))
            messages=None
            for attempt in range(4):
                if should_stop():
                    stopped=True
                    break
                try:
                    messages=await mt.get_messages(int(channel),requested)
                    break
                except FloodWait as exc:
                    counts["errors"]+=1
                    await wait_interruptibly(max(1,int(exc.value)+1))
                except Exception as exc:
                    counts["errors"]+=1
                    failure=type(exc).__name__
                    logging.warning("History fetch batch failed: %s",failure)
                    await wait_interruptibly(min(30,2**attempt))
            if stopped or should_stop():
                stopped=True
                break
            if messages is None:
                failure=failure or "Fetch retry limit"
                break
            if not isinstance(messages,(list,tuple)):
                messages=[messages]
            # Look up results by message ID, so omitted IDs are counted as missing.
            by_id={getattr(msg,"id",None):msg for msg in messages if msg is not None}
            values=[]
            for mid in requested:
                msg=by_id.get(mid)
                status,media,kind=classify_message(msg)
                if status=="missing":
                    counts["missing"]+=1
                    continue
                counts["fetched"]+=1
                if status!="supported":
                    counts[status]+=1
                    continue
                caption=(getattr(msg,"caption",None) or "").strip()
                name=getattr(media,"file_name",None) or (caption.splitlines()[0] if caption else "")
                fid=getattr(media,"file_id",None)
                unique=getattr(media,"file_unique_id",None)
                if not name or not fid or not unique:
                    counts["unsupported"]+=1
                    continue
                values.append((name,caption,fid,kind,access,unique,getattr(media,"file_size",None)))
            if values:
                columns=[[row[i] for row in values] for i in range(7)]
                results=sql(
                    "INSERT INTO catalogue(name,description,file_id,kind,access,unique_file_id,file_size) "
                    "SELECT * FROM unnest(%s::text[],%s::text[],%s::text[],%s::text[],"
                    "%s::text[],%s::text[],%s::bigint[]) "
                    "ON CONFLICT(unique_file_id) DO NOTHING RETURNING id",columns)
                counts["saved"]+=len(results)
                counts["duplicates"]+=len(values)-len(results)
            # Checkpoint advancement always follows successful inserts.
            cursor=end+1
            sql("UPDATE index_checkpoint SET next_id=%s WHERE id=1 AND job_key=%s",(cursor,job))
            failure=""
            await progress_update()
            await wait_interruptibly(0.5)
    except asyncio.CancelledError:
        cancelled_by_shutdown=True
        raise
    except Exception as exc:
        counts["errors"]+=1
        failure=type(exc).__name__
        logging.warning("History index interrupted: %s",failure)
    finally:
        if mt is not None and connected:
            try:
                await mt.stop()
            except Exception:
                logging.warning("MTProto stop failed")
        if not cancelled_by_shutdown:
            try:
                if cursor>last:
                    sql("UPDATE index_checkpoint SET resume_enabled=FALSE,paused=FALSE WHERE id=1 AND job_key=%s",(job,))
                elif not stopped:
                    # A failed batch can safely be retried from the persisted checkpoint.
                    sql("UPDATE index_checkpoint SET resume_enabled=FALSE,paused=TRUE WHERE id=1 AND job_key=%s",(job,))
                rows=sql("SELECT paused FROM index_checkpoint WHERE id=1 AND job_key=%s",(job,))
                paused=bool(rows and rows[0][0])
            except Exception:
                logging.warning("Unable to finalize index checkpoint")
            await progress_update(final=True)
        if c.bot_data.get("index_job")==job:
            c.bot_data.pop("index_job",None)
            c.bot_data["index_running"]=False
            c.bot_data.pop("resume_task",None)
