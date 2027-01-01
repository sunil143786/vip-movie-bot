"""Single Biisal-style history index worker with durable PostgreSQL checkpoints.

The controller confirms bot-owner/channel authorization before creating a job.
Uses bot-token MTProto when configured, otherwise authorized Bot API forwards.
Never uses a personal session or bypasses protected content.
"""
import asyncio
import logging
import os
import re
import time

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from index_wizard import classify_message

MTPROTO_BATCH_SIZE = 100
MTPROTO_BATCH_DELAY = 2.0
PROGRESS_INTERVAL = 20.0

class ProgressTarget:
    """One chat message, with independent backoff and deleted-message recovery."""
    def __init__(self, bot, chat_id, message=None):
        self.bot=bot
        self.chat_id=chat_id
        self.message=message
        self.retry_at=0.0
        self.last_warning=0.0

    async def update(self,text,markup):
        from telegram.error import BadRequest, Forbidden, RetryAfter
        now=time.monotonic()
        if now<self.retry_at:return
        try:
            if self.message:
                try:
                    await asyncio.wait_for(self.message.edit_text(text,reply_markup=markup),timeout=8)
                    return
                except BadRequest as exc:
                    detail=str(exc).casefold()
                    if "message is not modified" in detail:return
                    if not any(word in detail for word in ("message to edit not found","message can't be edited","message can not be edited","message_id_invalid")):
                        raise
                    # A cleanup job or user may have removed the original confirmation.
                    self.message=None
            self.message=await asyncio.wait_for(self.bot.send_message(int(self.chat_id),text,reply_markup=markup),timeout=8)
        except RetryAfter as exc:
            value=exc.retry_after
            seconds=value.total_seconds() if hasattr(value,"total_seconds") else float(value)
            self.retry_at=time.monotonic()+max(1,seconds+1)
        except Exception as exc:
            self.retry_at=time.monotonic()+(300 if isinstance(exc,Forbidden) else 60)
            if not self.last_warning or now-self.last_warning>=300:
                logging.warning("Index progress unavailable (%s); indexing checkpoint unaffected",type(exc).__name__)
                self.last_warning=now



def thumbnail_file_id(media):
    """Choose a valid attached still thumbnail, never the full media ID."""
    candidates=list(getattr(media,"thumbs",None) or [])
    direct=getattr(media,"thumbnail",None)
    if direct is not None:candidates.append(direct)
    valid=[]
    for thumb in candidates:
        fid=getattr(thumb,"file_id",None)
        size=getattr(thumb,"file_size",None)
        if isinstance(size,int) and size>512*1024:continue
        if isinstance(fid,str) and re.fullmatch(r"[A-Za-z0-9_-]{10,1024}",fid) and fid!=getattr(media,"file_id",None):
            valid.append(thumb)
    chosen=max(valid,key=lambda t:(getattr(t,"width",0) or 0)*(getattr(t,"height",0) or 0),default=None)
    return getattr(chosen,"file_id",None)


