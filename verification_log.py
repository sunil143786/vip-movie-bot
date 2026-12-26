"""A single persistent verification summary in the configured private log channel."""
import asyncio
import logging
import os
import time
from datetime import datetime
from zoneinfo import ZoneInfo

_LOCK=asyncio.Lock()
_PENDING=None
_DIRTY=False

def setup(sql):
    sql("CREATE TABLE IF NOT EXISTS verification_log_summary (id INT PRIMARY KEY CHECK(id=1), day BIGINT NOT NULL, day_count BIGINT NOT NULL, total BIGINT NOT NULL, last_source TEXT NOT NULL, last_name TEXT NOT NULL, last_member_id TEXT NOT NULL, last_at BIGINT NOT NULL, last_expiry BIGINT NOT NULL, channel_id BIGINT, message_id BIGINT)")

# Both verification flows call this data-modifying CTE only after a token has
# been successfully consumed. A failed/expired or reused link never counts.
COUNT_CTE=(
    "counted AS (INSERT INTO verification_log_summary(id,day,day_count,total,last_source,last_name,last_member_id,last_at,last_expiry) "
    "SELECT 1,%s,1,1,%s,%s,%s,%s,v.expiry FROM verified v WHERE TRUE "
    "ON CONFLICT(id) DO UPDATE SET total=verification_log_summary.total+1,"
    "day_count=CASE WHEN EXCLUDED.day>verification_log_summary.day THEN 1 WHEN EXCLUDED.day=verification_log_summary.day THEN verification_log_summary.day_count+1 ELSE verification_log_summary.day_count END,"
    "day=GREATEST(verification_log_summary.day,EXCLUDED.day),last_source=EXCLUDED.last_source,last_name=EXCLUDED.last_name,"
    "last_member_id=EXCLUDED.last_member_id,last_at=EXCLUDED.last_at,last_expiry=EXCLUDED.last_expiry RETURNING id)"
)

def clean(value,limit=100):
    return " ".join(str(value or "").split())[:limit] or "Member"

def count_args(source,name,member_id,now):
    return ((now+19800)//86400,source,clean(name),clean(member_id,40),now)

def stamp(epoch):
    return datetime.fromtimestamp(epoch,ZoneInfo("Asia/Kolkata")).strftime("%d-%m-%Y • %I:%M:%S %p IST")

def summary_text(row):
    day,today,total,source,name,member_id,at,expiry,_,_=row
    return ("✅ LIVE VERIFICATION • #Verification\n━━━━━━━━━━━━━━━━\n"
            f"👤 Latest member: {name}\n🆔 Member ID: {member_id}\n🌐 Source: {source}\n"
            f"🕒 Verified: {stamp(at)}\n⏳ Valid until: {stamp(expiry)}\n"
            "━━━━━━━━━━━━━━━━\n"
            f"📅 {datetime.fromtimestamp(day*86400-19800,ZoneInfo('Asia/Kolkata')):%d-%m-%Y} (IST): {today:,}\n📊 Total verifications: {total:,}\n"
            "🔄 Automatically updates on each successful verification.")

async def publish(db,bot):
    channel=os.getenv("LOG_CHANNEL_ID","").strip()
    try:channel=int(channel)
    except (ValueError,TypeError):return
    async with _LOCK:
        try:
            rows=await db("SELECT day,day_count,total,last_source,last_name,last_member_id,last_at,last_expiry,channel_id,message_id FROM verification_log_summary WHERE id=1")
            if not rows:return
            row=rows[0];text=summary_text(row);old_channel,old_message=row[-2:]
            if old_channel==channel and old_message:
                try:
                    await bot.edit_message_text(chat_id=channel,message_id=old_message,text=text)
                    return
                except Exception as exc:
                    from telegram.error import BadRequest
                    if not isinstance(exc,BadRequest):raise
                    reason=str(exc).casefold()
                    if "message is not modified" in reason:return
                    if "message to edit not found" not in reason and "message can't be edited" not in reason and "message cannot be edited" not in reason:raise
            sent=await bot.send_message(chat_id=channel,text=text)
            # Persist the replacement only if nobody else already replaced it.
            saved=await db("UPDATE verification_log_summary SET channel_id=%s,message_id=%s WHERE id=1 AND channel_id IS NOT DISTINCT FROM %s AND message_id IS NOT DISTINCT FROM %s RETURNING id",(channel,sent.message_id,old_channel,old_message))
            if not saved:
                try:await bot.delete_message(chat_id=channel,message_id=sent.message_id)
                except Exception:pass
        except Exception:
            logging.warning("Live verification log delivery failed")

def schedule(db,bot):
    """Coalesce rapid verifications without delaying the user's success response."""
    global _PENDING,_DIRTY
    _DIRTY=True
    if _PENDING is not None and not _PENDING.done():return
    async def run():
        global _DIRTY
        while _DIRTY:
            _DIRTY=False
            await publish(db,bot)
    _PENDING=asyncio.create_task(run())
