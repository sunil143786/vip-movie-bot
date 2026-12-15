"""Index owned or licensed channel media using Telegram MTProto bot access."""
import asyncio
import logging
import os
import time

from telegram import InlineKeyboardButton, InlineKeyboardMarkup


async def history_worker(c, first, last, sql, channel, log_channel, access, admin_id, send_log):
    from pyrogram import Client
    from pyrogram.errors import FloodWait

    fetched = saved = duplicates = missing = nonmedia = errors = 0
    cursor = first
    progress = None
    last_update = 0.0
    failure = ""
    paused = False

    async def progress_update(final=False):
        nonlocal progress, last_update
        if not log_channel:
            return
        now = time.monotonic()
        if not final and now - last_update < 8:
            return
        last_update = now
        status = ("PAUSED" if paused else "COMPLETE" if cursor > last else "STOPPED") if final else "RUNNING"
        message = (
            f"⚡ VJ • SMART INDEXER | {status}\n\n"
            f"Message IDs checked: {max(0, cursor-first)}/{last-first+1}\n"
            f"Total messages fetched: {fetched}\nFiles saved: {saved}\n"
            f"Duplicate files skipped: {duplicates}\nMissing IDs skipped: {missing}\n"
            f"Non-media skipped: {nonmedia}\nErrors: {errors}\nNext ID: {cursor}"
        )
        if failure:
            message += "\nIssue: " + failure[:160]
        if final and paused:
            buttons = [[InlineKeyboardButton("▶ Resume Indexing", callback_data="ixresume")],
                       [InlineKeyboardButton("❌ Cancel", callback_data="ixcancel")]]
        elif final:
            buttons = []
        else:
            buttons = [[InlineKeyboardButton("⏸ Pause", callback_data="ixpause"),
                        InlineKeyboardButton("❌ Cancel", callback_data="ixcancel")]]
        markup = InlineKeyboardMarkup(buttons) if buttons else None
        try:
            if progress:
                await progress.edit_text(message, reply_markup=markup)
            else:
                progress = await c.bot.send_message(int(log_channel), message, reply_markup=markup)
                c.bot_data["index_progress_id"] = progress.message_id
        except Exception:
            logging.warning("Unable to edit index progress")

    try:
        api_id = os.getenv("API_ID", "").strip()
        api_hash = os.getenv("API_HASH", "").strip()
        if not api_id.isdecimal() or not api_hash:
            failure = "Configure API_ID and API_HASH on Koyeb."
            errors += 1
            sql("UPDATE index_checkpoint SET resume_enabled=FALSE WHERE id=1")
            await c.bot.send_message(admin_id, failure)
            return
        if not channel or not channel.lstrip("-").isdigit():
            failure = "Invalid INDEX_CHANNEL_ID"
            errors += 1
            sql("UPDATE index_checkpoint SET resume_enabled=FALSE WHERE id=1")
            return

        sql("INSERT INTO index_checkpoint(id,channel,next_id,last_id,resume_enabled,paused) "
            "VALUES (1,%s,%s,%s,TRUE,FALSE) "
            "ON CONFLICT(id) DO UPDATE SET channel=EXCLUDED.channel,"
            "next_id=EXCLUDED.next_id,last_id=EXCLUDED.last_id,"
            "resume_enabled=TRUE,paused=FALSE", (channel, first, last))
        await progress_update()
        # A bot-token MTProto session: no personal Telegram account or SESSION_STRING.
        mt = Client("vj-bot-history", api_id=int(api_id), api_hash=api_hash,
                    bot_token=os.environ["BOT_TOKEN"], in_memory=True, no_updates=True)
        await mt.start()
        try:
            while cursor <= last:
                if c.bot_data.get("index_stop"):
                    paused = bool(sql("SELECT paused FROM index_checkpoint WHERE id=1")[0][0])
                    break
                end = min(cursor+99, last)
                ids = list(range(cursor, end+1))
                messages = None
                for attempt in range(4):
                    try:
                        messages = await mt.get_messages(int(channel), ids)
                        break
                    except FloodWait as exc:
                        await asyncio.sleep(max(1, int(exc.value)+1))
                    except Exception as exc:
                        errors += 1
                        failure = type(exc).__name__
                        logging.warning("MTProto history batch failed: %s", failure)
                        await asyncio.sleep(min(30, 2**attempt))
                if messages is None:
                    await send_log(c, f"Index fetch interrupted at ID {cursor} ({failure or 'retry limit'}); use /indexresume.")
                    break
                if not isinstance(messages, (list, tuple)):
                    messages = [messages]
                values = []
                for msg in messages:
                    if msg is None or getattr(msg, "empty", False):
                        missing += 1
                        continue
                    fetched += 1
                    video = getattr(msg, "video", None)
                    media = video or getattr(msg, "document", None)
                    if media is None:
                        nonmedia += 1
                        continue
                    caption = (getattr(msg, "caption", None) or "").strip()
                    name = getattr(media, "file_name", None) or (caption.splitlines()[0] if caption else "")
                    file_id = getattr(media, "file_id", None)
                    unique = getattr(media, "file_unique_id", None)
                    if not name or not file_id or not unique:
                        nonmedia += 1
                        continue
                    values.append((name, caption, file_id, "video" if video else "document",
                                   access, unique, getattr(media, "file_size", None)))
                if values:
                    columns = [[row[i] for row in values] for i in range(7)]
                    results = sql(
                        "INSERT INTO catalogue(name,description,file_id,kind,access,unique_file_id,file_size) "
                        "SELECT * FROM unnest(%s::text[],%s::text[],%s::text[],%s::text[],"
                        "%s::text[],%s::text[],%s::bigint[]) "
                        "ON CONFLICT(unique_file_id) DO NOTHING RETURNING id", columns)
                    saved += len(results)
                    duplicates += len(values)-len(results)
                # Never advance the cursor before the batch was committed.
                cursor = end+1
                sql("UPDATE index_checkpoint SET next_id=%s WHERE id=1", (cursor,))
                await progress_update()
                await asyncio.sleep(0.5)
        finally:
            await mt.stop()
        if cursor > last:
            sql("UPDATE index_checkpoint SET resume_enabled=FALSE,paused=FALSE WHERE id=1")
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        errors += 1
        failure = type(exc).__name__
        logging.exception("History indexing interrupted")
        await send_log(c, f"Indexer stopped at ID {cursor}: {failure}. Check /logs and use /indexresume.")
    finally:
        try:
            paused = bool(sql("SELECT paused FROM index_checkpoint WHERE id=1")[0][0])
            await progress_update(final=True)
        except Exception:
            logging.warning("Unable to finalize index progress")
        c.bot_data.pop("index_progress_id", None)
        c.bot_data["index_running"] = False
        summary = (f"Index finished. Saved: {saved}; duplicates: {duplicates}; "
                   f"missing: {missing}; non-media: {nonmedia}; errors: {errors}; "
                   f"next ID: {cursor}; last ID: {last}")
        try:
            await c.bot.send_message(admin_id, summary)
            await send_log(c, summary)
        except Exception:
            logging.warning("Unable to send index summary")