async def history_worker(c, first, last, sql, channel, log_channel, access, admin_id, send_log, job, progress_message=None, transport=None, save_catalogue=None, record_failure=None, include_source_message_id=False):
    counts = dict(fetched=0, saved=0, duplicates=0, missing=0, nonmedia=0, unsupported=0, errors=0)
    cursor = first
    started = time.monotonic()
    last_update = -100.0
    failure = ""
    paused = False
    stopped = False
    cancelled_by_shutdown = False
    progress = ProgressTarget(c.bot,admin_id,progress_message)
    log_progress = ProgressTarget(c.bot,log_channel) if log_channel and str(log_channel)!=str(admin_id) else None
    mt = None
    connected = False
    api_id=os.getenv("API_ID","").strip()
    api_hash=os.getenv("API_HASH","").strip()
    has_credentials=bool(api_id.isascii() and api_id.isdecimal() and int(api_id)>0 and api_hash)
    transport=transport or ("mtproto" if has_credentials else "botapi")

    def should_stop():
        return c.bot_data.get("index_stop") or c.bot_data.get("index_job") != job

    async def wait_interruptibly(seconds):
        end = time.monotonic() + seconds
        while not should_stop() and time.monotonic() < end:
            await asyncio.sleep(min(1, max(0, end-time.monotonic())))

    async def progress_update(final=False):
        nonlocal last_update
        now = time.monotonic()
        if not final and now-last_update < PROGRESS_INTERVAL:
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
            f"📂 {state}\n\nChannel: {channel}\nMode: {'Bot API (no API keys)' if transport=='botapi' else 'MTProto'}\n"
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
        checked=max(0,min(last-first+1,cursor-first))
        rate=checked/max(now-started,0.001)
        if checked and elapsed and not final:
            remaining=int(max(0,last-cursor+1)/rate)
            message += f"\nSpeed: {rate:.1f} messages/sec | ETA: {remaining//60}m {remaining%60}s"
        if failure:
            message += "\nIssue: "+failure
        if final and paused:
            keyboard = [[InlineKeyboardButton("▶ Resume",callback_data=f"ixctl:resume:{job}"),
                         InlineKeyboardButton("❌ Cancel",callback_data=f"ixctl:cancel:{job}")]]
        elif final and failure and record_failure is not None and not stopped:
            keyboard = [[InlineKeyboardButton("⏸ Pause",callback_data=f"ixctl:pause:{job}"), InlineKeyboardButton("❌ Cancel",callback_data=f"ixctl:cancel:{job}")]]
        elif not final:
            keyboard = [[InlineKeyboardButton("⏸ Pause",callback_data=f"ixctl:pause:{job}"),
                         InlineKeyboardButton("❌ Cancel",callback_data=f"ixctl:cancel:{job}")]]
        else:
            keyboard = []
        markup = InlineKeyboardMarkup(keyboard) if keyboard else None

        # Private and log messages are best-effort and must not block indexing.
        await asyncio.gather(progress.update(message,markup),*( [log_progress.update(message,markup)] if log_progress else []))

    def catalogue_row(msg,source_message_id=None):
        status,media,kind=classify_message(msg)
        if status=="missing":
            counts["missing"]+=1
            return None
        counts["fetched"]+=1
        if status!="supported":
            counts[status]+=1
            return None
        caption=(getattr(msg,"caption",None) or "").strip()
        name=getattr(media,"file_name",None) or (caption.splitlines()[0] if caption else "")
        fid=getattr(media,"file_id",None)
        unique=getattr(media,"file_unique_id",None)
        if not name or not fid or not unique:
            counts["unsupported"]+=1
            return None
        row=(name,caption,fid,kind,access,unique,getattr(media,"file_size",None),thumbnail_file_id(media))
        return row+(source_message_id,) if include_source_message_id and save_catalogue is not None else row

    # Reuse the batch input for both globally deduplicated catalogue rows and
    # per-channel observations (even when a file was already indexed elsewhere).
    input_sql=("SELECT * FROM unnest(%s::text[],%s::text[],%s::text[],%s::text[],"
               "%s::text[],%s::text[],%s::bigint[],%s::text[]) AS v(name,description,file_id,kind,access,unique_file_id,file_size,thumbnail_file_id)")
    insert_sql=("INSERT INTO catalogue(name,description,file_id,kind,access,unique_file_id,file_size,thumbnail_file_id) "
                "SELECT v.* FROM batch v WHERE EXISTS (SELECT 1 FROM checkpoint) "
                "ON CONFLICT(unique_file_id) DO NOTHING RETURNING id")
    track_sql=("INSERT INTO catalogue_channel_files(channel_id,unique_file_id) "
               "SELECT DISTINCT %s::bigint,v.unique_file_id FROM batch v WHERE EXISTS (SELECT 1 FROM checkpoint) "
               "ON CONFLICT DO NOTHING")

    repair_sql=("UPDATE catalogue c SET thumbnail_file_id=v.thumbnail_file_id FROM "
                "(SELECT DISTINCT ON (unique_file_id) unique_file_id,thumbnail_file_id FROM batch "
                "WHERE thumbnail_file_id IS NOT NULL ORDER BY unique_file_id,thumbnail_file_id) v "
                "WHERE c.unique_file_id=v.unique_file_id AND c.thumbnail_file_id IS NULL "
                "AND EXISTS (SELECT 1 FROM checkpoint)")

    def save_rows(values):
        if not values:
            return
        if save_catalogue is not None:
            # A separate catalogue backend owns the data. Check job ownership
            # first, and only advance the cursor after an acknowledged save.
            if not sql("SELECT id FROM index_checkpoint WHERE id=1 AND job_key=%s", (job,)):
                raise RuntimeError("Index checkpoint no longer active")
            saved=len(save_catalogue(values,int(channel)))
            counts["saved"]+=saved
            counts["duplicates"]+=len(values)-saved
            return
        columns=[[row[i] for row in values] for i in range(8)]
        results=sql(
            "WITH checkpoint AS (SELECT id FROM index_checkpoint WHERE id=1 AND job_key=%s), "
            "batch AS ("+input_sql+"), inserted AS ("+insert_sql+"), tracked AS ("+track_sql+"), repaired AS ("+repair_sql+") "
            "SELECT id FROM inserted",(job,*columns,int(channel)))
        counts["saved"]+=len(results)
        counts["duplicates"]+=len(values)-len(results)

    async def save_mtproto_batch(values,next_id):
        # The Mongo writer is idempotent across a crash between databases.
        # Checkpoint advances only after Mongo acknowledges every document.
        if save_catalogue is not None:
            await asyncio.to_thread(save_rows,values)
            result=await asyncio.to_thread(sql,
                "UPDATE index_checkpoint SET next_id=%s WHERE id=1 AND job_key=%s RETURNING id",
                (next_id,job))
            if not result:
                raise RuntimeError("Index checkpoint no longer active")
            return
        # One transaction for inserts, source observations and checkpoint.
        # An old/replaced job must not write data or advance a newer checkpoint.
        columns=[[row[i] for row in values] for i in range(8)]
        query=(
            "WITH checkpoint AS (UPDATE index_checkpoint SET next_id=%s "
            "WHERE id=1 AND job_key=%s RETURNING id), "
            "batch AS ("+input_sql+"), inserted AS ("+insert_sql+"), tracked AS ("+track_sql+"), repaired AS ("+repair_sql+") "
            "SELECT (SELECT count(*) FROM checkpoint),(SELECT count(*) FROM inserted)"
        )
        result=await asyncio.to_thread(sql,query,(next_id,job,*columns,int(channel)))
        if not result or result[0][0]!=1:
            raise RuntimeError("Index checkpoint no longer active")
        saved=result[0][1]
        counts["saved"]+=saved
        counts["duplicates"]+=len(values)-saved

    async def remove_temporary(message):
        mid=getattr(message,"message_id",0)
        if not mid:
            return
        try:
            await c.bot.delete_message(chat_id=admin_id,message_id=mid)
        except Exception:
            # Retry only our own temporary message in the private admin chat.
            try:
                sql("INSERT INTO pending_deletes VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",(admin_id,mid,int(time.time())))
            except Exception:
                logging.warning("Temporary index forward could not be scheduled for cleanup")

    async def scan_botapi():
        nonlocal cursor, failure, stopped
        from telegram.error import BadRequest,Forbidden,RetryAfter
        # The Bot API cannot read chat history directly. For the authorized channel,
        # forward one known message ID into the bot owner's PRIVATE chat, read the
        # returned Message metadata, and delete only the temporary forward.
        while cursor<=last:
            if should_stop():
                stopped=True
                break
            temporary=None
            skipped=False
            for attempt in range(4):
                if should_stop():
                    stopped=True
                    break
                try:
                    temporary=await c.bot.forward_message(
                        chat_id=admin_id,from_chat_id=int(channel),message_id=cursor,
                        disable_notification=True)
                    break
                except RetryAfter as exc:
                    counts["errors"]+=1
                    delay=exc.retry_after
                    seconds=delay.total_seconds() if hasattr(delay,"total_seconds") else float(delay)
                    failure="Telegram rate limit; waiting before retry"
                    await progress_update()
                    await wait_interruptibly(max(1,seconds+1))
                except Forbidden:
                    counts["errors"]+=1
                    failure="Bot API access denied; check channel and bot permissions"
                    break
                except BadRequest as exc:
                    error=str(exc).casefold()
                    if "message to forward not found" in error or "message_id_invalid" in error or "message not found" in error:
                        counts["missing"]+=1
                        skipped=True
                    elif any(phrase in error for phrase in ("message can't be forwarded","message cannot be forwarded","message can not be forwarded","protected content","message is protected")):
                        counts["unsupported"]+=1
                        skipped=True
                    else:
                        counts["errors"]+=1
                        failure="Bot API rejected the forward; check channel access"
                    break
                except Exception as exc:
                    counts["errors"]+=1
                    failure=type(exc).__name__
                    await wait_interruptibly(min(15,2**attempt))
            if temporary is None and not skipped:
                if should_stop():
                    stopped=True
                else:
                    failure=failure or "Forward retry limit"
                break
            if temporary is not None:
                try:
                    if getattr(temporary,"message_id",0)<=0:
                        raise ValueError("Forward not ready")
                    row=catalogue_row(temporary,cursor)
                    if row:
                        await asyncio.to_thread(save_rows,[row])
                finally:
                    await remove_temporary(temporary)
            # Complete or definitive skip: checkpoint is advanced only after DB save.
            next_cursor=cursor+1
            result=await asyncio.to_thread(sql,"UPDATE index_checkpoint SET next_id=%s WHERE id=1 AND job_key=%s RETURNING id",(next_cursor,job))
            if not result:
                raise RuntimeError("Index checkpoint no longer active")
            cursor=next_cursor
            failure=""
            await progress_update()
            await wait_interruptibly(1.15)

    try:
        if not str(channel).startswith("-100") or not str(channel)[1:].isdigit():
            raise ValueError("Invalid channel ID")
        await progress_update()
        if should_stop():
            stopped=True
            return
        if transport=="botapi":
            await scan_botapi()
            return
        if transport!="mtproto" or not has_credentials:
            failure="MTProto credentials unavailable; resume privately to confirm Bot API mode"
            counts["errors"]+=1
            return
        from pyrogram import Client
        from pyrogram.errors import FloodWait
        mt=Client("jk-bot-history",api_id=int(api_id),api_hash=api_hash,
                  bot_token=os.environ["BOT_TOKEN"],in_memory=True,no_updates=True,sleep_threshold=0)
        await mt.start()
        connected=True

        batch_delay=MTPROTO_BATCH_DELAY
        # Scan the exact inclusive message-ID range in batches, including deleted IDs.
        while cursor <= last:
            if should_stop():
                stopped=True
                break
            end=min(cursor+MTPROTO_BATCH_SIZE-1,last)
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
                    # Never circumvent Telegram FloodWait. Back off subsequent batches too,
                    # otherwise every successful batch can trigger another immediate flood.
                    seconds=max(1,int(exc.value)+1)
                    batch_delay=max(batch_delay,min(60.0,seconds))
                    failure=f"Telegram rate limit; waiting {seconds}s before retry"
                    logging.info("History index waiting %ss; checkpoint remains at %s",seconds,cursor)
                    await progress_update()
                    await wait_interruptibly(seconds)
                    if attempt==3:counts["errors"]+=1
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
                row=catalogue_row(by_id.get(mid),mid)
                if row:
                    values.append(row)
            await save_mtproto_batch(values,end+1)
            # Advance only after the transaction commits successfully.
            cursor=end+1
            failure=""
            await progress_update()
            if cursor<=last:
                await wait_interruptibly(batch_delay)
                batch_delay=max(MTPROTO_BATCH_DELAY,batch_delay*0.9)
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
                await asyncio.wait_for(mt.stop(),timeout=20)
            except Exception:
                logging.warning("MTProto stop failed")
        if not cancelled_by_shutdown:
            try:
                if cursor>last:
                    await asyncio.to_thread(sql,"UPDATE index_checkpoint SET resume_enabled=FALSE,paused=FALSE WHERE id=1 AND job_key=%s",(job,))
                elif not stopped:
                    # Keep automatic retries enabled in Mongo; manual controls remain authoritative.
                    if record_failure is not None:
                        await asyncio.to_thread(record_failure,job,failure or "Index interrupted")
                        logging.warning("History index will retry saved checkpoint: %s",failure or "Index interrupted")
                    else:
                        await asyncio.to_thread(sql,"UPDATE index_checkpoint SET resume_enabled=FALSE,paused=TRUE WHERE id=1 AND job_key=%s",(job,))
                rows=await asyncio.to_thread(sql,"SELECT paused FROM index_checkpoint WHERE id=1 AND job_key=%s",(job,))
                paused=bool(rows and rows[0][0])
            except Exception:
                logging.warning("Unable to finalize index checkpoint")
            await progress_update(final=True)
        if c.bot_data.get("index_job")==job:
            c.bot_data.pop("index_job",None)
            c.bot_data["index_running"]=False
            c.bot_data.pop("resume_task",None)

