"""Persistent channel registry, source counts and admin reference parsing."""
import re
from index_wizard import parse_reference

PAGE_SIZE = 15


def numeric_id(value):
    value = str(value).strip()
    if not re.fullmatch(r"-100[0-9]{1,15}", value) or not -(2**63) <= int(value) < 0:
        raise ValueError("Send a Telegram channel ID beginning with -100.")
    return int(value)


def reference(message):
    text = (getattr(message, "text", None) or "").strip()
    if text.startswith("-100"):
        return numeric_id(text)
    return parse_reference(message)[0]


def setup(sql, configured):
    sql("ALTER TABLE index_channels ADD COLUMN IF NOT EXISTS active BOOLEAN NOT NULL DEFAULT TRUE")
    sql("CREATE TABLE IF NOT EXISTS database_channel_settings (id INTEGER PRIMARY KEY, auto_index BOOLEAN NOT NULL DEFAULT TRUE)")
    sql("INSERT INTO database_channel_settings VALUES (1,TRUE) ON CONFLICT DO NOTHING")
    # Historical entries cannot be attributed without revisiting the original channel.
    sql("CREATE TABLE IF NOT EXISTS catalogue_channel_files (channel_id BIGINT NOT NULL, unique_file_id TEXT NOT NULL, PRIMARY KEY(channel_id,unique_file_id))")
    try:
        cid = numeric_id(configured)
    except ValueError:
        return
    # A removed channel stays inactive even after restart with the old env ID.
    sql("INSERT INTO index_channels(id,title) VALUES (%s,%s) ON CONFLICT(id) DO NOTHING",(cid,str(cid)))


REGISTER_SQL = ("INSERT INTO index_channels(id,title,active) VALUES (%s,%s,TRUE) "
                "ON CONFLICT(id) DO UPDATE SET title=EXCLUDED.title,active=TRUE")
ACTIVE_SQL = ("SELECT 1 FROM index_channels c CROSS JOIN database_channel_settings s "
              "WHERE c.id=%s AND c.active AND s.id=1 AND s.auto_index")


async def register(db, chat):
    await db(REGISTER_SQL, (chat.id,chat.title or str(chat.id)))


async def remove(db, cid):
    # Disable the source, not the saved catalogue. Cancel only its pending historical scan.
    return await db(
        "WITH removed AS (UPDATE index_channels SET active=FALSE WHERE id=%s AND active RETURNING id), "
        "cancelled AS (UPDATE index_checkpoint SET resume_enabled=FALSE,paused=FALSE,next_id=last_id+1 "
        "WHERE channel=%s AND EXISTS(SELECT 1 FROM removed) RETURNING id) SELECT id FROM removed",
        (cid,str(cid)))


async def page(db, page_number):
    total, auto, files = (await db(
        "SELECT (SELECT count(*) FROM index_channels WHERE active),auto_index,"
        "(SELECT count(*) FROM catalogue) FROM database_channel_settings WHERE id=1"))[0]
    pages = max(1,(total+PAGE_SIZE-1)//PAGE_SIZE)
    page_number = min(max(0,page_number),pages-1)
    rows = await db(
        "SELECT c.id,c.title,(SELECT count(*) FROM catalogue_channel_files f JOIN catalogue v "
        "ON v.unique_file_id=f.unique_file_id WHERE f.channel_id=c.id) "
        "FROM index_channels c WHERE c.active ORDER BY c.title,c.id LIMIT %s OFFSET %s",
        (PAGE_SIZE,page_number*PAGE_SIZE))
    return rows,total,auto,files,page_number,pages
