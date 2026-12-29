import os
import time
import secrets
import hashlib
import httpx
from urllib.parse import urlparse
import logging
import psycopg
from psycopg_pool import PoolTimeout, PoolClosed, TooManyRequests
from threading import Lock
import asyncio
import json
from functools import partial
from contextlib import asynccontextmanager
from types import SimpleNamespace
import media_stream
import mongo_catalog
import mongo_vip
import mini_app
import web_portal
import daily_quota
import group_guard
import force_subscribe
import clone_setup
import koyeb_deploy
import vip_features
import vip_reactions
import vip_welcome
from smart_cache import SearchCache
import media_spoilers
import database_channels
import movie_posts
import extras
import help_catalog
import usage_examples
import price_settings
import operations
import chat_cleanup
import member_plus
import sponsored_ads
import developer_studio
import group_clone
from search_filters import FILTERS, PAGE_SIZE, build_where, filter_label, lookup_spelling
from font_styles import generate_styles, MAX_FONT_TEXT, FONT_TTL
from voice_generator import synthesize_voice, detect_language, validate_voice, VoiceError, VoiceBusy, MAX_VOICE_TEXT, VOICE_TTL, VOICE_LANGUAGES
from index_wizard import WIZARD_TTL, message_id, parse_reference, first_after_skip, classify_message
from telegram import CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup, Update, LabeledPrice
from telegram.ext import BaseUpdateProcessor, PreCheckoutQueryHandler, ApplicationHandlerStop, ChatJoinRequestHandler, ChatMemberHandler, Application, CommandHandler, CallbackQueryHandler, MessageHandler, filters

logging.basicConfig(level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
from collections import deque
from datetime import datetime, timezone
RECENT_ERRORS=deque(maxlen=50)

class SafeErrorBuffer(logging.Handler):
    def emit(self, record):
        # Do not expose raw exception messages, URLs, tokens or user data.
        kind=type(record.exc_info[1]).__name__ if record.exc_info and record.exc_info[1] else "Warning/Error"
        safe_kind=getattr(record,"safe_error_kind",None)
        if isinstance(safe_kind,str) and safe_kind.isidentifier() and len(safe_kind)<=80:
            kind=safe_kind
        RECENT_ERRORS.append(f"{datetime.now(timezone.utc):%H:%M:%S} UTC | {record.levelname} | {record.funcName} | {kind}")

logging.getLogger().addHandler(SafeErrorBuffer(level=logging.WARNING))

ADMIN = int(os.environ["ADMIN_ID"])


def admin_ids():
    return clone_setup.admin_ids(ADMIN)


def is_admin(uid):
    return uid in admin_ids()


async def logs_command(u,c):
    if not u.effective_user or not is_admin(u.effective_user.id) or u.effective_chat.type!="private":
        return
    lines=list(RECENT_ERRORS)[-25:]
    await u.effective_message.reply_text("🛠 BOT ERROR LOGS (current run)\n\n"+("\n".join(lines) if lines else "No warnings or errors recorded.")+"\n\nIndex running: "+str(bool(c.bot_data.get("index_running"))))

async def redeploy_command(u,c):
    if not koyeb_deploy.owner_private(u,ADMIN,clone_setup.clone_mode()):
        return
    if c.args:
        await u.effective_message.reply_text("Use /deploy without arguments.")
        return
    if not koyeb_deploy.config():
        await u.effective_message.reply_text(
            "⚠️ Redeploy is not configured. Set KOYEB_API_TOKEN as a private Koyeb secret. "
            "KOYEB_SERVICE_ID is provided by Koyeb. Activate the setting with one dashboard deployment.")
        return
    wait=koyeb_deploy.remaining(c.bot_data)
    if wait:
        await u.effective_message.reply_text(f"⏳ A redeploy was requested recently. Wait {wait}s and check Koyeb.")
        return
    nonce=koyeb_deploy.issue(c.user_data)
    await u.effective_message.reply_text(
        "🚀 REDEPLOY BOT?\n\nThis rebuilds the configured Koyeb service. "
        "The bot may briefly be unavailable. Confirm within 60 seconds.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🚀 Confirm Deploy",callback_data=koyeb_deploy.PREFIX+"go:"+nonce)],
            [InlineKeyboardButton("Cancel",callback_data=koyeb_deploy.PREFIX+"cancel:"+nonce)]
        ]))


async def redeploy_callback(u,c):
    if not koyeb_deploy.owner_private(u,ADMIN,clone_setup.clone_mode()):
        return
    q=u.callback_query
    decision=koyeb_deploy.consume(c.user_data,q.data)
    if decision is None:
        await q.edit_message_text("Confirmation expired or already used. Use /deploy again.")
        return
    if decision=="cancel":
        await q.edit_message_text("❌ Redeploy cancelled.")
        return
    credentials=koyeb_deploy.config()
    if not credentials:
        await q.edit_message_text("⚠️ Redeploy is not configured.")
        return
    if not koyeb_deploy.reserve(c.bot_data):
        await q.edit_message_text("⏳ A redeploy was requested recently. Check Koyeb and wait.")
        return
    await q.edit_message_text("⏳ Sending redeploy request to Koyeb…")
    result,status=await koyeb_deploy.trigger(credentials)
    if result=="accepted":
        message="✅ Redeploy request accepted by Koyeb. Build is pending; check the dashboard for completion."
    elif result=="uncertain":
        message="⚠️ Koyeb did not confirm the result. Check the dashboard before trying again."
    else:
        message=f"❌ Koyeb rejected redeploy (HTTP {status}). Check the service and API token permissions."
    await q.edit_message_text(message)


async def capture_error(u,c):
    err=c.error
    if isinstance(err, (DatabaseUnavailable,mongo_catalog.MongoUnavailable)):
        # Stop subsequent handlers too: access checks must never fail open.
        try:
            chat=getattr(u,"effective_chat",None)
            message=getattr(u,"effective_message",None)
            callback=getattr(u,"callback_query",None)
            if getattr(message,"successful_payment",None):
                await message.reply_text("Payment received but account update is temporarily unavailable. Keep your receipt, do not pay again, and use /paysupport.")
            elif callback:
                try:
                    await callback.answer("Database temporarily unavailable. Please try again shortly.",show_alert=True)
                except Exception:
                    if getattr(chat,"type",None)=="private" and message:
                        await message.reply_text("Database temporarily unavailable. Please try again shortly.")
            elif getattr(chat,"type",None)=="private" and message:
                await message.reply_text("⚠️ Database temporarily unavailable. Please try again shortly.")
            # Ordinary group chat must not receive repeated outage notices.
        except Exception:
            logging.debug("Database outage notice delivery unavailable")
        raise ApplicationHandlerStop
    logging.error("Unhandled bot error",exc_info=(type(err),err,err.__traceback__) if err else None)

INDEX_CHANNEL = os.getenv("INDEX_CHANNEL_ID","").strip()
INDEX_ACCESS = "free"
# Old catalogue is retained for search. New writes stay disabled until
# an explicitly configured and tested catalogue backend is ready.
MONGO_INDEX_ENABLED = mongo_catalog.configured()
NEON_INDEX_ENABLED = not MONGO_INDEX_ENABLED and os.getenv("NEON_INDEX_ENABLED","off").strip().lower() in ("on","true","1")
INDEX_ENABLED = MONGO_INDEX_ENABLED or NEON_INDEX_ENABLED
NEON_INDEX_PAUSED = "⏸️ Catalogue indexing is paused. Previously indexed files are kept."
INDEX_BACKEND = "MongoDB" if MONGO_INDEX_ENABLED else "Neon" if NEON_INDEX_ENABLED else "PAUSED"
LOG_CHANNEL = os.getenv("LOG_CHANNEL_ID","").strip()
CLEANUP_EXCLUDED = chat_cleanup.excluded_chats(INDEX_CHANNEL, LOG_CHANNEL, os.getenv("INDEX_STORAGE_ID"))

_last_log_warning = None
_routine_log_retry_at = 0.0
_routine_log_skipped = 0

async def send_log(c, message, *, routine=False):
    """Keep important logs independent of failed per-file index notices."""
    global _last_log_warning, _routine_log_retry_at, _routine_log_skipped
    if not LOG_CHANNEL:
        return "NotConfigured"
    if routine and time.monotonic() < _routine_log_retry_at:
        _routine_log_skipped += 1
        return "CoolingDown"
    try:
        await asyncio.wait_for(
            c.bot.send_message(chat_id=int(LOG_CHANNEL),text=message[:4000]),
            timeout=5,
        )
        _routine_log_retry_at=0.0
        return "OK"
    except Exception as exc:
        kind=type(exc).__name__
        now=time.monotonic()
        if routine:
            _routine_log_retry_at=now+60
        if _last_log_warning is None or now-_last_log_warning >= 60:
            _last_log_warning=now
            logging.warning("Log channel delivery failed (%s); check channel ID and bot access",kind,
                            extra={"safe_error_kind":kind})
        return kind

def member_log_text(user, bot_username, event, now, expiry=None, referred=False, method=None, amount=None, days=None, plan=None):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    def clean(value, default, limit=100):
        return (" ".join(str(value or "").split())[:limit] or default)
    def stamp(epoch):
        return datetime.fromtimestamp(epoch,ZoneInfo("Asia/Kolkata")).strftime("%d-%m-%Y • %I:%M:%S %p IST")
    name=clean(getattr(user,"full_name",None) or " ".join(filter(None,[getattr(user,"first_name",None),getattr(user,"last_name",None)])),"Member")
    username=clean(getattr(user,"username",None),"",64)
    botname=clean(bot_username,"Unknown",64)
    header={"new":"👤 NEW MEMBER • #NewUser","verify":"✅ SHORTLINK VERIFIED • #Verification","premium":"💎 PREMIUM ACTIVATED • #Premium"}[event]
    lines=[header,"━━━━━━━━━━━━━━━━",f"👤 Name: {name}",f"🔗 Username: {'@'+username if username else 'Not set'}",f"🆔 User ID: {user.id}",
           f"🤖 Bot: @{botname}",f"🌐 Language: {clean(getattr(user,'language_code',None),'Not set',20)}"]
    if event=="new":
        lines.extend([f"📅 Joined: {stamp(now)}",f"📥 Entry: {'Referral link' if referred else 'Bot start / file link'}"])
    elif event=="verify":
        lines.extend([f"🕒 Verified: {stamp(now)}",f"⏳ Valid until: {stamp(expiry)}","🔓 Status: Verification successful"])
    else:
        lines.extend([f"💳 Method: {method}",f"📦 Plan: {plan or str(days)+' days'}"+(f" ({days} days)" if plan else ""),f"💰 Amount: {amount}" if amount is not None else "💰 Amount: No payment (admin grant)",f"🕒 Activated: {stamp(now)}",f"⌛ VIP expiry: {stamp(expiry)}","✅ Status: Active"])
        if method=="Telegram Stars":
            lines.append("#StarsPayment")
    return "\n".join(lines)


async def log_member_event(c,user,event,now,expiry=None,referred=False):
    if not LOG_CHANNEL:
        return
    try:
        await send_log(c,member_log_text(user,getattr(c.bot,"username",None),event,now,expiry,referred))
    except Exception:
        logging.warning("Member event log unavailable")


async def log_premium_event(c,uid,now,expiry,method,amount=None,days=None,plan=None,user=None):
    """Log only a committed activation; identity lookup is best effort."""
    if not LOG_CHANNEL:
        return
    from types import SimpleNamespace
    if user is None or getattr(user,"id",None)!=uid:
        try:
            user=await asyncio.wait_for(c.bot.get_chat(uid),timeout=5)
        except Exception:
            user=SimpleNamespace(id=uid)
    try:
        await send_log(c,member_log_text(user,getattr(c.bot,"username",None),"premium",now,expiry=expiry,
                                       method=method,amount=amount,days=days,plan=plan))
    except Exception:
        logging.warning("Premium activation log unavailable")


DB_POOL=None
SEARCH_CACHE=SearchCache()


class DatabaseUnavailable(RuntimeError):
    """A transient database failure; never silently return empty or allowed data."""


class DatabaseGate:
    """Thread-safe bounded outage backoff with a single recovery probe."""
    def __init__(self, clock=time.monotonic):
        self.clock=clock
        self.lock=Lock()
        self.generation=0
        self.failures=0
        self.retry_at=0.0
        self.probing=False

    def admit(self):
        with self.lock:
            if self.failures:
                if self.probing or self.clock()<self.retry_at:
                    raise DatabaseUnavailable("Database retry is cooling down")
                self.probing=True
                return (self.generation,True)
            return (self.generation,False)

    def failed(self,ticket):
        with self.lock:
            if ticket[0]!=self.generation:
                return
            self.failures+=1
            self.generation+=1
            self.retry_at=self.clock()+min(120,15*2**min(self.failures-1,3))
            self.probing=False
            logging.warning("Database unavailable; bounded retry cooldown active")

    def completed(self,ticket):
        with self.lock:
            if ticket[1] and ticket[0]==self.generation:
                self.failures=0
                self.retry_at=0.0
                self.probing=False
                self.generation+=1
                logging.info("Database connection recovered")

    def status(self):
        with self.lock:
            return ("RECOVERING" if self.probing else
                    "COOLDOWN • "+str(max(0,int(self.retry_at-self.clock()+0.999)))+"s" if self.failures else "READY")


DB_GATE=DatabaseGate()


def sql(query, args=()):
    # Never replay a write automatically: its commit outcome may be uncertain.
    ticket=DB_GATE.admit()
    try:
        connection=DB_POOL.connection() if DB_POOL is not None else psycopg.connect(
            os.environ["DATABASE_URL"],sslmode="require",connect_timeout=5)
        with connection as db:
            with db.cursor() as cur:
                if args:
                    cur.execute(query, args)
                else:
                    cur.execute(query)
                rows=cur.fetchall() if cur.description else []
    except (PoolTimeout,PoolClosed) as exc:
        DB_GATE.failed(ticket)
        raise DatabaseUnavailable("Database connection unavailable") from exc
    except TooManyRequests as exc:
        # A saturated pool is not proof of a database outage.
        if ticket[1]:
            DB_GATE.failed(ticket)
        raise DatabaseUnavailable("Database is busy") from exc
    except psycopg.OperationalError as exc:
        if not exc.sqlstate or exc.sqlstate.startswith("08"):
            DB_GATE.failed(ticket)
            raise DatabaseUnavailable("Database connection interrupted") from exc
        DB_GATE.completed(ticket)
        raise
    except BaseException:
        # A statement/constraint error is not an outage; release a probe.
        DB_GATE.completed(ticket)
        raise
    DB_GATE.completed(ticket)
    # Only invalidate after the transaction successfully commits.
    SEARCH_CACHE.after_write(query)
    return rows


async def db_query(query,args=()):
    """Keep slow PostgreSQL network I/O off the Telegram event loop."""
    return await asyncio.to_thread(sql,query,args)


def index_sql(query,args=()):
    # The old Neon index checkpoint is preserved and never resumed by Mongo.
    if MONGO_INDEX_ENABLED:
        query=query.replace("index_checkpoint","mongo_index_checkpoint")
    return sql(query,args)


async def index_db_query(query,args=()):
    return await asyncio.to_thread(index_sql,query,args)


def mongo_save(values,channel=None):
    ids=mongo_catalog.write_batch(sql,values,channel)
    if ids:
        SEARCH_CACHE.invalidate()
    return [(value,) for value in ids]


# Telegram clears chat actions when a reply arrives; a single action lasts
# at most five seconds. Refresh only while a real private request is running.
TYPING_DELAY=0.25
TYPING_INTERVAL=4.0
TYPING_TIMEOUT=2.5


def private_typing_target(update):
    chat=getattr(update,"effective_chat",None)
    user=getattr(update,"effective_user",None)
    if (getattr(chat,"type",None)!="private" or user is None
            or getattr(user,"is_bot",False) or chat.id!=user.id):
        return None
    message=getattr(update,"message",None)
    callback=getattr(update,"callback_query",None)
    if message is None and callback is None:
        return None
    if message is not None and (getattr(message,"successful_payment",None)
                               or getattr(message,"refunded_payment",None)):
        return None
    try:
        return update.get_bot(),chat.id
    except Exception:
        return None


async def refresh_typing(bot,chat_id):
    try:
        # Fast replies need no extra Telegram API call or artificial delay.
        await asyncio.sleep(TYPING_DELAY)
        while True:
            await asyncio.wait_for(bot.send_chat_action(chat_id=chat_id,action="typing"),timeout=TYPING_TIMEOUT)
            await asyncio.sleep(TYPING_INTERVAL)
    except asyncio.CancelledError:
        raise
    except Exception:
        # Rate limits, network issues and unsupported chats must never affect
        # the normal command, search or file delivery.
        logging.debug("Typing status unavailable")


class UserUpdateProcessor(BaseUpdateProcessor):
    """Run different users concurrently; preserve ordering of each user's state."""
    def __init__(self,max_concurrent_updates=12):
        super().__init__(max_concurrent_updates)
        self._user_locks={}

    async def initialize(self):
        pass

    async def shutdown(self):
        self._user_locks.clear()

    async def do_process_update(self,update,coroutine):
        # Pre-checkout is a read-only, time-sensitive payment validation.
        if getattr(update,"pre_checkout_query",None) is not None:
            await coroutine
            return
        user=getattr(update,"effective_user",None)
        change=getattr(update,"chat_member",None)
        request=getattr(update,"chat_join_request",None)
        if change:
            user=change.new_chat_member.user
        elif request:
            user=request.from_user
        chat=getattr(update,"effective_chat",None)
        key=("user",user.id) if user is not None else ("chat",chat.id if chat is not None else 0)
        entry=self._user_locks.setdefault(key,[asyncio.Lock(),0])
        entry[1]+=1
        try:
            async with entry[0]:
                target=private_typing_target(update)
                typing_task=asyncio.create_task(refresh_typing(*target)) if target else None
                try:
                    await coroutine
                finally:
                    if typing_task is not None:
                        typing_task.cancel()
                        await asyncio.gather(typing_task,return_exceptions=True)
        finally:
            entry[1]-=1
            if not entry[1]:
                self._user_locks.pop(key,None)

STARS_PLANS = price_settings.DEFAULT_STARS

def setup():
    daily_quota.setup(sql)
    vip_reactions.setup(sql)
    sponsored_ads.setup(sql)
    developer_studio.setup(sql)
    group_clone.setup(sql)
    group_guard.setup(sql)
    media_spoilers.setup(sql)
    sql("CREATE TABLE IF NOT EXISTS support_rate (uid BIGINT PRIMARY KEY,last_sent BIGINT NOT NULL,day BIGINT NOT NULL,daily_count INTEGER NOT NULL)")
    sql("CREATE TABLE IF NOT EXISTS stream_settings (id INTEGER PRIMARY KEY, enabled BOOLEAN NOT NULL DEFAULT TRUE)")
    sql("INSERT INTO stream_settings(id,enabled) VALUES (1,TRUE) ON CONFLICT(id) DO NOTHING")
    sql("ALTER TABLE stream_settings ADD COLUMN IF NOT EXISTS share_links BOOLEAN NOT NULL DEFAULT TRUE")
    sql("ALTER TABLE stream_settings ADD COLUMN IF NOT EXISTS share_epoch BIGINT NOT NULL DEFAULT 0")
    sql("CREATE TABLE IF NOT EXISTS stream_grants (digest TEXT PRIMARY KEY, uid BIGINT NOT NULL, movie_id BIGINT NOT NULL, expiry BIGINT NOT NULL, file_digest TEXT NOT NULL)")
    sql("ALTER TABLE stream_grants ALTER COLUMN expiry DROP NOT NULL")
    sql("ALTER TABLE stream_grants ADD COLUMN IF NOT EXISTS share_epoch BIGINT")
    sql("ALTER TABLE stream_grants ADD COLUMN IF NOT EXISTS mini_app BOOLEAN NOT NULL DEFAULT FALSE")
    sql("CREATE INDEX IF NOT EXISTS stream_grants_expiry ON stream_grants(expiry)")
    # Keep historical usage table for compatibility with existing backups; no active writes.
    sql("CREATE TABLE IF NOT EXISTS ai_photo_usage (day DATE PRIMARY KEY, total INTEGER NOT NULL, user_counts JSONB NOT NULL)")
    sql("CREATE TABLE IF NOT EXISTS stars_orders (payload TEXT PRIMARY KEY, uid BIGINT NOT NULL, price INTEGER NOT NULL, days INTEGER NOT NULL, charge TEXT UNIQUE)")
    sql("CREATE TABLE IF NOT EXISTS selected_payment_plan (uid BIGINT PRIMARY KEY, plan TEXT NOT NULL)")
    sql("ALTER TABLE selected_payment_plan ADD COLUMN IF NOT EXISTS quoted_price INTEGER")
    sql("ALTER TABLE selected_payment_plan ADD COLUMN IF NOT EXISTS quoted_days INTEGER")
    sql("CREATE TABLE IF NOT EXISTS bot_preferences (id INTEGER PRIMARY KEY, maintenance BOOLEAN NOT NULL DEFAULT FALSE, welcome TEXT NOT NULL)")
    sql("INSERT INTO bot_preferences VALUES (1,FALSE,%s) ON CONFLICT DO NOTHING",("✦ JK • SMART FILTER\n\nSend a movie name to search the catalogue.",))
    sql("CREATE TABLE IF NOT EXISTS banned_users (uid BIGINT PRIMARY KEY)")
    sql("CREATE TABLE IF NOT EXISTS movie_requests (id BIGSERIAL PRIMARY KEY, uid BIGINT NOT NULL, title TEXT NOT NULL, created BIGINT NOT NULL)")
    sql("CREATE TABLE IF NOT EXISTS movie_popularity (movie_id BIGINT, uid BIGINT, day BIGINT, PRIMARY KEY(movie_id,uid,day))")
    sql("CREATE INDEX IF NOT EXISTS movie_popularity_day ON movie_popularity(day)")
    sql("CREATE TABLE IF NOT EXISTS payment_requests (id BIGSERIAL PRIMARY KEY, uid BIGINT NOT NULL, plan TEXT NOT NULL, price INTEGER NOT NULL, days INTEGER NOT NULL, utr TEXT UNIQUE NOT NULL, status TEXT NOT NULL DEFAULT 'pending')")
    sql("CREATE TABLE IF NOT EXISTS delete_settings (id INTEGER PRIMARY KEY, enabled BOOLEAN NOT NULL, minutes INTEGER NOT NULL)")
    sql("INSERT INTO delete_settings(id,enabled,minutes) VALUES (1,TRUE,10) ON CONFLICT DO NOTHING")
    sql("ALTER TABLE delete_settings ADD COLUMN IF NOT EXISTS chat_cleanup_migrated BOOLEAN NOT NULL DEFAULT FALSE")
    sql("UPDATE delete_settings SET enabled=TRUE,minutes=10,chat_cleanup_migrated=TRUE WHERE id=1 AND NOT chat_cleanup_migrated")
    sql("CREATE TABLE IF NOT EXISTS pending_deletes (chat BIGINT, message BIGINT, due BIGINT, PRIMARY KEY(chat,message))")
    sql("CREATE INDEX IF NOT EXISTS pending_deletes_due ON pending_deletes(due)")
    sql("ALTER TABLE delete_settings ADD COLUMN IF NOT EXISTS group_search_enabled BOOLEAN NOT NULL DEFAULT TRUE")
    sql("ALTER TABLE pending_deletes ADD COLUMN IF NOT EXISTS group_search BOOLEAN NOT NULL DEFAULT FALSE")
    sql("ALTER TABLE pending_deletes ADD COLUMN IF NOT EXISTS welcome BOOLEAN NOT NULL DEFAULT FALSE")
    sql("CREATE TABLE IF NOT EXISTS fsub_requests (channel BIGINT, uid BIGINT, PRIMARY KEY(channel,uid))")
    sql("CREATE TABLE IF NOT EXISTS fsub_pending (uid BIGINT PRIMARY KEY, token TEXT NOT NULL, movie_id BIGINT NOT NULL, batch_key TEXT, batch_state JSONB, expires BIGINT NOT NULL, checked BIGINT NOT NULL DEFAULT 0)")
    sql("CREATE INDEX IF NOT EXISTS fsub_pending_checked ON fsub_pending(checked)")
    sql("CREATE TABLE IF NOT EXISTS fsub_channels (id BIGINT PRIMARY KEY, link TEXT NOT NULL)")
    sql("ALTER TABLE fsub_channels ADD COLUMN IF NOT EXISTS env_managed BOOLEAN NOT NULL DEFAULT FALSE")
    sql("CREATE TABLE IF NOT EXISTS fsub_env_state (id INTEGER PRIMARY KEY,signature TEXT NOT NULL)")
    sql("CREATE TABLE IF NOT EXISTS fsub_settings (id INTEGER PRIMARY KEY, enabled BOOLEAN NOT NULL)")
    sql("INSERT INTO fsub_settings VALUES (1,FALSE) ON CONFLICT DO NOTHING")
    sql("CREATE TABLE IF NOT EXISTS users (id BIGINT PRIMARY KEY)")
    sql("ALTER TABLE users ADD COLUMN IF NOT EXISTS joined_at BIGINT")
    sql("CREATE TABLE IF NOT EXISTS index_checkpoint (id INTEGER PRIMARY KEY, channel TEXT, next_id BIGINT, last_id BIGINT)")
    sql("ALTER TABLE index_checkpoint ADD COLUMN IF NOT EXISTS resume_enabled BOOLEAN NOT NULL DEFAULT FALSE")
    sql("ALTER TABLE index_checkpoint ADD COLUMN IF NOT EXISTS paused BOOLEAN NOT NULL DEFAULT FALSE")
    sql("ALTER TABLE index_checkpoint ADD COLUMN IF NOT EXISTS job_key TEXT")
    sql("ALTER TABLE index_checkpoint ADD COLUMN IF NOT EXISTS transport TEXT NOT NULL DEFAULT 'mtproto'")
    if MONGO_INDEX_ENABLED:
        sql("CREATE TABLE IF NOT EXISTS mongo_index_checkpoint (LIKE index_checkpoint INCLUDING ALL)")
    sql("CREATE TABLE IF NOT EXISTS index_channels (id BIGINT PRIMARY KEY, title TEXT NOT NULL)")
    database_channels.setup(sql,INDEX_CHANNEL)
    sql("CREATE TABLE IF NOT EXISTS vip_reminders (uid BIGINT, expiry BIGINT, PRIMARY KEY(uid,expiry))")
    sql("CREATE TABLE IF NOT EXISTS maintenance_jobs (name TEXT PRIMARY KEY, last_run BIGINT NOT NULL)")
    sql("CREATE TABLE IF NOT EXISTS members (id BIGINT PRIMARY KEY, expiry BIGINT)")
    if MONGO_INDEX_ENABLED:
        mongo_vip.setup(sql)
    sql("CREATE TABLE IF NOT EXISTS plans (name TEXT PRIMARY KEY, price INTEGER, days INTEGER)")
    sql("CREATE TABLE IF NOT EXISTS catalogue (id BIGSERIAL PRIMARY KEY, name TEXT, description TEXT, file_id TEXT, kind TEXT, access TEXT)")
    sql("CREATE TABLE IF NOT EXISTS verification_settings (id INTEGER PRIMARY KEY, enabled BOOLEAN NOT NULL, hours INTEGER NOT NULL)")
    sql("INSERT INTO verification_settings(id,enabled,hours) VALUES (1,FALSE,%s) ON CONFLICT DO NOTHING",(max(1,min(168,int(os.getenv("VERIFY_HOURS","12")))),))
    sql("CREATE TABLE IF NOT EXISTS verification_tutorial (id INTEGER PRIMARY KEY, file_id TEXT NOT NULL)")
    sql("CREATE TABLE IF NOT EXISTS verified_users (uid BIGINT PRIMARY KEY, expiry BIGINT NOT NULL)")
    sql("CREATE TABLE IF NOT EXISTS verification_tokens (digest TEXT PRIMARY KEY, uid BIGINT NOT NULL, expiry BIGINT NOT NULL)")
    sql("ALTER TABLE verification_settings ADD COLUMN IF NOT EXISTS stages INTEGER")
    # Single verification is now fixed. Preserve ON/OFF, duration, existing valid expiry and members.
    sql("UPDATE verification_settings SET stages=1 WHERE stages IS DISTINCT FROM 1")
    sql("ALTER TABLE verification_settings ALTER COLUMN stages SET DEFAULT 1")
    sql("ALTER TABLE verification_settings ALTER COLUMN stages SET NOT NULL")
    sql("ALTER TABLE verification_settings ADD COLUMN IF NOT EXISTS second_gap INTEGER NOT NULL DEFAULT 4")
    sql("ALTER TABLE verification_settings ADD COLUMN IF NOT EXISTS third_gap INTEGER NOT NULL DEFAULT 4")
    sql("ALTER TABLE verified_users ADD COLUMN IF NOT EXISTS stage INTEGER NOT NULL DEFAULT 1")
    sql("ALTER TABLE verified_users ADD COLUMN IF NOT EXISTS checked_at BIGINT")
    sql("ALTER TABLE verification_tokens ADD COLUMN IF NOT EXISTS stage INTEGER NOT NULL DEFAULT 1")
    sql("ALTER TABLE verification_tokens ADD COLUMN IF NOT EXISTS movie_id BIGINT")
    sql("ALTER TABLE verification_tokens ADD COLUMN IF NOT EXISTS batch_key TEXT")
    sql("CREATE INDEX IF NOT EXISTS verification_tokens_uid_idx ON verification_tokens(uid)")
    sql("CREATE INDEX IF NOT EXISTS verification_tokens_expiry_idx ON verification_tokens(expiry)")
    sql("CREATE TABLE IF NOT EXISTS filter_groups (id BIGINT PRIMARY KEY, enabled BOOLEAN NOT NULL DEFAULT TRUE)")
    sql("CREATE TABLE IF NOT EXISTS group_welcome_claims (chat BIGINT NOT NULL,uid BIGINT NOT NULL,joined BIGINT NOT NULL,PRIMARY KEY(chat,uid))")
    sql("CREATE INDEX IF NOT EXISTS group_welcome_claims_joined ON group_welcome_claims(joined)")
    sql("CREATE TABLE IF NOT EXISTS group_search_pages (key TEXT PRIMARY KEY,chat BIGINT NOT NULL,state JSONB NOT NULL,expires BIGINT NOT NULL)")
    sql("CREATE INDEX IF NOT EXISTS group_search_pages_expires ON group_search_pages(expires)")
    # Preserve old explicitly enabled groups' cleanup policy. New groups only
    # expire bot replies and actual searches, never arbitrary group chatter.
    sql("ALTER TABLE filter_groups ADD COLUMN IF NOT EXISTS delete_members BOOLEAN NOT NULL DEFAULT TRUE")
    sql("ALTER TABLE filter_groups ALTER COLUMN delete_members SET DEFAULT FALSE")
    sql("CREATE TABLE IF NOT EXISTS search_preferences (id INTEGER PRIMARY KEY, private_enabled BOOLEAN NOT NULL DEFAULT TRUE, protect BOOLEAN NOT NULL DEFAULT FALSE)")
    sql("INSERT INTO search_preferences(id) VALUES (1) ON CONFLICT DO NOTHING")
    sql("ALTER TABLE search_preferences ADD COLUMN IF NOT EXISTS result_links BOOLEAN NOT NULL DEFAULT TRUE")
    apply_media_defaults()
    sql("ALTER TABLE catalogue ADD COLUMN IF NOT EXISTS file_size BIGINT")
    sql("ALTER TABLE catalogue ADD COLUMN IF NOT EXISTS thumbnail_file_id TEXT")
    sql("ALTER TABLE catalogue ADD COLUMN IF NOT EXISTS unique_file_id TEXT")
    sql("ALTER TABLE catalogue ADD COLUMN IF NOT EXISTS stream_reference TEXT")
    sql("ALTER TABLE catalogue ADD COLUMN IF NOT EXISTS stream_reference_source TEXT")
    sql("ALTER TABLE catalogue ADD COLUMN IF NOT EXISTS stream_reference_chat BIGINT")
    sql("ALTER TABLE catalogue ADD COLUMN IF NOT EXISTS stream_reference_message BIGINT")
    sql("CREATE UNIQUE INDEX IF NOT EXISTS catalogue_unique_file ON catalogue(unique_file_id)")
    vip_features.setup(sql)
    movie_posts.setup(sql)
    extras.setup(sql)
    operations.setup(sql)
    price_settings.setup(sql)
    web_portal.setup(sql)
    member_plus.setup(sql)
    clone_setup.setup(sql)

def apply_media_defaults():
    # One-time administrator-requested migration. Future ON/OFF choices survive
    # deploys, and old grants cannot be resurrected by the protection change.
    sql("WITH first_run AS (INSERT INTO maintenance_jobs(name,last_run) VALUES (%s,%s) "
        "ON CONFLICT(name) DO NOTHING RETURNING name), "
        "reset_protection AS (UPDATE search_preferences SET protect=FALSE WHERE id=1 "
        "AND EXISTS(SELECT 1 FROM first_run) RETURNING id), "
        "revoke_grants AS (DELETE FROM stream_grants WHERE EXISTS(SELECT 1 FROM first_run)) "
        "UPDATE stream_settings SET enabled=TRUE WHERE id=1 AND EXISTS(SELECT 1 FROM first_run)",
        ("media_defaults_20261216_v1",int(time.time())))

def active(uid):
    return bool(sql("SELECT id FROM members WHERE id=%s AND expiry>%s",(uid,int(time.time()))))

def cinema_site_url(uid=None):
    link=web_portal.url(media_stream.browser_base())
    if link and uid==ADMIN and not clone_setup.clone_mode():
        return link+"?owner=1"
    return link


def cinema_site_button(link):
    return InlineKeyboardButton("🎬 JK CINEMA",url=link,style="success")


def home(username,lang="en",site_url=None):
    """Compact two-column Telegram welcome menu."""
    t=lambda en,hi:vip_features.tr(lang,en,hi)
    media_buttons=[]
    if site_url:
        media_buttons.append(cinema_site_button(site_url))
    if reel_enabled():
        media_buttons.append(InlineKeyboardButton(t("🎞️ REELS","🎞️ रील्स"),callback_data="reelmenu",style="primary"))
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(t("👥 ADD GROUP","👥 ग्रुप जोड़ें"),url=f"https://t.me/{username}?startgroup=start",style="success"),
         InlineKeyboardButton(t("💎 GET VIP","💎 प्रीमियम"),callback_data="plans",style="success")],
        [InlineKeyboardButton(t("⚙️ FEATURES","⚙️ सुविधाएँ"),callback_data="features",style="primary"),
         InlineKeyboardButton(t("⚡ ADVANCED","⚡ एडवांस"),callback_data="advanced",style="primary")],
        *([media_buttons] if media_buttons else []),
        [InlineKeyboardButton(t("ℹ️ ABOUT","ℹ️ जानकारी"),callback_data="about",style="primary"),
         InlineKeyboardButton(t("💬 SUPPORT","💬 सहायता"),callback_data="support",style="success")],
    ])


def advanced_menu(lang="en"):
    """Keep all secondary member actions in a single accessible submenu."""
    t=lambda en,hi:vip_features.tr(lang,en,hi)
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(t("✍️ STYLISH FONTS","✍️ फ़ॉन्ट"),callback_data="font",style="primary"),
         InlineKeyboardButton(t("🎙️ VOICE","🎙️ आवाज़"),callback_data="voice",style="primary")],
        [InlineKeyboardButton(t("📮 REQUEST","📮 अनुरोध"),callback_data="requestmovie",style="success"),
         InlineKeyboardButton(t("🔥 TRENDING","🔥 लोकप्रिय"),callback_data="trending",style="primary")],
        *vip_features.menu_labels(lang),
        [InlineKeyboardButton(t("🎬 CREATE POST","🎬 पोस्ट बनाएँ"),callback_data="postnew")],
        *extras.menu(lang),
        *operations.menu(lang),
        *member_plus.menu(lang),
        [InlineKeyboardButton(t("💬 sᴜᴘᴘᴏʀᴛ","💬 सहायता"),callback_data="support")],
        [InlineKeyboardButton(t("🔙 Back to Main Menu","🔙 मुख्य मेनू"),callback_data="home")],
    ])


async def menu_reply(u,c,text,**kwargs):
    """Edit a private navigation panel, never replace a delivered file or payment QR."""
    from telegram.error import BadRequest
    m=u.effective_message
    q=getattr(u,"callback_query",None)
    if q and getattr(u.effective_chat,"type",None)=="private":
        message=q.message
        photo_ids=c.user_data.setdefault("_menu_photo_ids",[])
        message_id=getattr(message,"message_id",None)
        photo=bool(getattr(message,"photo",None) and
                   (message_id in photo_ids or any(marker in (getattr(message,"caption",None) or "") for marker in ("Jai Shree Krishna,","CREATED BY 𝐌𝐑 𝐉𝐊","ᴄʀᴇᴀᴛᴇᴅ ʙʏ ᴍʀ ᴊᴋ"))))
        try:
            if getattr(message,"text",None) is not None:
                return await message.edit_text(text,**kwargs)
            if photo and len(text.encode("utf-16-le"))//2<=1024:
                caption_kwargs={k:v for k,v in kwargs.items() if k not in ("disable_web_page_preview","link_preview_options")}
                result=await message.edit_caption(caption=text,**caption_kwargs)
                if message_id not in photo_ids:
                    photo_ids.append(message_id)
                    del photo_ids[:-20]
                return result
        except BadRequest as exc:
            error=str(exc).casefold()
            if "message is not modified" in error:
                return message
            if not any(x in error for x in ("message can't be edited","message to edit not found","there is no text in the message","caption is too long","message is too long")):
                raise
    return await m.reply_text(text,**kwargs)


class MenuMessageView:
    """Adapter only for explicitly selected single-panel member routes."""
    def __init__(self,u,c,back):
        self._u,self._c,self._back=u,c,back

    def __getattr__(self,name):
        return getattr(self._u.effective_message,name)

    async def reply_text(self,text,**kwargs):
        markup=kwargs.get("reply_markup")
        if markup is None or isinstance(markup,InlineKeyboardMarkup):
            rows=[list(row) for row in markup.inline_keyboard] if markup else []
            if not any(getattr(button,"callback_data",None) in ("home","advanced","plans","vf:cancel","mp:actors","features") and any(word in str(getattr(button,"text","")).casefold() for word in ("back","‹","main menu","home","वापस","cancel")) for row in rows for button in row):
                rows.append([InlineKeyboardButton("🔙 Back",callback_data=self._back)])
            kwargs["reply_markup"]=InlineKeyboardMarkup(rows)
        return await menu_reply(self._u,self._c,text,**kwargs)


class MenuUpdateView:
    def __init__(self,u,c,back):
        self._u=u
        self.effective_message=MenuMessageView(u,c,back)

    def __getattr__(self,name):
        return getattr(self._u,name)


def menu_view(u,c,back="advanced"):
    if getattr(u,"callback_query",None) and getattr(u.effective_chat,"type",None)=="private":
        return MenuUpdateView(u,c,back)
    return u


async def advanced_page(u,c):
    if not u.effective_user or not u.effective_chat or u.effective_chat.type!="private":
        return
    lang=await vip_features.lang_for(db_query,u.effective_user.id)
    await menu_reply(u,c,
        vip_features.tr(lang,"⚡ Advanced Features","⚡ एडवांस सुविधाएँ"),
        reply_markup=advanced_menu(lang))


async def features_page(u,c):
    if u.effective_chat.type!="private":
        return
    keys=[
        [InlineKeyboardButton("🛠 BOT ADMIN COMMANDS",callback_data="cmdcat:admin:0")],
        [InlineKeyboardButton("👤 MEMBER COMMANDS",callback_data="cmdcat:member:0")],
        [InlineKeyboardButton("👥 GROUP COMMANDS",callback_data="cmdcat:group:0")],
        [InlineKeyboardButton("🔙 BACK TO HOME",callback_data="home")],
    ]
    if u.effective_user and is_admin(u.effective_user.id):
        keys.insert(0,[InlineKeyboardButton("🛡️ ADMIN PANEL",callback_data="adm:refresh",style="success")])
    await menu_reply(u,c,"<b>⚙️ 𝐉𝐊 • 𝐂𝐎𝐌𝐌𝐀𝐍𝐃 𝐂𝐄𝐍𝐓𝐄𝐑</b>\n\nChoose a command category.",parse_mode="HTML",reply_markup=InlineKeyboardMarkup(keys))


async def commands_page(u,c,page=0,category="all"):
    if not u.effective_user or not u.effective_chat:
        return
    if u.effective_chat.type!="private":
        await u.effective_message.reply_text("Open the private bot to see the command list.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Open Bot",url=f"https://t.me/{c.bot.username}")]]))
        return
    if category not in ("all","admin","member","group"):
        return
    admin=is_admin(u.effective_user.id)
    if category=="admin" and not admin:
        await menu_reply(u,c,"🔒 Bot Admin Commands are available only to authorized bot admins.",
             reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back",callback_data="features")]]))
        return
    group_names={"groupguard","groupbad","grouptop","groupinactive","groupmod"}
    if category=="group":
        group_rows=tuple(row for _,rows in help_catalog.admin_sections() for row in rows if row[0] in group_names)
        sections=(("🔎 Group search",(
            ("start","","Check the group's automatic search availability"),
            ("search","TITLE","Search for a movie or series; ordinary title messages also work"),
        )),("🛡 Group admin commands",group_rows))
        pages=help_catalog.command_pages(sections,"👥 GROUP COMMANDS",
            "Use moderation commands in your group. They require the appropriate Telegram admin permissions.")
    elif category=="admin":
        sections=tuple((heading,tuple(row for row in rows if row[0] not in group_names))
                       for heading,rows in help_catalog.admin_sections(u.effective_user.id==ADMIN))
        pages=help_catalog.command_pages(sections,"🛠 BOT ADMIN COMMANDS")
    else:
        pages=help_catalog.command_pages(help_catalog.MEMBER_SECTIONS,"👤 MEMBER COMMANDS")
        if category=="all" and admin:
            pages+=help_catalog.command_pages(help_catalog.admin_sections(u.effective_user.id==ADMIN),"🛠 BOT ADMIN COMMANDS")
    page=max(0,min(page,len(pages)-1))
    nav=[]
    prefix="cmdpage:" if category=="all" else f"cmdcat:{category}:"
    if page>0:
        nav.append(InlineKeyboardButton("‹ Previous",callback_data=f"{prefix}{page-1}"))
    if page+1<len(pages):
        nav.append(InlineKeyboardButton("Next ›",callback_data=f"{prefix}{page+1}"))
    keys=[nav] if nav else []
    keys.append([InlineKeyboardButton("🔙 Back",callback_data="features")])
    await menu_reply(u,c,pages[page]+f"\n\nPage {page+1}/{len(pages)}",reply_markup=InlineKeyboardMarkup(keys))


async def about_page(u,c):
    if u.effective_chat.type!="private":
        return
    from html import escape
    username=escape(c.bot.username)
    text=(
        "<b>👑 𝐉𝐊 𝐂𝐈𝐍𝐄𝐌𝐀 𝐂𝐋𝐔𝐁 • ABOUT</b>\n\n"
        "<blockquote>🚩 <b>जय श्री राम</b> 🚩\n\n"
        f"🤖 <b>BOT:</b> @{username}\n"
        "👨‍💻 <b>OWNER:</b> 𝐌𝐑 𝐉𝐊 ⚡\n"
        "🛠 <b>TEAM:</b> JK Support\n"
        "🐍 <b>LIBRARY:</b> Python • PTB • Pyrofork\n"
        "🌐 <b>LANGUAGES:</b> Hindi / English &amp; more\n"
        "🗃 <b>DATABASE:</b> PostgreSQL\n"
        "☁️ <b>HOSTING:</b> Koyeb\n"
        "🟢 <b>BOT STATUS:</b> ONLINE</blockquote>"
    )
    keys=InlineKeyboardMarkup([
        [InlineKeyboardButton("📜 DISCLAIMER",callback_data="about:disclaimer",style="primary")],
        [InlineKeyboardButton("👨‍💻 OWNER SUPPORT",callback_data="support",style="success"),InlineKeyboardButton("📊 STATS",callback_data="about:stats",style="primary")],
        [InlineKeyboardButton("🔙 BACK TO HOME",callback_data="home",style="success")]
    ])
    await menu_reply(u,c,text,parse_mode="HTML",disable_web_page_preview=True,reply_markup=keys)


async def about_disclaimer(u,c):
    if u.effective_chat.type!="private":
        return
    await menu_reply(u,c,
        "📜 <b>JK CINEMA • DISCLAIMER</b>\n\n"
        "Use the catalogue only for media you are authorized to access. Respect creators and applicable rights. "
        "For a copyright concern, incorrect file or account issue, contact Support. "
        "Never share passwords, OTPs or payment PINs.",
        parse_mode="HTML",reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("💬 SUPPORT",callback_data="support",style="success")],
            [InlineKeyboardButton("🔙 BACK TO ABOUT",callback_data="about",style="success")]]))


async def about_stats(u,c):
    if u.effective_chat.type!="private":
        return
    try:
        rows=await db_query("SELECT COUNT(*) FROM catalogue WHERE file_id IS NOT NULL AND file_id<>'' AND kind IN ('video','document') AND file_size>0")
        count=f"{int(rows[0][0]):,}"
    except Exception:
        count="Temporarily unavailable"
    text=("📊 <b>JK CINEMA • LIVE STATS</b>\n\n"
          f"🎬 <b>Indexed media files:</b> {count}\n"
          "🟢 <b>Bot:</b> Online")
    # Only the configured owner can view account/member totals.
    if u.effective_user.id==ADMIN:
        try:
            rows=await db_query("SELECT (SELECT COUNT(*) FROM users),(SELECT COUNT(*) FROM members WHERE expiry>%s)",(int(time.time()),))
            total,vip=rows[0]
            text+=f"\n\n👑 <b>OWNER STATS</b>\n👥 Registered bot users: {total:,}\n💎 Active VIP: {vip:,}"
        except Exception:
            text+="\n\nOwner stats temporarily unavailable."
    await menu_reply(u,c,text,parse_mode="HTML",reply_markup=InlineKeyboardMarkup([
        [InlineKeyboardButton("↻ REFRESH",callback_data="about:stats",style="primary")],
        [InlineKeyboardButton("🔙 BACK TO ABOUT",callback_data="about",style="success")]]))


def verification_settings():
    return sql("SELECT enabled,hours FROM verification_settings WHERE id=1")[0]

def verification_policy():
    enabled,hours=verification_settings()
    return enabled,hours,1,0,0


def next_verification(uid, policy=None, now=None):
    enabled,hours,_,_,_=policy or verification_policy()
    if not enabled:
        return 0
    now=int(time.time()) if now is None else now
    # One valid verification applies for its configured validity window for every non-VIP user.
    rows=sql("SELECT expiry FROM verified_users WHERE uid=%s",(uid,))
    return 0 if rows and rows[0][0]>now else 1


def verified(uid):
    return next_verification(uid)==0


async def verification_access(uid):
    """Read current VIP, verification settings and expiry in a single DB trip."""
    now=int(time.time())
    rows=await db_query("SELECT v.enabled,v.hours,EXISTS(SELECT 1 FROM members WHERE id=%s AND expiry>%s),"
        "EXISTS(SELECT 1 FROM verified_users WHERE uid=%s AND expiry>%s) FROM verification_settings v WHERE v.id=1",
        (uid,now,uid,now))
    if not rows:raise RuntimeError("Verification settings unavailable")
    enabled,hours,premium,valid=rows[0]
    return bool(enabled),int(hours),bool(premium),bool(valid)


def verification_buttons(movie_id=None,batch_key=None):
    suffix=f":{movie_id}" if movie_id else ""
    verify_data=f"verifybatch:{batch_key}" if batch_key else "verify"+suffix
    help_data=f"verifybatchhelp:{batch_key}" if batch_key else "verifyhelp"+suffix
    return [
        [InlineKeyboardButton("♻️ Verify Now",callback_data=verify_data)],
        [InlineKeyboardButton("❓ How to Verify",callback_data=help_data)],
        [InlineKeyboardButton("💎 Get Premium",callback_data="plans")],
        [InlineKeyboardButton(f"🎁 Free Trial • {extras.TRIAL_MINUTES} min",callback_data="extra:trial")],
        [InlineKeyboardButton("🎬 MOVIE APP LINK",callback_data="movieapp:open")],
    ]


async def verification_help(u,c,movie_id=None,batch_key=None):
    if u.effective_chat.type!="private":
        return
    m=u.effective_message
    keys=verification_buttons(movie_id,batch_key)
    # Keep the existing shortlink (when the help button is on a live challenge).
    # Never copy an arbitrary external URL.
    original=getattr(getattr(getattr(u,"callback_query",None),"message",None),"reply_markup",None)
    if original:
        first=original.inline_keyboard[0][0] if original.inline_keyboard and original.inline_keyboard[0] else None
        link=getattr(first,"url",None)
        if link:
            parsed=urlparse(link)
            if parsed.scheme=="https" and parsed.netloc.lower() in ("softurl.in","www.softurl.in"):
                keys[0]=[InlineKeyboardButton("♻️ Verify Now",url=link)]
    # Avoid recursively showing the tutorial button on its own message.
    del keys[1]
    markup=InlineKeyboardMarkup(keys)
    caption="🎬 𝐉𝐊 • 𝐕𝐄𝐑𝐈𝐅𝐘 𝐆𝐔𝐈𝐃𝐄\n━━━━━━━━━━━━━━━━\n▶️ Watch the tutorial\n♻️ Tap Verify Now\n📂 Return to the bot for your file\n\n🔒 Never share passwords or install unknown apps."
    # Version 2 contains the bundled guide; earlier tutorials must not override it.
    from pathlib import Path
    try:
        rows=await db_query("SELECT file_id FROM verification_tutorial WHERE id=2")
        if rows:
            await m.reply_video(video=rows[0][0],caption=caption,reply_markup=markup,supports_streaming=True)
            return
    except Exception:
        logging.warning("Cached verification tutorial unavailable")
    try:
        path=Path(__file__).resolve().parent/"verification_guide.mp4"
        with path.open("rb") as video:
            sent=await m.reply_video(video=video,caption=caption,reply_markup=markup,supports_streaming=True)
        try:
            if sent.video:
                await db_query("INSERT INTO verification_tutorial(id,file_id) VALUES (2,%s) ON CONFLICT(id) DO NOTHING",(sent.video.file_id,))
        except Exception:
            logging.warning("Verification tutorial cache could not be saved")
        return
    except Exception:
        logging.warning("Bundled verification tutorial unavailable")
    await m.reply_text("🎬 Video tutorial is not available yet.\n\n1. Tap Verify Now.\n2. Follow the shortlink safely.\n3. Return via the final Telegram link.\n4. Tap "+("Get All Files" if batch_key else "Get File")+".\nNever share passwords or install unknown apps.",reply_markup=markup)


def current_verification_message(uid,enabled,is_premium):
    """Explain exactly why a user does not need another challenge."""
    if is_premium:
        return "💎 Your Premium is active. You can receive files without verification."
    if not enabled:
        return "🔓 Verification is OFF right now. You can receive eligible files without verification."
    rows=sql("SELECT expiry FROM verified_users WHERE uid=%s",(uid,))
    if rows and rows[0][0]>int(time.time()):
        seconds=max(0,rows[0][0]-int(time.time()))
        hours,minutes=divmod((seconds+59)//60,60)
        remaining=f"{hours}h {minutes}m" if hours else f"{minutes}m"
        return f"✅ Already verified. Free access is valid for another {remaining}. You can receive files now."
    return "Verification status changed. Tap Verify again to check your access."


async def verification_link(u,c,movie_id=None,batch_key=None,access_state=None):
    uid=u.effective_user.id
    m=u.effective_message
    if u.effective_chat.type!="private":
        await m.reply_text("Please open the bot in private chat.")
        return
    enabled,hours,is_premium,valid=access_state if access_state is not None else await verification_access(uid)
    if not enabled or is_premium or valid:
        if batch_key:
            state=await get_batch_state(c,batch_key)
            if state and state.get("batch_busy"):
                await m.reply_text("Verification is not required. Tap Get All Files to continue.",reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("♻️ Get All Files",callback_data=f"batchget:{batch_key}")]]))
            else:
                await deliver_batch(u,c,batch_key)
        elif movie_id:
            await deliver_file(u,c,movie_id)
        else:
            await m.reply_text((await asyncio.to_thread(current_verification_message, uid,enabled,is_premium)))
        return
    api=os.getenv("SOFTURL_API","").strip()
    if not api:
        c.bot_data["verify_last_result"]="SOFTURL_API missing"
        await m.reply_text("Verification temporarily unavailable. Contact admin or choose Premium.",reply_markup=InlineKeyboardMarkup(verification_buttons(movie_id,batch_key)))
        return
    keys=verification_buttons(movie_id,batch_key)
    text=(
        "🔐 JK CINEMA • VERIFICATION\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"✅ Free Access: {hours} hours after verification\n\n"
        "1️⃣ Verify Now पर क्लिक करें।\n"
        "2️⃣ तरीका जानने के लिए How to Verify देखें।\n"
        "3️⃣ Verify होने के बाद Get File दबाएँ।\n\n"
        "💎 Premium: बिना verification एक्सेस।\n"
        f"🎁 Free Trial: {extras.TRIAL_MINUTES} min (एक बार, पात्र members)।\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "🔒 अनजान ऐप इंस्टॉल न करें, OTP या password न दें।")
    # Show the verification page before contacting the external shortlink service.
    # A repeat callback on this same page updates it rather than sending a duplicate.
    prompt=None
    preparing=text+"\n\n⏳ Preparing your verification link…"
    if getattr(u,"callback_query",None) and (getattr(m,"text","") or "").startswith(("🔐 Verification • One step","🔐 JK CINEMA • VERIFICATION")):
        try:
            await m.edit_text(preparing,reply_markup=InlineKeyboardMarkup(keys))
            prompt=m
        except Exception:
            pass
    if prompt is None:
        prompt=await m.reply_text(preparing,reply_markup=InlineKeyboardMarkup(keys))
    async def finish(message,buttons):
        try:
            await prompt.edit_text(message,reply_markup=InlineKeyboardMarkup(buttons))
        except Exception as exc:
            if "message is not modified" in str(exc).casefold():return
            await m.reply_text(message,reply_markup=InlineKeyboardMarkup(buttons))
    try:
        # Same-user updates are serialized. Reuse only a still-valid token for
        # this exact file/batch, with the database as the authority.
        state=getattr(c,"user_data",None)
        cached=state.get("_verification_link") if state is not None else None
        now=int(time.time())
        link=None
        if cached and cached["target"]==(movie_id,batch_key) and cached["expiry"]>now+30:
            rows=await db_query("SELECT 1 FROM verification_tokens WHERE digest=%s AND uid=%s AND expiry>%s",
                               (cached["digest"],uid,now))
            if rows:link=cached["url"]
        if link is None:
            token=secrets.token_urlsafe(24)
            digest=hashlib.sha256(token.encode()).hexdigest()
            destination=f"https://t.me/{c.bot.username}?start=verify_{token}"
            # Reuse HTTPS connections to avoid repeating DNS/TLS handshakes.
            client=c.bot_data.get("verification_http")
            if client is None or client.is_closed:
                client=httpx.AsyncClient(timeout=httpx.Timeout(15,connect=5),limits=httpx.Limits(max_connections=8,max_keepalive_connections=4,keepalive_expiry=45))
                c.bot_data["verification_http"]=client
            response=await asyncio.wait_for(client.get("https://softurl.in/api",params={"api":api,"url":destination}),timeout=15)
            response.raise_for_status()
            data=response.json()
            link=data.get("shortenedUrl","")
            parsed=urlparse(link)
            if str(data.get("status","")).casefold()!="success" or parsed.scheme!="https" or parsed.netloc.lower() not in ("softurl.in","www.softurl.in") or not parsed.path.strip("/"):
                raise ValueError("Unexpected shortlink response")
            expiry=int(time.time())+1800
            # Replace old token and persist new one in one transaction before showing its URL.
            await db_query("WITH removed AS (DELETE FROM verification_tokens WHERE uid=%s) "
                           "INSERT INTO verification_tokens(digest,uid,expiry,stage,movie_id,batch_key) VALUES (%s,%s,%s,1,%s,%s)",
                           (uid,digest,uid,expiry,movie_id,batch_key))
            if state is not None:
                state["_verification_link"]={"target":(movie_id,batch_key),"digest":digest,"expiry":expiry,"url":link}
        c.bot_data["verify_last_result"]="Link created successfully"
    except httpx.HTTPStatusError as exc:
        c.bot_data["verify_last_result"]=f"SoftURL HTTP {exc.response.status_code}"
        await finish(text+"\n\n⚠️ Verification link unavailable. Tap Verify Now to retry.",keys)
        return
    except Exception as exc:
        # Do not log the key, the response body or the private verification URL.
        c.bot_data["verify_last_result"]="Shortlink error: "+type(exc).__name__
        await finish(text+"\n\n⚠️ Verification link unavailable. Tap Verify Now to retry.",keys)
        return
    keys[0]=[InlineKeyboardButton("♻️ Verify Now",url=link)]
    await finish(text,keys)


async def complete_verification(u,c,token):
    uid=u.effective_user.id
    m=u.effective_message
    digest=hashlib.sha256(token.encode()).hexdigest()
    now=int(time.time())
    policy=(await asyncio.to_thread(verification_policy))
    rows=(await db_query("SELECT stage,movie_id,batch_key FROM verification_tokens WHERE digest=%s AND uid=%s AND expiry>%s",(digest,uid,now)))
    if not rows:
        await m.reply_text("Invalid or expired link. Use /verify to try again.")
        return
    stage,movie_id,batch_key=rows[0]
    if batch_key:
        keys=[[InlineKeyboardButton("♻️ Get All Files",callback_data=f"batchget:{batch_key}")]]
    elif movie_id:
        keys=[[InlineKeyboardButton("📂 Get File",callback_data=f"movie:{movie_id}")]]
    else:
        keys=[]
    site_url=cinema_site_url(uid)
    if not movie_id and not batch_key and site_url:
        keys.append([cinema_site_button(site_url)])
    keys.append([InlineKeyboardButton("🏠 Home",callback_data="home")])
    is_premium=(await asyncio.to_thread(active, uid))
    if not policy[0] or is_premium:
        (await db_query("DELETE FROM verification_tokens WHERE digest=%s AND uid=%s",(digest,uid)))
        await m.reply_text((await asyncio.to_thread(current_verification_message, uid,policy[0],is_premium)),reply_markup=InlineKeyboardMarkup(keys))
        return
    required=(await asyncio.to_thread(next_verification, uid,policy,now))
    if required!=1 or stage!=1:
        await m.reply_text("Verification status changed. Open your file again.",reply_markup=InlineKeyboardMarkup(keys))
        return
    expiry=now+policy[1]*3600
    saved=(await db_query("WITH consumed AS (DELETE FROM verification_tokens WHERE digest=%s AND uid=%s AND expiry>%s AND stage=%s RETURNING uid) "
              "INSERT INTO verified_users(uid,expiry,stage,checked_at) SELECT uid,%s,%s,%s FROM consumed "
              "ON CONFLICT(uid) DO UPDATE SET expiry=EXCLUDED.expiry,stage=EXCLUDED.stage,checked_at=EXCLUDED.checked_at RETURNING uid",
              (digest,uid,now,stage,expiry,stage,now)))
    if not saved:
        await m.reply_text("Link already used. Open the original file again.",reply_markup=InlineKeyboardMarkup(keys))
        return
    message="✅ Verification successful! "
    message+="Tap Get All Files to continue." if batch_key else "Tap Get File to continue." if movie_id else "Search for your file."
    await m.reply_text(message,reply_markup=InlineKeyboardMarkup(keys))
    await log_member_event(c,u.effective_user,"verify",now,expiry=expiry)


async def show_verification_status(u,c):
    if not is_admin(u.effective_user.id) or u.effective_chat.type!="private":
        return
    enabled,hours=(await asyncio.to_thread(verification_settings))
    uid=u.effective_user.id
    is_vip=(await asyncio.to_thread(active, uid))
    valid=(await db_query("SELECT expiry FROM verified_users WHERE uid=%s AND expiry>%s",(uid,int(time.time()))))
    result=c.bot_data.get("verify_last_result","No link attempted in this run")
    await u.effective_message.reply_text(
        f"Verification: {'ON' if enabled else 'OFF'}\nSteps: 1\nValidity: {hours} hours\n"
        f"SOFTURL_API: {'configured' if os.getenv('SOFTURL_API','').strip() else 'missing'}\n"
        f"Your Premium: {'ACTIVE (bypass)' if is_vip else 'inactive'}\n"
        f"Your verification: {'already valid' if valid else 'not verified'}\n"
        f"Last link check: {result}\n\n"
        "Use /verify to test; /verifyresetme clears only your own verification (not Premium).")


async def start(u,c):
    reset_support(c)
    vip_features.clear_state(c)
    if u.effective_chat.type!="private":
        enabled=await asyncio.to_thread(group_filter_enabled,u.effective_chat.id)
        if enabled:
            vip_reactions.for_update(u,c,"welcome",db_query)
        await u.effective_message.reply_text(
            "✅ Type a movie or series title directly. No setup command needed." if enabled else
            "This database, log or storage chat is excluded from auto-filter.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🎬 MOVIE APP LINK",url=f"https://t.me/{c.bot.username}?start=movieapp")]]))
        return
    if getattr(c,"user_data",None) is not None:
        c.user_data.pop("font_until",None)
        c.user_data.pop("voice_until",None)
        c.user_data.pop("voice_lang",None)
        c.user_data.pop("ai_photo",None)
    uid=u.effective_user.id
    ref=extras.referrer_id(c.args[0],uid) if u.message and c.args else None
    joined_at=int(time.time())
    if ref is not None:
        new=await extras.register_referral(db_query,uid,ref,now=joined_at)
    else:
        new=await db_query("INSERT INTO users(id,joined_at) VALUES (%s,%s) ON CONFLICT DO NOTHING RETURNING id",(uid,joined_at))
    if new:
        await log_member_event(c,u.effective_user,"new",joined_at,referred=ref is not None)
        await operations.notify_registration(c,ADMIN,uid)
    if u.message and c.args and c.args[0]=="movieapp":
        await movie_app_page(u,c)
        return
    if u.message and c.args and c.args[0]=="premium":
        await plans_command(u,c)
        return
    if u.message and c.args and c.args[0].startswith("post_"):
        query=await movie_posts.lookup(db_query,c.args[0][5:])
        if not query:
            await u.effective_message.reply_text("This movie post is unavailable. Search for the title instead.")
            return
        if not is_admin(u.effective_user.id) and not (await db_query("SELECT private_enabled FROM search_preferences WHERE id=1"))[0][0]:
            await u.effective_message.reply_text("Private searching is disabled.")
            return
        await listing(u.effective_message,c,name=query,strict=True)
        return
    if u.message and c.args and c.args[0].startswith("weblink_"):
        try:
            linked=await web_portal.link_account(db_query,uid,c.args[0][8:])
        except Exception:
            linked=False
            logging.warning("Website account link unavailable")
        await u.effective_message.reply_text("✅ Website linked. Existing VIP and daily allowance now sync with this bot." if linked else "Link expired or an account is already linked. Sign in to the website and request a new link.")
        return
    if u.message and c.args and c.args[0].startswith("mini_"):
        value=c.args[0][5:]
        if not mini_app.configured(media_stream.browser_base()):
            await u.effective_message.reply_text("Mini App is unavailable. Search in the bot instead.")
            return
        if not is_admin(uid) and not (await db_query("SELECT private_enabled FROM search_preferences WHERE id=1"))[0][0]:
            await u.effective_message.reply_text("Private searching is disabled.")
            return
        if value.isascii() and value.isdecimal() and len(value)<=19 and 0<int(value)<=9223372036854775807:
            await deliver_file(u,c,int(value))
        return
    if u.message and c.args and c.args[0].startswith("file_"):
        value=c.args[0][5:]
        if u.effective_chat.type=="private" and value.isascii() and value.isdigit() and len(value)<=18:
            await deliver_file(u,c,int(value))
        return
    if u.message and c.args and c.args[0].startswith("batch_"):
        await deliver_batch(u,c,c.args[0][6:])
        return
    if u.message and c.args and c.args[0].startswith("verify_"):
        if u.effective_chat.type!="private":
            return
        await complete_verification(u,c,c.args[0][7:])
        return
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from html import escape
    hour=datetime.now(ZoneInfo("Asia/Kolkata")).hour
    greeting="GOOD MORNING ☀️" if hour<12 else "GOOD AFTERNOON 🌤️" if hour<17 else "GOOD EVENING 🌆" if hour<21 else "GOOD NIGHT 🌙"
    name=escape((u.effective_user.first_name or "Member")[:80])
    lang,is_premium=await vip_features.welcome_status(db_query,u.effective_user.id)
    vip_reactions.for_update(u,c,"welcome",db_query,is_premium)
    welcome=(await db_query("SELECT welcome FROM bot_preferences WHERE id=1"))[0][0]
    caption=(
        "<blockquote>🚩 <b>जय श्री राम</b> 🚩</blockquote>\n\n"
        f'<b><a href="tg://user?id={uid}">{name}</a>{" 💎" if is_premium else ""}, <i>{greeting}</i></b>\n\n'
        f'<b>💥 ᴍʏ ɴᴀᴍᴇ ɪs #{escape(c.bot.username)}</b>\n'
        '<b>📚 ɪ ᴘʀᴏᴠɪᴅᴇ ᴍᴏᴠɪᴇs + sᴇʀɪᴇs</b>\n'
        '<b>🌿 sᴇɴᴅ ᴍᴏᴠɪᴇ ɴᴀᴍᴇ &amp; sᴇᴇ ᴍᴀɢɪᴄ</b>\n'
        '<b>🇮🇳 ᴄʀᴇᴀᴛᴇᴅ ʙʏ ᴍʀ ᴊᴋ ❤️🤍</b>'
    )
    import re
    welcome=re.sub(r"\bVJ\b","JK",welcome,flags=re.IGNORECASE)
    # Keep intentional admin custom text, but suppress redundant old greetings.
    defaults={"✦ jk • smart filter\n\nsend a movie name to search the catalogue.","welcome to vip cinema","welcome to vip cinema!"}
    if welcome.strip() and welcome.strip().casefold() not in defaults:
        caption+="\n\n"+escape(welcome[:220])
    # Only the private /start (and Home) menu is permanent. Deep-link
    # deliveries, group replies and all other responses retain normal cleanup.
    with chat_cleanup.keep_welcome():
        if getattr(u,"callback_query",None):
            await menu_reply(u,c,caption,parse_mode="HTML",reply_markup=home(c.bot.username,lang,cinema_site_url(uid)))
            return
        photo=os.getenv("WELCOME_PHOTO_ID","").strip()
        if photo:
            try:
                await u.effective_message.reply_photo(photo,caption=caption,parse_mode="HTML",reply_markup=home(c.bot.username,lang,cinema_site_url(uid)),**media_spoilers.send_kwargs(c,"photo"))
                return
            except Exception:
                logging.warning("Welcome photo unavailable")
        await u.effective_message.reply_text(caption,parse_mode="HTML",reply_markup=home(c.bot.username,lang,cinema_site_url(uid)))

def size_label(size):
    if size is None:
        return ""
    for unit,divisor in (("GB",1024**3),("MB",1024**2),("KB",1024)):
        if size>=divisor:
            return f"[{size/divisor:.1f} {unit}] "
    return f"[{size} B] "

def search_result_data(mode,name,page,selections,strict=False,suggest=True):
    # Keep result-link preference live; cached values are only catalogue metadata.
    # Access checks and per-user state are never cached.
    key=(mode,name.casefold(),page,tuple(sorted(selections.items())),strict,suggest)
    generation,cached=SEARCH_CACHE.lookup(key) if name.strip() else (None,None)
    if cached is None:
        cached=(mongo_catalog.hybrid_search(sql,mode,name,page,selections,strict,suggest)
                if MONGO_INDEX_ENABLED else _uncached_search_result(mode,name,page,selections,strict,suggest))
        if generation is not None:
            SEARCH_CACHE.save(key,generation,cached)
    links_mode=sql("SELECT result_links FROM search_preferences WHERE id=1")[0][0]
    return (*cached,links_mode)


SEARCH_QUERY_SLOTS=3

async def bounded_search(c,*args):
    """Limit expensive Telegram catalogue queries without reducing other update slots."""
    data=c.bot_data
    state=data.get("_search_load")
    if state is None:
        state={"slots":asyncio.Semaphore(SEARCH_QUERY_SLOTS),"active":0,"waiting":0}
        data["_search_load"]=state
    state["waiting"]+=1
    try:
        await state["slots"].acquire()
    finally:
        state["waiting"]-=1
    state["active"]+=1
    try:
        return await asyncio.to_thread(search_result_data,*args)
    finally:
        state["active"]-=1
        state["slots"].release()


def _uncached_search_result(mode,name,page,selections,strict=False,suggest=True):
    import re
    where,args=build_where(mode,name,selections)
    if strict:
        where+=" AND file_id IS NOT NULL AND file_id<>'' AND kind IN ('video','document')"
    # A short first page already proves the total; avoid scanning the catalogue
    # twice for missing or rare titles. Popular titles still get exact counts.
    first_rows=None
    if page==0:
        first_rows=sql("SELECT id,name,file_size FROM catalogue WHERE "+where+" ORDER BY id DESC LIMIT %s",args+[PAGE_SIZE+1])
    total=len(first_rows) if first_rows is not None and len(first_rows)<=PAGE_SIZE else sql("SELECT COUNT(*) FROM catalogue WHERE "+where,args)[0][0]
    terms=re.findall(r"[^\W_]+",name.casefold())[:12]
    corrected=""
    suggestions=[]
    # Do not suggest a different title simply because a selected filter has no matches.
    if suggest and not strict and not total and all(v=="all" for v in selections.values()) and terms and len("".join(terms))>=3:
        fixed,suggestions=lookup_spelling(sql,mode,terms,group=suggest=="group")
        if fixed:
            fixed_where,fixed_args=build_where(mode,fixed,selections)
            fixed_total=sql("SELECT COUNT(*) FROM catalogue WHERE "+fixed_where,fixed_args)[0][0]
            if fixed_total:
                corrected=fixed
                where,args,total=fixed_where,fixed_args,fixed_total
                first_rows=None
    pages=max(1,(total+PAGE_SIZE-1)//PAGE_SIZE)
    page=max(0,min(page,pages-1))
    rows=first_rows[:PAGE_SIZE] if first_rows is not None and page==0 else sql("SELECT id,name,file_size FROM catalogue WHERE "+where+" ORDER BY id DESC LIMIT %s OFFSET %s",args+[PAGE_SIZE,page*PAGE_SIZE])
    return total,pages,page,rows,corrected,suggestions


def result_requester(user):
    """Capture the actual requester, not the bot that authored edited results."""
    uid=getattr(user,"id",None)
    if not isinstance(uid,int) or isinstance(uid,bool) or uid<=0 or getattr(user,"is_bot",False):
        return None
    name=getattr(user,"full_name",None) or " ".join(
        str(value) for value in (getattr(user,"first_name",None),getattr(user,"last_name",None)) if value)
    name=" ".join((name or getattr(user,"username",None) or "Member").split())[:100]
    return (uid,name or "Member")


def requester_line(requester):
    from html import escape
    if not requester:
        return ""
    uid,name=requester
    if not isinstance(uid,int) or isinstance(uid,bool) or uid<=0:
        return ""
    return f'👤 <b>Requested by:</b> <a href="tg://user?id={uid}">{escape(name)}</a>'


# Optional cosmetic progress only: never wait for Telegram sticker I/O on
# the result path. Limit the extra API load, especially in busy groups.
SEARCH_STICKER_MAX_ACTIVE=4
SEARCH_STICKER_DELAY=0.15
SEARCH_STICKER_LIFETIME=20
SEARCH_STICKER_IO=dict(connect_timeout=2,read_timeout=3,write_timeout=3,pool_timeout=0.2)


class SearchSticker:
    def __init__(self,m,c,enabled=True):
        self.m=m
        self.c=c
        self.done=asyncio.Event()
        self.enabled=enabled
        self.task=None

    def start(self,matched_group=False):
        if not self.enabled or self.task is not None or self.done.is_set():
            return
        # Existing mocks/unsupported contexts must work without this extra UI.
        data=getattr(self.c,"bot_data",None)
        app=getattr(self.c,"application",None)
        if not isinstance(data,dict) or not getattr(app,"running",False):
            return
        chat_id=self.m.chat_id
        group=self.m.chat.type in ("group","supergroup")
        if not group and self.m.chat.type!="private":
            return
        state=data.setdefault("_search_stickers",dict(active=set(),last={},file_id=None,pause=0))
        now=time.monotonic()
        if (len(state["active"])>=SEARCH_STICKER_MAX_ACTIVE or chat_id in state["active"]
                or now<state["pause"] or now-state["last"].get(chat_id,-100)<(8 if group else 2)):
            return
        state["active"].add(chat_id)
        state["last"].pop(chat_id,None)
        state["last"][chat_id]=now
        while len(state["last"])>256:
            state["last"].pop(next(iter(state["last"])))
        work=self._run(state,chat_id,0 if matched_group else SEARCH_STICKER_DELAY)
        try:
            self.task=app.create_task(work)
        except Exception:
            work.close()
            state["active"].discard(chat_id)
            logging.debug("Search sticker scheduling unavailable")

    def finish(self):
        # Signalling an event is synchronous; even a failed sticker upload
        # must never hold up result delivery or the next request.
        self.done.set()

    async def _run(self,state,chat_id,delay):
        sent=None
        try:
            if delay:
                try:
                    await asyncio.wait_for(self.done.wait(),timeout=delay)
                    return
                except asyncio.TimeoutError:
                    pass
            if self.done.is_set():
                return
            sticker=state["file_id"]
            if not sticker:
                import base64
                from io import BytesIO
                sticker=BytesIO(base64.b64decode(SEARCH_STICKER_WEBM))
                sticker.name="mini_search.webm"
            sent=await self.m.reply_sticker(sticker=sticker,disable_notification=True,**SEARCH_STICKER_IO)
            await chat_cleanup.queue_search_sticker(db_query,sent,CLEANUP_EXCLUDED,SEARCH_STICKER_LIFETIME)
            file_id=getattr(getattr(sent,"sticker",None),"file_id",None)
            if file_id:
                state["file_id"]=file_id
            try:
                await asyncio.wait_for(self.done.wait(),timeout=SEARCH_STICKER_LIFETIME)
            except asyncio.TimeoutError:
                pass
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # No retry on this search. A later search can upload the local
            # asset again if Telegram rejected a cached file reference.
            if type(exc).__name__=="BadRequest":
                state["file_id"]=None
            state["pause"]=max(state["pause"],time.monotonic()+30)
            logging.debug("Search sticker unavailable")
        finally:
            try:
                if sent is not None:
                    # The existing durable chat-cleanup queue also covers
                    # this message if immediate deletion fails.
                    await sent.delete(**SEARCH_STICKER_IO)
                    await chat_cleanup.forget_search_cleanup(db_query,chat_id,sent.message_id)
            except Exception:
                logging.debug("Immediate search sticker deletion unavailable")
            finally:
                state["active"].discard(chat_id)


SEARCH_STICKER_WEBM=(
    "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"
)


def remember_search_page(c,key,state):
    states=c.user_data.setdefault("search_pages",{})
    states[key]=state
    while len(states)>30:
        states.pop(next(iter(states)))


async def save_search_page(c,key,state,group):
    if group:
        await db_query("INSERT INTO group_search_pages(key,chat,state,expires) VALUES (%s,%s,%s::jsonb,%s)",
                       (key,state["chat"],json.dumps(state),state["created"]+3600))
    else:
        remember_search_page(c,key,state)


async def load_group_search_page(key,chat=None):
    import re
    if not re.fullmatch(r"[a-f0-9]{12}",key or ""):
        return None
    query="SELECT chat,state FROM group_search_pages WHERE key=%s AND expires>%s AND chat<0"
    args=(key,int(time.time()))
    if chat is not None:
        query+=" AND chat=%s"
        args+=(chat,)
    rows=await db_query(query,args)
    if not rows:
        return None
    origin,state=rows[0]
    if isinstance(state,str):
        state=json.loads(state)
    if not isinstance(state,dict) or origin>=0 or state.get("chat")!=origin or (chat is not None and chat!=origin):
        return None
    if int(time.time())-state["created"]>=3600:
        return None
    # Never share mutable per-recipient batch state.
    return json.loads(json.dumps(state))


async def listing(m,c,mode="all",name="",page=0,edit=False,quality="all",language="all",season="all",episode="all",year="all",strict=False,quiet=False,requester=None,smart=False):
    from html import escape
    selections=dict(quality=quality,language=language,season=season,episode=episode,year=year)
    name=name.strip()[:150]
    loading=SearchSticker(m,c,enabled=bool(name and not edit))
    if not quiet:
        loading.start()
    try:
        total,pages,page,rows,corrected,suggestions,links_mode=await bounded_search(c,mode,name,page,selections,strict,"group" if quiet and smart else not quiet)
        if quiet and not rows and not (smart and suggestions):
            return False
        if quiet:
            loading.start(matched_group=True)
        if name and not edit:
            try: await vip_features.record_search(db_query)
            except Exception: logging.warning("Search counter unavailable")
        group=m.chat.type in ("group","supergroup")
        requester=requester if group else None
        key=secrets.token_hex(6)
        state=dict(mode=mode,name=corrected or name,selections=selections,page=page,pages=pages,chat=m.chat_id,ids=[r[0] for r in rows],created=int(time.time()),strict=strict,requester=requester)
        await save_search_page(c,key,state,group)
        def filter_button(kind,label):
            field,_,_=FILTERS[kind]
            chosen=selections[field]
            if chosen!="all":
                label+=" • "+(f"S{int(chosen):02d}" if kind=="sn" else f"E{int(chosen):02d}" if kind=="ep" else filter_label(kind,chosen))
            return InlineKeyboardButton(label,callback_data=f"fm:{key}:{kind}:0",style="success" if chosen!="all" else "primary")

        keys=[
            [filter_button("lg","🎭 ᴄʜᴏᴏsᴇ ʟᴀɴɢᴜᴀɢᴇ")],
            [filter_button("ql","✨ ǫᴜᴀʟɪᴛʏ"),filter_button("yr","📅 ʏᴇᴀʀ")],
            [filter_button("sn","🍿 sᴇᴀsᴏɴ"),filter_button("ep","🎬 ᴇᴘɪsᴏᴅᴇ")],
        ]
        if rows:
            keys.append([InlineKeyboardButton("♻️ sᴇɴᴅ ᴀʟʟ",url=f"https://t.me/{c.bot.username}?start=batch_{key}",style="primary")])
        if group:
            # Display the searched (or corrected) title; do not invent external metadata.
            title=escape((corrected or name or (mode.title()+" files")).upper()[:150])
            header=f"{'✅' if rows else '🔎'} <b>Movie / Series:</b> {title}"
            mention=requester_line(requester)
            text=header+("\n"+mention if mention else "")+f"\n📁 <b>Files found:</b> {total}"
        else:
            text=f"<b>{'✅' if rows else '🔎'} Results for {escape(name or mode.title())}</b>\n\n<b>Files found:</b> {total}"
        labels=[FILTERS[k][1]+": "+filter_label(k,selections[FILTERS[k][0]]) for k in FILTERS if selections[FILTERS[k][0]]!="all"]
        if labels:
            text+="\n"+escape(" | ".join(labels))
        if rows:
            links=[]
            for number,(i,n,size) in enumerate(rows,start=page*PAGE_SIZE+1):
                label=(size_label(size)+(n or "Untitled")[:220]).strip()
                url=f"https://t.me/{c.bot.username}?start=file_{i}"
                if links_mode:
                    links.append(f'♻️ <b><a href="{url}">{escape(label)} ({number})</a></b>')
                else:
                    keys.append([InlineKeyboardButton("📁 "+label[:90],url=url,style="primary")])
            if links:
                text+="\n\n"+"\n\n".join(links)
        else:
            text+="\n\nNo matching files. Change a filter or search again."
        nav=[]
        if page>0:
            nav.append(InlineKeyboardButton("⪻ ʙᴀᴄᴋ",callback_data=f"pg:{key}:{page-1}",style="primary"))
        nav.append(InlineKeyboardButton(f"JUMP PAGE {page+1}/{pages}",callback_data=f"jump:{key}:0" if pages>1 else "noop",style="success"))
        if page+1<pages:
            nav.append(InlineKeyboardButton("ɴᴇxᴛ ⪼",callback_data=f"pg:{key}:{page+1}",style="primary"))
        keys.append(nav)
        keys.append([InlineKeyboardButton("🎬 MOVIE APP LINK",url=f"https://t.me/{c.bot.username}?start=movieapp",style="success")])
        if corrected:
            text+="\n\n✨ Smart correction: "+escape(corrected[:150])
        elif not rows and suggestions:
            text+="\n\n✨ Spelling suggestions — tap the correct title:"
            for suggestion in suggestions:
                sid=secrets.token_hex(6)
                await save_search_page(c,sid,dict(state,name=suggestion,page=0,ids=[]),group)
                keys.append([InlineKeyboardButton(suggestion[:80],callback_data=f"pg:{sid}:0",style="success")])
        if any(v!="all" for v in selections.values()):
            keys.append([InlineKeyboardButton("Reset Filters",callback_data=f"reset:{key}",style="danger")])
        if edit:
            await m.edit_text(text,parse_mode="HTML",disable_web_page_preview=True,reply_markup=InlineKeyboardMarkup(keys))
        else:
            sent=await m.reply_text(text,parse_mode="HTML",disable_web_page_preview=True,reply_markup=InlineKeyboardMarkup(keys))
            loading.finish()
            if group:
                await chat_cleanup.queue_group_search(db_query,m,sent,CLEANUP_EXCLUDED)
            user=getattr(m,"from_user",None)
            if not group and user and not getattr(user,"is_bot",False) and not getattr(m,"sender_chat",None):
                event=("found" if rows else "missing") if name else "search"
                vip_reactions.schedule(c,m,event,getattr(user,"id",None),db_query)
        return True

    finally:
        loading.finish()


async def page_jump_menu(m,key,state,raw,requester):
    """Bounded inline-UI only: no capturing unrelated group chat messages."""
    from html import escape
    pages=max(1,int(state.get("pages",1)))
    current=max(1,min(pages,int(state["page"])+1))
    if not raw or not raw.isascii() or not raw.isdecimal() or len(raw)>19:
        return
    number=int(raw)
    if number>pages:
        return
    def go(page,label=None):
        # User-facing page numbers are 1-based; query offsets are 0-based.
        return InlineKeyboardButton(label or (f"✓ {page}" if page==current else str(page)),
                                    callback_data=f"pg:{key}:{page-1}",style="success" if page==current or label and label.startswith("✅") else "primary")
    def enter(value,label):
        return InlineKeyboardButton(label,callback_data=f"jump:{key}:{value}" if 0<=value<=pages and value!=number else "noop",style="danger" if label=="Clear" else "primary")
    text=(f"📄 <b>Choose Page</b>\n\n"
          f"Search: {escape(state['name'] or state['mode'].title())}\n"
          f"Current page: {current}/{pages}")
    mention=requester_line(requester)
    if m.chat.type in ("group","supergroup") and mention:
        text+="\n"+mention
    if pages<=24:
        text+="\n\nSelect the page number you want."
        keys=[[go(n) for n in range(start,min(start+4,pages+1))] for start in range(1,pages+1,4)]
    else:
        text+=f"\n\nEnter a page number (1–{pages}) using the keypad.\nSelected: <b>{number if number else '—'}</b>"
        nearby=range(max(1,current-1),min(pages,current+1)+1)
        keys=[[go(1,"⏮ First"),go(pages,"Last ⏭")],[go(i) for i in nearby]]
        for start in (1,4,7):
            keys.append([enter(number*10+i,str(i)) for i in range(start,start+3)])
        keys.append([enter(number//10,"⌫"),enter(number*10,"0"),enter(0,"Clear")])
        keys.append([go(number,f"✅ Go to page {number}") if number else InlineKeyboardButton("Enter a page number",callback_data="noop",style="primary")])
    keys.append([go(current,"⪻ Back to Results")])
    await m.edit_text(text,parse_mode="HTML",reply_markup=InlineKeyboardMarkup(keys))


async def search_callback(u,c,d):
    q=u.callback_query
    parts=d.split(":")
    action,key=parts[:2]
    if q.message.chat.type in ("group","supergroup"):
        state=await load_group_search_page(key,q.message.chat_id)
    else:
        state=c.user_data.get("search_pages",{}).get(key)
    if not state or state["chat"]!=q.message.chat_id or int(time.time())-state["created"]>=3600:
        await q.message.reply_text("This search has expired. Please search the title again.")
        return
    if q.message.chat.type!="private" and not (await asyncio.to_thread(group_filter_enabled, q.message.chat_id)):
        await q.message.reply_text("Group filtering is disabled.")
        return
    if q.message.chat.type=="private" and not is_admin(u.effective_user.id) and not (await db_query("SELECT private_enabled FROM search_preferences WHERE id=1"))[0][0]:
        await q.message.reply_text("Private searching is disabled.")
        return
    requester=state.get("requester") if "requester" in state else (
        result_requester(u.effective_user) if q.message.chat.type in ("group","supergroup") else None)
    if action=="jump":
        if len(parts)==3:
            await page_jump_menu(q.message,key,state,parts[2],requester)
        return
    if action=="fm":
        kind=parts[2]
        if kind not in FILTERS:
            return
        field,label,values=FILTERS[kind]
        page=max(0,min(int(parts[3]),(len(values)-1)//12))
        choices=values[page*12:(page+1)*12]
        selected=state["selections"][field]
        width=2 if kind=="lg" else 3
        keys=[[InlineKeyboardButton(("✓ " if selected==v else "")+filter_label(kind,v),callback_data=f"apply:{key}:{kind}:{v}",style="success" if selected==v else "primary") for v in choices[i:i+width]] for i in range(0,len(choices),width)]
        if len(values)>12:
            nav=[]
            if page:
                nav.append(InlineKeyboardButton("⪻",callback_data=f"fm:{key}:{kind}:{page-1}",style="primary"))
            nav.append(InlineKeyboardButton(f"{page+1}/{(len(values)+11)//12}",callback_data="noop",style="success"))
            if (page+1)*12<len(values):
                nav.append(InlineKeyboardButton("⪼",callback_data=f"fm:{key}:{kind}:{page+1}",style="primary"))
            keys.append(nav)
        keys.append([InlineKeyboardButton("⪻ ʙᴀᴄᴋ ᴛᴏ ᴍᴀɪɴ ᴘᴀɢᴇ",callback_data=f"pg:{key}:{state['page']}",style="success")])
        from html import escape
        filter_text=f"<b>Choose {escape(field.title())} ↓</b>\n\nSearch: {escape(state['name'] or state['mode'].title())}"
        mention=requester_line(requester)
        if q.message.chat.type in ("group","supergroup") and mention:
            filter_text+="\n"+mention
        await q.message.edit_text(filter_text,parse_mode="HTML",reply_markup=InlineKeyboardMarkup(keys))
        return
    # Older result keyboards still work until their cached search expires.
    if action in ("batch","batchyes"):
        if q.message.chat.type!="private":
            await q.message.reply_text("Receive all files from this page in private chat.",reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("♻️ Send All",url=f"https://t.me/{c.bot.username}?start=batch_{key}",style="primary")]]))
        else:
            await deliver_batch(u,c,key)
        return
    selections=dict(state["selections"])
    page=state["page"]
    if action=="apply":
        kind,value=parts[2:4]
        if kind not in FILTERS or value not in FILTERS[kind][2]:
            return
        selections[FILTERS[kind][0]]=value
        page=0
    elif action=="pg":
        if len(parts)!=3 or not parts[2].isascii() or not parts[2].isdecimal() or len(parts[2])>19:
            return
        page=int(parts[2])
        if "pages" in state and page>=state["pages"]:
            return
    elif action=="reset":
        selections={k:"all" for k in selections}
        page=0
    await listing(q.message,c,state["mode"],state["name"],page=page,edit=True,strict=state.get("strict",False),requester=requester,**selections)


async def get_batch_state(c,key):
    import re
    if not re.fullmatch(r"[a-f0-9]{12}",key or ""):
        return None
    state=c.user_data.get("search_pages",{}).get(key)
    if state and int(time.time())-state["created"]<3600:
        return state if state.get("ids") else None
    shared=await load_group_search_page(key)
    if not shared or not shared.get("ids"):
        return None
    # Concurrent requests by the same recipient reuse its existing cursor.
    current=c.user_data.get("search_pages",{}).get(key)
    if current and int(time.time())-current["created"]<3600:
        return current if current.get("ids") else None
    remember_search_page(c,key,shared)
    return shared


async def deliver_batch(u,c,key):
    if u.effective_chat.type!="private":
        return
    m=u.effective_message
    state=await get_batch_state(c,key)
    if not state:
        await m.reply_text("This search has expired. Please search again.")
        return
    # Group pages are shared; each recipient still passes all normal delivery checks.
    if state["chat"]<0 and not await asyncio.to_thread(group_filter_enabled,state["chat"]):
        await m.reply_text("Group filtering is disabled.")
        return
    ids=state["ids"][:PAGE_SIZE]
    if state.get("batch_busy"):
        await m.reply_text("This batch is already sending.")
        return
    if state.get("batch_cursor",0)>=len(ids):
        await m.reply_text("All files from this page were already requested. Search again for a new batch.")
        return
    state["batch_busy"]=True
    try:
        while state.get("batch_cursor",0)<len(ids):
            cursor=state.get("batch_cursor",0)
            try:
                delivered=await deliver_file(u,c,ids[cursor],batch_key=key)
            except Exception:
                logging.warning("Batch delivery interrupted")
                await m.reply_text("Delivery interrupted. Tap to retry the remaining files.",reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("♻️ Retry remaining",callback_data=f"batchget:{key}")]]))
                return
            if delivered is None:
                # Force-subscribe or verification prompt includes a retry for this same batch.
                return
            state["batch_cursor"]=cursor+1
            if delivered:
                state["batch_sent"]=state.get("batch_sent",0)+1
                await asyncio.sleep(1.1)
        await m.reply_text(f"✅ Sent {state.get('batch_sent',0)}/{len(ids)} files from this page.",reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Home",callback_data="home")]]))
    finally:
        state["batch_busy"]=False


async def missing_subscriptions(bot,uid):
    if is_admin(uid) or not (await db_query("SELECT enabled FROM fsub_settings WHERE id=1"))[0][0]:
        return []
    missing=[]
    for channel,link in await db_query("SELECT id,link FROM fsub_channels ORDER BY id"):
        member=await bot.get_chat_member(channel,uid)
        if member.status=="left" and await db_query("SELECT uid FROM fsub_requests WHERE channel=%s AND uid=%s",(channel,uid)):
            continue
        if not group_member_present(member):
            missing.append(link)
    return missing


async def resume_fsub(c,uid,token=None):
    """Claim a single pending intent, then use the normal private delivery gates."""
    now=int(time.time())
    rows=await db_query("SELECT token,movie_id,batch_key,batch_state FROM fsub_pending WHERE uid=%s AND expires>%s",(uid,now))
    if not rows or (token and rows[0][0]!=token):
        return "expired"
    current,movie_id,batch_key,state=rows[0]
    if await missing_subscriptions(c.bot,uid):
        return "waiting"
    if not is_admin(uid):
        banned,maintenance=(await db_query("SELECT EXISTS(SELECT 1 FROM banned_users WHERE uid=%s),maintenance FROM bot_preferences WHERE id=1",(uid,)))[0]
        if banned or maintenance:
            return "restricted"
    claimed=await db_query("DELETE FROM fsub_pending WHERE uid=%s AND token=%s AND expires>%s RETURNING uid",(uid,current,int(time.time())))
    if not claimed:
        return "expired"
    app=getattr(c,"application",None)
    data=app.user_data[uid] if app is not None else getattr(c,"user_data",{})
    ctx=SimpleNamespace(bot=c.bot,bot_data=c.bot_data,user_data=data,application=app,args=[])
    chat=SimpleNamespace(type="private",id=uid)
    msg=SimpleNamespace(chat=chat,chat_id=uid,
        reply_text=partial(c.bot.send_message,uid),reply_video=partial(c.bot.send_video,uid),
        reply_document=partial(c.bot.send_document,uid),reply_photo=partial(c.bot.send_photo,uid))
    update=SimpleNamespace(effective_user=SimpleNamespace(id=uid,is_bot=False),effective_chat=chat,
                           effective_message=msg,message=None,callback_query=None)
    if batch_key:
        local=data.get("search_pages",{}).get(batch_key)
        if state and (not local or int(time.time())-local["created"]>=3600):
            remember_search_page(ctx,batch_key,state)
        await deliver_batch(update,ctx,batch_key)
    else:
        await deliver_file(update,ctx,movie_id)
    return "resumed"


async def resume_fsub_event(c,uid):
    try:
        await resume_fsub(c,uid)
    except Exception:
        logging.warning("Automatic force-subscribe resume unavailable")


async def join_request(u,c):
    request=u.chat_join_request
    if request and await db_query("SELECT id FROM fsub_channels WHERE id=%s",(request.chat.id,)):
        await db_query("INSERT INTO fsub_requests VALUES (%s,%s) ON CONFLICT DO NOTHING",(request.chat.id,request.from_user.id))
        await resume_fsub_event(c,request.from_user.id)


async def membership_changed(u,c):
    change=u.chat_member
    if change:
        uid=change.new_chat_member.user.id
        await db_query("DELETE FROM fsub_requests WHERE channel=%s AND uid=%s",(change.chat.id,uid))
        joined=not group_member_present(change.old_chat_member) and group_member_present(change.new_chat_member)
        if change.chat.type in ("group","supergroup") and joined:
            await welcome_group_members(c,change.chat,[change.new_chat_member.user],getattr(change,"date",None))
        if joined and await db_query("SELECT id FROM fsub_channels WHERE id=%s",(change.chat.id,)):
            await resume_fsub_event(c,uid)


async def subscription_ok(u,c,movie_id,batch_key=None):
    uid=u.effective_user.id
    try:
        missing=await missing_subscriptions(c.bot,uid)
    except Exception:
        await u.effective_message.reply_text("Membership check unavailable. Please try later.")
        return False
    if not missing:
        return True
    retry=f"batchget:{batch_key}" if batch_key else f"movie:{movie_id}"
    automatic=False
    try:
        state=await get_batch_state(c,batch_key) if batch_key and getattr(c,"user_data",None) is not None else None
        if not batch_key or state:
            token=secrets.token_hex(12)
            now=int(time.time())
            snapshot={k:state[k] for k in ("ids","chat","created","batch_cursor","batch_sent") if k in state} if state else None
            expires=min(now+3600,state["created"]+3600) if state else now+3600
            await db_query("INSERT INTO fsub_pending(uid,token,movie_id,batch_key,batch_state,expires,checked) VALUES (%s,%s,%s,%s,%s::jsonb,%s,0) ON CONFLICT(uid) DO UPDATE SET token=EXCLUDED.token,movie_id=EXCLUDED.movie_id,batch_key=EXCLUDED.batch_key,batch_state=EXCLUDED.batch_state,expires=EXCLUDED.expires,checked=0",
                           (uid,token,movie_id,batch_key,json.dumps(snapshot) if snapshot else None,expires))
            retry=f"fsubretry:{token}"
            automatic=True
    except Exception:
        logging.warning("Could not save pending force-subscribe delivery")
    keys=[[InlineKeyboardButton("📢 Join Now" if len(missing)==1 else f"📢 Join Channel {i}",url=link)] for i,link in enumerate(missing,1)]
    keys.append([InlineKeyboardButton("✅ Check Again" if automatic else "✅ Try Again",callback_data=retry)])
    await u.effective_message.reply_text("🔐 𝐉𝐊 • 𝐉𝐎𝐈𝐍 𝐓𝐎 𝐔𝐍𝐋𝐎𝐂𝐊\n━━━━━━━━━━━━━━━━\n📢 Join all required channels.\n✅ Access is checked automatically.\n📂 Your requested file resumes after access is confirmed." if automatic else "Join the required channels, then tap Try Again.",reply_markup=InlineKeyboardMarkup(keys))
    return False


async def fsub_worker(app):
    """Bounded recovery for missed membership updates and pending requests after restart."""
    c=SimpleNamespace(bot=app.bot,bot_data=app.bot_data,application=app)
    while True:
        try:
            now=int(time.time())
            await db_query("DELETE FROM fsub_pending WHERE expires<=%s",(now,))
            rows=await db_query("SELECT uid,token FROM fsub_pending WHERE expires>%s AND checked<=%s ORDER BY checked,uid LIMIT 8",(now,now-30))
            for uid,token in rows:
                await db_query("UPDATE fsub_pending SET checked=%s WHERE uid=%s AND token=%s",(now,uid,token))
                update=SimpleNamespace(effective_user=SimpleNamespace(id=uid),effective_chat=None)
                await app.update_processor.do_process_update(update,resume_fsub_event(c,uid))
        except asyncio.CancelledError:
            raise
        except Exception:
            logging.warning("Force-subscribe recovery check unavailable")
        await asyncio.sleep(15)


async def buttons(u,c):
    from telegram.error import BadRequest
    q=u.callback_query
    try:
        await q.answer()
    except BadRequest as exc:
        if "query is too old" in str(exc).lower() or "query id is invalid" in str(exc).lower():
            return
        raise
    uid=u.effective_user.id
    d=q.data
    if isinstance(d,str) and d.startswith(koyeb_deploy.PREFIX):
        await redeploy_callback(u,c)
        return
    if d.startswith((group_clone.PREFIX,developer_studio.PREFIX,sponsored_ads.PREFIX)):
        # Callback buttons in old, already-sent messages may remain visible.
        # Only allow legacy cancellation/support actions, never new orders.
        if q.message.chat.type=="private" and q.message.chat.id==uid:
            if d.startswith(developer_studio.PREFIX+"cancel:"):
                await developer_studio.callback(u,c,db_query,is_admin)
            elif d.startswith(sponsored_ads.PREFIX+"cancel:"):
                await sponsored_ads.callback(u,c,db_query,is_admin)
            elif is_admin(uid) and d.startswith((sponsored_ads.PREFIX+"reject:",sponsored_ads.PREFIX+"stop:")):
                await sponsored_ads.callback(u,c,db_query,is_admin)
            else:
                await retired_reply(u)
        return
    if d.startswith(("postpub:","postconfirm:","postcancel:","postchange:")):
        if q.message.chat.type!="private" or q.message.chat.id!=uid:
            return
        action,value=d.split(":",1)
        if action=="postpub":
            if index_wizard_state(c):
                await q.message.reply_text("Finish the index request or use /indexcancel first.")
                return
            reset_support(c)
            vip_features.clear_state(c)
            for key in ("font_until","voice_until","voice_lang"):
                c.user_data.pop(key,None)
            await movie_posts.begin_publish(q.message,c,db_query,uid,value)
        else:
            await movie_posts.finish_publish(q.message,c,uid,action,value)
        return
    vip_features.clear_state(c)
    if d=="postnew":
        await post_command(u,c,args=[])
        return
    # Older Telegram messages can still contain a retired button. Never
    # reactivate the removed tools or contact any media/image API.
    if d=="aiphoto" or d.startswith(("aiphoto:","quality:")):
        if q.message.chat.type=="private":
            await q.message.reply_text("This feature has been removed. Open /start for the current menu.")
        return
    if d.startswith("fsubretry:"):
        if q.message.chat.type=="private":
            try:
                result=await resume_fsub(c,uid,d.split(":",1)[1])
                if result=="waiting":
                    await q.message.reply_text("Join all required channels first. File delivery will resume automatically.")
                elif result=="expired":
                    await q.message.reply_text("Request already handled or expired. Search again if needed.")
                elif result=="restricted":
                    await q.message.reply_text("Access temporarily restricted.")
            except Exception:
                await q.message.reply_text("Membership check unavailable. Please try later.")
        return
    if d.startswith("mp:"):
        reset_support(c)
        page_action=d.split(":")[1]
        view=menu_view(u,c) if page_action in ("requests","episodes","actors","reports","requestnew","follownew","actornew","actorfind","unfollow","actorremove") else u
        await member_plus.route(view,c,db_query,admin_ids(),d)
        return
    if d.startswith("vf:"):
        reset_support(c)
        page_action=d.split(":")[1]
        view=menu_view(u,c,"plans" if page_action in ("vip","coupon","redeem") else "advanced") if page_action in ("vip","coming","surprise","watchlist","history","redeem","details","coupon","cancel","search","language","lang","alerts","alerttoggle","historyclear","historytoggle","remove") else u
        await vip_features.route(view,c,db_query,d,STARS_PLANS,owner=is_admin(uid))
        return
    if not (d in ("support","supportcancel") or d.startswith("supportreply:")):
        reset_support(c)
    if d.startswith("extra:"):
        if q.message.chat.type=="private":
            await extra_user_action(u,c,d[6:])
        return
    if d.startswith("ops:"):
        await ops_user_action(u,c,d[4:])
        return
    if d=="support":
        await support_begin(u,c)
        return
    if d=="supportcancel":
        await support_cancel(u,c)
        return
    if d.startswith("supportreply:"):
        await support_reply_begin(u,c,d.split(":",1)[1])
        return
    if d.startswith("adm:"):
        if not is_admin(uid) or q.message.chat.type!="private":
            return
        action=d[4:]
        if action.startswith("ops_"):
            await ops_admin_action(u,c,action[4:])
            return
        if action.startswith("db_"):
            await database_action(u,c,action[3:])
            return
        if action=="extras":
            await extras.admin_page(q.message,db_query,c)
            return
        if action=="spoilertoggle":
            await media_spoilers.toggle(db_query,c.bot_data)
            await extras.admin_page(q.message,db_query,c)
            return
        if action=="reacttoggle":
            await vip_reactions.toggle(db_query,c.bot_data)
            await extras.admin_page(q.message,db_query,c)
            return
        if action.startswith("extra_"):
            await extras.admin_action(q.message,db_query,c,action[6:])
            return
        if action in ("pm","resultmode"):
            column={"pm":"private_enabled","resultmode":"result_links"}[action]
            sql("UPDATE search_preferences SET "+column+"=NOT "+column+" WHERE id=1")
        if action=="protect":
            rows=await db_query("UPDATE search_preferences SET protect=NOT protect WHERE id=1 RETURNING protect")
            if rows and rows[0][0]:
                await db_query("DELETE FROM stream_grants")
        if action=="verifystatus":
            await show_verification_status(u,c)
            return
        if action=="paymentqr":
            await payment_qr_check(u,c)
            return
        if action=="dashboard":
            await vip_features.admin_dashboard(q.message,db_query)
            return
        if action in ("code7","code30"):
            await vip_features.make_code(q.message,db_query,7 if action=="code7" else 30,1,24)
            return
        if action=="couponhelp":
            await q.message.reply_text("🎟️ Create a discount coupon using /makecoupon PLAN PERCENT USES HOURS. Example: /makecoupon month 20 5 24. Member opens /coupon; VIP activates only after actual Stars payment.")
            return
        if action=="comingmanage":
            await vip_features.coming_page(q.message,db_query,owner=True)
            await q.message.reply_text("Add: /comingadd YYYY-MM-DD TITLE. Remove with the buttons above or /comingremove ID.")
            return
        if action.startswith("comingdel:"):
            value=action.split(":",1)[1]
            if vip_features.valid_id(value):
                await vip_features.remove_coming(q.message,db_query,int(value))
            return
        if action in ("clone","cloneopts","cloneassign") or action.startswith("give:"):
            if uid==ADMIN:
                await q.message.reply_text("Clone Bot is no longer available. Open /admin for current controls.")
            return
        if action=="webfree":
            await q.message.reply_text("Website Premium ON/OFF has moved to the owner’s My Account page on JK Cinema.")
            return
        if action=="stream":
            rows=await db_query("UPDATE stream_settings SET enabled=NOT enabled,share_epoch=share_epoch+1 WHERE id=1 RETURNING enabled")
            if rows and not rows[0][0]:
                await db_query("DELETE FROM stream_grants")
        if action=="sharelinks":
            rows=await db_query("WITH changed AS (UPDATE stream_settings SET share_links=NOT share_links,share_epoch=share_epoch+1 WHERE id=1 RETURNING share_links), "
                                "revoked AS (DELETE FROM stream_grants WHERE expiry IS NULL AND EXISTS(SELECT 1 FROM changed WHERE NOT share_links)) "
                                "SELECT share_links FROM changed")
            if rows:
                await q.message.reply_text("Permanent public sharing: "+("ON — new links can be opened by anyone." if rows[0][0] else "OFF — existing permanent links revoked; new links expire."),reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Back to Admin",callback_data="adm:refresh")]]))
            return
        if action=="mediastatus":
            enabled,protected=(await db_query("SELECT ss.enabled,sp.protect FROM stream_settings ss JOIN search_preferences sp ON sp.id=1 WHERE ss.id=1"))[0]
            missing=media_stream.configuration_issue()
            server=bool(c.bot_data.get("stream_server")) and media_stream.configured()
            detail="Ready" if server else ("Check "+missing if missing else "Server not active; redeploy and check logs")
            if "HTTPS WEBHOOK_URL" in missing:
                detail+=" — use the public https://your-service.koyeb.app domain"
            await q.message.reply_text(
                f"🎬 MEDIA STATUS\nStreaming: {'ON' if enabled else 'OFF'}\nBrowser server: {detail}\n"
                f"File protection: {'ON — browser blocked' if protected else 'OFF'}\n"
                "Video buttons appear automatically on newly delivered videos. Locked buttons explain why browser access is unavailable.")
            return
        toggles={"fsub":("fsub_settings",),"verify":("verification_settings",),"delete":("delete_settings",)}
        if action in toggles:
            table=toggles[action][0]
            if action=="fsub" and not sql("SELECT id FROM fsub_channels LIMIT 1"):
                await q.message.reply_text("Set AUTH_CHANNEL and optional AUTH_CHANNEL_LINK in deployment variables, or use /fsubadd CHANNEL_ID. Check /fsublist for setup status.")
                return
            if action=="verify" and not os.getenv("SOFTURL_API","").strip():
                await q.message.reply_text("Configure SOFTURL_API first.")
                return
            if action=="delete":
                sql("WITH switched AS (UPDATE delete_settings SET enabled=NOT enabled,group_search_enabled=TRUE WHERE id=1 RETURNING enabled) DELETE FROM pending_deletes WHERE NOT welcome AND NOT group_search AND EXISTS (SELECT 1 FROM switched WHERE NOT enabled)")
            else:
                sql("UPDATE "+table+" SET enabled=NOT enabled WHERE id=1")
        await admin_panel(q.message,edit=False)
    elif d.startswith(("ixconfirm:","ixclose:")):
        await index_confirmation(u,c,d)
    elif d.startswith("ixctl:"):
        await index_control(u,c,d)
    elif d in ("ixpause","ixresume","ixcancel") or d.startswith(("ixyes:","ixno:")):
        if is_admin(uid):
            await q.message.reply_text("Old index control expired. Use /index or /indexresume in private chat.")
    elif d=="all":
        if q.message.chat.type=="private":
            await q.message.reply_text("Recent Files has been removed. Send a title to search.")
    elif d in ("free","vip"):
        if q.message.chat.type!="private" or (not is_admin(uid) and not sql("SELECT private_enabled FROM search_preferences WHERE id=1")[0][0]):
            await q.message.reply_text("Private searching is disabled.")
            return
        await listing(q.message,c,d)
    elif d=="noop":
        return
    elif d.split(":")[0] in ("fm","pg","jump","apply","reset","batch","batchyes"):
        await search_callback(u,c,d)
    elif d=="verify" or d.startswith("verify:"):
        await verification_link(u,c,int(d.split(":")[1]) if ":" in d else None)
    elif d.startswith("verifybatch:"):
        key=d.split(":",1)[1]
        if await get_batch_state(c,key):
            await verification_link(u,c,batch_key=key)
        else:
            await q.message.reply_text("Search expired. Please search again.")
    elif d.startswith("verifybatchhelp:"):
        key=d.split(":",1)[1]
        if q.message.chat.type=="private" and await get_batch_state(c,key):
            await verification_help(u,c,batch_key=key)
    elif d.startswith("batchget:"):
        await deliver_batch(u,c,d.split(":",1)[1])
    elif d=="movieapp:open":
        await movie_app_page(u,c)
    elif d=="movieapp:refresh":
        await movie_app_page(u,c,edit=True)
    elif d=="home":
        await start(u,c)
    elif d=="features":
        await features_page(u,c)
    elif d=="advanced":
        await advanced_page(u,c)
    elif d=="reelmenu":
        await reel_menu(u,c)
    elif d in ("shotmenu","shotcancel"):
        await q.message.reply_text("Video Screenshot has been removed.")
    elif d=="commands":
        await commands_page(u,c)
    elif d.startswith("cmdpage:"):
        page=d.split(":",1)[1]
        if page.isascii() and page.isdecimal() and len(page)<=4:
            await commands_page(u,c,int(page))
    elif d.startswith("cmdcat:"):
        parts=d.split(":")
        if len(parts)==3 and parts[1] in ("admin","member","group") and parts[2].isascii() and parts[2].isdecimal() and len(parts[2])<=4:
            await commands_page(u,c,int(parts[2]),category=parts[1])
    elif d=="about":
        await about_page(u,c)
    elif d=="about:disclaimer":
        await about_disclaimer(u,c)
    elif d=="about:stats":
        await about_stats(u,c)
    elif d=="search":
        c.user_data.pop("font_until",None)
        c.user_data.pop("voice_until",None)
        c.user_data.pop("voice_lang",None)
        c.user_data.pop("ai_photo",None)
        await q.message.reply_text("Send a movie or series name.\nExample: Example Film 2026\nOr use /search Example Film 2026.")
    elif d=="font":
        await font_begin(u,c)
    elif d=="fontcancel":
        await font_cancel(u,c)
    elif d=="voice":
        await voice_begin(u,c)
    elif d.startswith("voicelang:"):
        await voice_choose(u,c,d.split(":",1)[1])
    elif d=="voicecancel":
        await voice_cancel(u,c)
    elif d.startswith("webpay:"):
        if not is_admin(uid) or (q.message.chat.type!="private" and str(q.message.chat_id)!=LOG_CHANNEL):
            return
        parts=d.split(":")
        if len(parts)!=3 or parts[1] not in ("yes","no") or not parts[2].isascii() or not parts[2].isdigit() or len(parts[2])>18:
            return
        rows=await web_portal.review_payment(db_query,int(parts[2]),parts[1]=="yes")
        await q.message.reply_text(("Website payment approved; VIP updated." if parts[1]=="yes" else "Website payment rejected.") if rows else "Already processed or unavailable.")
        if rows:
            try: await q.edit_message_reply_markup(reply_markup=None)
            except Exception: pass
    elif d.startswith("payreview:"):
        if not is_admin(uid) or str(q.message.chat_id)!=LOG_CHANNEL:
            return
        parts=d.split(":")
        if len(parts)!=3:
            return
        _,action,rid=parts
        if action not in ("yes","no") or not rid.isascii() or not rid.isdigit() or len(rid)>18:
            return
        if action=="yes":
            now=int(time.time())
            rows=sql("WITH approved AS (UPDATE payment_requests SET status='approved' WHERE id=%s AND status='pending' AND web_account_id IS NULL RETURNING uid,days,plan,price), grant_vip AS (INSERT INTO members(id,expiry) SELECT uid,%s+days*86400::bigint FROM approved ON CONFLICT(id) DO UPDATE SET expiry=GREATEST(members.expiry,%s)+(EXCLUDED.expiry-%s) RETURNING id,expiry) SELECT g.id,g.expiry,a.days,a.plan,a.price FROM grant_vip g JOIN approved a ON a.uid=g.id",(int(rid),now,now,now))
        else:
            rows=sql("UPDATE payment_requests SET status='rejected' WHERE id=%s AND status='pending' AND web_account_id IS NULL RETURNING uid",(int(rid),))
        if not rows:
            await q.message.reply_text("Already processed.")
            return
        if action=="yes":
            target,expiry,days,plan,price=rows[0]
            await log_premium_event(c,target,now,expiry,"BharatPe (admin approved)",f"₹{price}",days,plan)
        await q.edit_message_reply_markup(reply_markup=None)
        await q.message.reply_text("Payment "+("approved" if action=="yes" else "rejected"))
        try:
            if action=="yes":
                await vip_welcome.notify(c.bot,rows[0][0],rows[0][1],"payment")
            else:
                await c.bot.send_message(rows[0][0],"Payment rejected. Contact admin if paid.")
        except Exception:
            logging.warning("Payment notification failed")
    elif d.startswith("payplan:"):
        if q.message.chat.type!="private":
            return
        plan=d.split(":")[1]
        plans=await price_settings.stars_plans(db_query)
        if plan not in plans:
            await q.message.reply_text("Plan unavailable. Open /plans to refresh.")
            return
        price,days=plans[plan]
        payload=secrets.token_urlsafe(24)
        sql("INSERT INTO stars_orders(payload,uid,price,days) VALUES (%s,%s,%s,%s)",(payload,uid,price,days))
        await c.bot.send_invoice(chat_id=uid,title=f"💎 VIP CLUB • {days} days",description=f"{price} Stars • {days} days of VIP. Automatic activation after confirmed payment. One-time purchase; no automatic renewal.",payload=payload,provider_token="",currency="XTR",prices=[LabeledPrice("VIP membership",amount=price)])
    elif d=="verifyhelp" or d.startswith("verifyhelp:"):
        if q.message.chat.type!="private":
            return
        movie_id=int(d.split(":")[1]) if ":" in d else None
        await verification_help(u,c,movie_id=movie_id)
    elif d=="plans":
        await plans_command(u,c)
    elif d=="starplans":
        await star_plans_command(u,c)
    elif d=="oldpayment":
        await previous_payment_help(u,c)
    elif d=="payhelp":
        await payment_help(u,c)
    elif d=="bharatpe":
        await bharatpe_plans(u,c)
    elif d.startswith("bharatplan:"):
        await bharatpe_checkout(u,c,d.split(":",1)[1])
    elif d.startswith("utrplan:"):
        if q.message.chat.type!="private" or not LOG_CHANNEL:
            return
        plan=d.split(":")[1]
        if plan not in price_settings.BY_NAME or not sql("SELECT name FROM plans WHERE name=%s",(plan,)):
            return
        sql("INSERT INTO selected_payment_plan(uid,plan) VALUES (%s,%s) ON CONFLICT(uid) DO UPDATE SET plan=EXCLUDED.plan,quoted_price=NULL,quoted_days=NULL",(uid,plan))
        await q.message.reply_text("🧾 𝐉𝐊 • 𝐏𝐀𝐘𝐌𝐄𝐍𝐓 𝐑𝐄𝐕𝐈𝐄𝐖\n━━━━━━━━━━━━━━━━\n✅ Already paid?\n🔢 Send your actual 12-digit UTR/RRN.\n🕒 Wait for admin approval.\n\nThis is for previous payments only. Never share an OTP or UPI PIN.")
    elif d=="profile":
        await q.message.reply_text(f"ID: {uid}\nVIP: {'Active' if active(uid) else 'Inactive'}")
    elif d=="trending":
        rows=sql("SELECT c.id,c.name,COUNT(*) FROM movie_popularity p JOIN catalogue c ON c.id=p.movie_id WHERE p.day>=%s GROUP BY c.id,c.name ORDER BY COUNT(*) DESC,c.id DESC LIMIT 10",(int(time.time())//86400-6,))
        if not rows:
            await menu_reply(u,c,"No trending files yet.",reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back",callback_data="advanced")]]))
        else:
            await menu_reply(u,c,"Trending files • last 7 days",reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(n[:65]+f" ({count})",callback_data=f"movie:{i}")] for i,n,count in rows]+[[InlineKeyboardButton("🔙 Back",callback_data="advanced")]]))
    elif d=="requestmovie":
        await member_plus.route(menu_view(u,c),c,db_query,admin_ids(),"mp:requestnew")
    elif d.startswith("browser:"):
        parts=d.split(":")
        if len(parts)==3 and parts[1] in ("watch","download") and parts[2].isascii() and parts[2].isdecimal() and len(parts[2])<=18 and int(parts[2])>0:
            await browser_request(u,c,int(parts[2]),parts[1])
    elif d.startswith(("shotfile:","audioinfo:")):
        await q.message.reply_text("This feature has been removed. Request a new file to see the updated buttons.")
    elif d.startswith("movie:"):
        await deliver_file(u,c,int(d.split(":")[1]))

async def browser_buttons(c,uid,movie_id,name,fid,kind,size,protected,delete_enabled,minutes):
    if (protected or not getattr(c,"bot_data",{}).get("stream_server")
            or not media_stream.configured() or not media_stream.eligible(name,kind,size)):
        return []
    token=secrets.token_urlsafe(32)
    expiry=int(time.time())+min(media_stream.LINK_TTL,minutes*60 if delete_enabled else media_stream.LINK_TTL)
    try:
        rows=await db_query(
             "INSERT INTO stream_grants(digest,uid,movie_id,expiry,file_digest,share_epoch) "
            "SELECT %s,%s,%s,CASE WHEN ss.share_links THEN NULL ELSE %s END,%s,ss.share_epoch "
            "FROM stream_settings ss WHERE ss.id=1 AND ss.enabled "
            "AND EXISTS(SELECT 1 FROM search_preferences WHERE id=1 AND NOT protect) RETURNING digest",
            (media_stream.digest(token),uid,movie_id,expiry,media_stream.digest(fid)))
    except Exception:
        logging.warning("Browser link creation failed")
        return []
    if not rows:
        return []
    base=media_stream.browser_base()
    return [[InlineKeyboardButton("▶️ Streaming",url=base+"/watch/"+token),
             InlineKeyboardButton("⬇️ Download",url=base+"/download/"+token)]]


def unavailable_media_message(uid,feature,require_web=True):
    missing=media_stream.configuration_issue(require_web=require_web)
    text=f"{feature} is not available right now. You can still play or download the original video directly in Telegram."
    if is_admin(uid) and missing:
        text+="\nCheck existing Koyeb variables: "+missing+"."
        if require_web and "HTTPS WEBHOOK_URL" in missing:
            text+="\nWEBHOOK_URL must be the public HTTPS service domain, e.g. https://your-service.koyeb.app (not a Dashboard URL)."

    elif is_admin(uid):
        text+="\nThe media service is unavailable. Check the latest deployment and bot logs."
    return text


async def remember_stream_reference(movie_id,fid,sent,kind):
    """Remember a fresh reference from a successful authorized Telegram delivery."""
    media=getattr(sent,kind,None)
    fresh=getattr(media,"file_id",None)
    unique=getattr(media,"file_unique_id",None)
    chat=getattr(sent,"chat_id",None)
    message=getattr(sent,"message_id",None)
    if not (isinstance(fresh,str) and fresh and isinstance(unique,str) and unique
            and isinstance(chat,int) and isinstance(message,int) and message>0):
        return
    try:
        await db_query("UPDATE catalogue SET stream_reference=%s,stream_reference_source=%s,"
                       "stream_reference_chat=%s,stream_reference_message=%s,unique_file_id=COALESCE(unique_file_id,%s) "
                       "WHERE id=%s AND file_id=%s AND (unique_file_id IS NULL OR unique_file_id=%s)",
                       (fresh,fid,chat,message,unique,movie_id,fid,unique))
    except Exception:
        logging.warning("Media reference refresh unavailable")


async def save_delivered_size(movie_id,fid,media):
    size=getattr(media,"file_size",None)
    if not isinstance(size,int) or size<=0:
        return None
    try:
        rows=await db_query("UPDATE catalogue SET file_size=CASE WHEN file_size IS NULL OR file_size<=0 THEN %s ELSE file_size END WHERE id=%s AND file_id=%s RETURNING file_size",
                            (size,movie_id,fid))
        return rows[0][0] if rows else None
    except Exception:
        logging.warning("Delivered media size backfill failed")
        return None


def matching_delivery(u,row):
    _,fid,kind,_=row[:4]
    media=getattr(u.effective_message,kind,None) if kind in ("video","document") else None
    unique=row[4] if len(row)>4 else None
    # Callback data may be forged. Only reuse metadata from the same file.
    if media and (getattr(media,"file_id",None)==fid or (unique and getattr(media,"file_unique_id",None)==unique)):
        return media
    return None


async def recover_callback_size(u,movie_id,row):
    name,fid,kind,size=row[:4]
    if media_stream.eligible(name,kind,size):
        return size
    media=matching_delivery(u,row)
    if media:
        return await save_delivered_size(movie_id,fid,media)
    return None


async def file_action_keys(c,uid,movie_id,name,fid,kind,size,protected,enabled,minutes,is_premium):
    if mongo_catalog.is_mongo_id(movie_id):
        keys=[]
        if not protected:
            from urllib.parse import urlencode
            share_url="https://t.me/share/url?"+urlencode({"url":f"https://t.me/{c.bot.username}?start=file_{movie_id}","text":"📂 "+(name or "File")[:120]})
            keys.append([InlineKeyboardButton("🔗 Share File",url=share_url)])
        keys.append([InlineKeyboardButton("💎 Premium",callback_data="plans"),InlineKeyboardButton("💬 Support",callback_data="support")])
        return keys
    keys=await browser_buttons(c,uid,movie_id,name,fid,kind,size,protected,enabled,minutes)
    if not keys and media_stream.video_candidate(name,kind):
        # Always render recognizable video actions. Protected media gets locked
        # callback controls (never URLs); browser_request rechecks current settings.
        keys=[[InlineKeyboardButton("🔒 Streaming" if protected else "▶️ Streaming",callback_data=f"browser:watch:{movie_id}"),
               InlineKeyboardButton("🔒 Download" if protected else "⬇️ Download",callback_data=f"browser:download:{movie_id}")]]
    keys.append(vip_features.delivery_keys(movie_id))
    member_keys=list(member_plus.file_buttons(movie_id,name))
    if not protected:
        from urllib.parse import urlencode
        share_url="https://t.me/share/url?"+urlencode({"url":f"https://t.me/{c.bot.username}?start=file_{movie_id}","text":"🎬 "+(name or "Movie")[:120]})
        member_keys.insert(0,InlineKeyboardButton("🔗 Share File",url=share_url))
    keys.extend(member_keys[i:i+2] for i in range(0,len(member_keys),2))
    if media_stream.video_candidate(name,kind):
        keys.append([InlineKeyboardButton("🎬 MOVIE APP LINK",url=f"https://t.me/{c.bot.username}?start=movieapp")])
    keys.append([InlineKeyboardButton("💎 Premium",callback_data="plans"),
                 InlineKeyboardButton("💬 Support",callback_data="support")])
    return keys


async def browser_request(u,c,movie_id,action):
    if u.effective_chat.type!="private" or not u.effective_user:
        return
    uid=u.effective_user.id
    m=u.effective_message
    if mongo_catalog.is_mongo_id(movie_id):
        await m.reply_text("This MongoDB file is available through Telegram delivery. Browser playback is not connected yet.")
        return
    if not await subscription_ok(u,c,movie_id):
        return
    access_state=await verification_access(uid)
    enabled,_,is_premium,valid=access_state
    if enabled and not is_premium and not valid:
        await verification_link(u,c,movie_id,access_state=access_state)
        return
    rows=await db_query("SELECT name,file_id,kind,file_size,unique_file_id FROM catalogue WHERE id=%s",(movie_id,))
    if not rows or not rows[0][1] or not media_stream.video_candidate(rows[0][0],rows[0][2]):
        await m.reply_text("This video file is unavailable.")
        return
    name,fid,kind,_=rows[0][:4]
    protected=(await db_query("SELECT protect FROM search_preferences WHERE id=1"))[0][0]
    if protected or getattr(m,"has_protected_content",False):
        message=("🔒 File Protection is ON. Browser streaming and download are disabled. Play the file in Telegram." if protected else
                 "🔒 This older delivery is protected. Request a new video delivery to use your current settings.")
        if is_admin(uid):
            message+="\nFor your own or licensed videos, use Admin → Protect files to turn protection OFF if you want browser access. Request a new delivery afterward."
            await m.reply_text(message,reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⚙️ Admin settings",callback_data="adm:refresh")]]))
        else:
            await m.reply_text(message)
        return
    if not c.bot_data.get("stream_server") or not media_stream.configured():
        await m.reply_text(unavailable_media_message(uid,"Browser streaming/download"))
        return
    size=await recover_callback_size(u,movie_id,rows[0])
    if not size:
        await m.reply_text("File size could not be recovered. Request the file again to refresh its metadata.")
        return
    enabled,minutes=(await db_query("SELECT enabled,minutes FROM delete_settings WHERE id=1"))[0]
    keys=await browser_buttons(c,uid,movie_id,name,fid,kind,size,protected,enabled,minutes)
    if not keys:
        settings=await db_query("SELECT enabled FROM stream_settings WHERE id=1")
        if settings and not settings[0][0]:
            message="Browser streaming and downloading are currently OFF."
            if is_admin(uid):
                await m.reply_text(message+" Turn it ON in Admin settings.",reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⚙️ Admin settings",callback_data="adm:refresh")]]))
            else:
                await m.reply_text(message)
        else:
            await m.reply_text(unavailable_media_message(uid,"Browser streaming/download"))
        return
    button=keys[0][0 if action=="watch" else 1]
    await m.reply_text("Open or copy your browser link. If permanent sharing is ON, anyone with the link can use it until the admin revokes access.",reply_markup=InlineKeyboardMarkup([[button]]))


@asynccontextmanager
async def file_delivery_notice(message,uid):
    """Best-effort progress for real file sends; never block delivery on UI errors."""
    notice=None
    try:
        notice=await message.reply_text("⏳ Please Wait...\n📂 Preparing your file.")
    except Exception:
        logging.debug("File delivery notice unavailable")
    try:
        yield
    finally:
        if notice is not None:
            try:
                deleted=await notice.delete()
                message_id=getattr(notice,"message_id",None)
                if deleted and isinstance(message_id,int) and message_id>0:
                    # The normal auto-delete queue may have recorded this notice.
                    # Forget only this already-deleted message, never the file.
                    await db_query("DELETE FROM pending_deletes WHERE chat=%s AND message=%s",(uid,message_id))
            except Exception:
                logging.debug("File delivery notice cleanup unavailable")


async def deliver_file(u,c,movie_id,batch_key=None):
    if u.effective_chat.type!="private":
        return
    uid=u.effective_user.id
    mongo_file=mongo_catalog.is_mongo_id(movie_id)
    if mongo_file:
        if not MONGO_INDEX_ENABLED:
            await u.effective_message.reply_text("MongoDB catalogue is not configured.")
            return False
        record=await asyncio.to_thread(mongo_catalog.lookup,movie_id)
        rows=[tuple(record.get(key) for key in ("name","description","file_id","kind","access","file_size"))] if record else []
    else:
        rows=(await db_query("SELECT name,description,file_id,kind,access,file_size FROM catalogue WHERE id=%s",(movie_id,)))
    if not rows:
        await u.effective_message.reply_text("Movie not found")
        vip_reactions.for_update(u,c,"missing",db_query)
        return False
    subscribed=await subscription_ok(u,c,movie_id,batch_key=batch_key) if batch_key else await subscription_ok(u,c,movie_id)
    if not subscribed:
        return
    n,desc,fid,kind,access=rows[0][:5]
    file_size=rows[0][5] if len(rows[0])>5 else None
    access_state=await verification_access(uid)
    verify_enabled,_,is_premium,valid=access_state
    if verify_enabled and not is_premium and not valid:
        await verification_link(u,c,movie_id,batch_key=batch_key,access_state=access_state)
        return
    if fid:
        send={"video":u.effective_message.reply_video,"document":u.effective_message.reply_document,"photo":u.effective_message.reply_photo}.get(kind)
        if send:
            async with file_delivery_notice(u.effective_message,uid):
                enabled,minutes=(await db_query("SELECT enabled,minutes FROM delete_settings WHERE id=1"))[0]
                caption="📂 JK • FILE DELIVERY\n\n"+extras.utf16_limit(n or "Untitled",650)
                if is_premium:
                    caption+="\n\n💎 Premium Access"
                elif enabled:
                    caption+=f"\n\n⏳ File deletes in {minutes} min"
                protected=(await db_query("SELECT protect FROM search_preferences WHERE id=1"))[0][0]
                keys=await file_action_keys(c,uid,movie_id,n,fid,kind,file_size,protected,enabled,minutes,is_premium)
                caption=extras.add_caption(caption,c)
                # Only a real file send consumes the daily free allowance.
                reservation_day=None
                send_kwargs=dict(caption=caption,protect_content=protected,reply_markup=InlineKeyboardMarkup(keys),**media_spoilers.send_kwargs(c,kind))
                if not is_premium and not is_admin(uid):
                    reservation_day=daily_quota.day()
                    if await daily_quota.reserve(db_query,uid,reservation_day) is None:
                        await u.effective_message.reply_text(
                            "🔒 DAILY FILE LIMIT REACHED\nYou have used all 15 free files today. Your allowance resets at 12:00 AM IST.\n💎 VIP members have unlimited file access.",
                            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("💎 UNLIMITED VIP",callback_data="plans",style="success")]]))
                        return
                try:
                    sent=await send(fid,**send_kwargs)
                except Exception as exc:
                    if reservation_day is not None and daily_quota.definite_rejection(exc):
                        try:
                            await daily_quota.refund(db_query,uid,reservation_day)
                        except Exception:
                            logging.warning("Daily file allowance refund unavailable")
                    raise
            if not mongo_file and not protected and media_stream.video_candidate(n,kind):
                await remember_stream_reference(movie_id,fid,sent,kind)
            if not batch_key:
                vip_reactions.for_update(u,c,"delivery",db_query,is_premium,confirmation=sent)
            if not mongo_file and media_stream.video_candidate(n,kind) and not media_stream.eligible(n,kind,file_size):
                # Old catalogue entries may have been indexed without file_size.
                # Telegram's successful delivery contains the actual size, even
                # for large videos. Repair this row without re-indexing.
                actual_size=await save_delivered_size(movie_id,fid,getattr(sent,kind,None))
                if actual_size and not protected and getattr(c,"bot_data",{}).get("stream_server"):
                    try:
                        refreshed=await file_action_keys(c,uid,movie_id,n,fid,kind,actual_size,protected,enabled,minutes,is_premium)
                        await sent.edit_reply_markup(reply_markup=InlineKeyboardMarkup(refreshed))
                    except Exception:
                        logging.warning("Media action keyboard refresh failed")
            if not mongo_file:
                try: await vip_features.record_delivery(db_query,uid,movie_id)
                except Exception: logging.warning("File history unavailable")
            if not mongo_file and not is_admin(uid):
                try:
                    await operations.record_delivery(db_query,uid,movie_id,int(time.time())//86400)
                except Exception:
                    logging.warning("Delivery analytics unavailable")
            if not is_admin(uid) and getattr(c,"bot_data",{}).get("extra_settings",{}).get("referral",True):
                try:
                    rewards=await extras.qualify_referral(db_query,uid)
                    if rewards:
                        await vip_welcome.notify(c.bot,rewards[0][0],rewards[0][1],"referral")
                except Exception:
                    logging.warning("Referral reward processing or notification unavailable")
            return True
    if not fid and kind=="text":
        await u.effective_message.reply_text((n or "Untitled")[:150]+"\n"+(desc or "")[:3000],reply_markup=InlineKeyboardMarkup([vip_features.delivery_keys(movie_id)]))
        try: await vip_features.record_delivery(db_query,uid,movie_id)
        except Exception: logging.warning("File history unavailable")
        return True
    await u.effective_message.reply_text("File unavailable.")
    return False

def group_filter_enabled(chat_id):
    if chat_id in CLEANUP_EXCLUDED:
        return False
    # No enable command is needed; database, log and storage chats stay excluded.
    rows=sql("SELECT NOT EXISTS(SELECT 1 FROM index_channels WHERE id=%s)",(chat_id,))
    return bool(rows and rows[0][0])


def group_member_present(member):
    return member.status in ("member","administrator","creator") or (
        member.status=="restricted" and getattr(member,"is_member",False))


async def welcome_group_members(c,chat,members,date=None,checked=False):
    """Welcome human newcomers once even if both Telegram update types arrive."""
    from html import escape
    if chat.type not in ("group","supergroup") or chat.id in CLEANUP_EXCLUDED:
        return
    users={u.id:u for u in members if not getattr(u,"is_bot",False)
           and isinstance(getattr(u,"id",None),int) and u.id>0}
    if not users:
        return
    if not checked and not await asyncio.to_thread(group_filter_enabled,chat.id):
        return
    joined=int(date.timestamp()) if date is not None else int(time.time())
    # Claim before sending; duplicate CHAT_MEMBER and NEW_CHAT_MEMBERS updates
    # may be processed by different workers. Allow genuine later re-joins.
    claimed=await db_query(
        "INSERT INTO group_welcome_claims(chat,uid,joined) SELECT %s,uid,%s FROM unnest(%s::bigint[]) AS u(uid) "
        "ON CONFLICT(chat,uid) DO UPDATE SET joined=EXCLUDED.joined "
        "WHERE group_welcome_claims.joined<EXCLUDED.joined-10 RETURNING uid",
        (chat.id,joined,list(users)))
    names=[]
    for (uid,) in claimed:
        user=users.get(uid)
        if user is None:
            continue
        name=" ".join((getattr(user,"full_name",None) or getattr(user,"first_name",None) or "Member").split())[:80]
        names.append(f'<a href="tg://user?id={uid}">{escape(name)}</a>')
    group_title=escape((getattr(chat,"title",None) or "the group")[:80])
    for i in range(0,len(names),10):
        text=("👑 <b>𝐉𝐊 • 𝐖𝐄𝐋𝐂𝐎𝐌𝐄</b>\n\n"
              "👋 "+", ".join(names[i:i+10])+"!\n"
              f"🎉 Welcome to <b>{group_title}</b>.\n"
              "🔎 Send a movie or series name.")
        try:
            sent=await c.bot.send_message(chat.id,text,parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🎬 MOVIE APP LINK",url=f"https://t.me/{c.bot.username}?start=movieapp",style="success")]]))
            await chat_cleanup.queue_group_welcome(db_query,sent,CLEANUP_EXCLUDED)
        except Exception:
            logging.warning("New member welcome could not be delivered")


async def group_join_message(u,c):
    """Remove Telegram's join service notification independently of welcome."""
    m=u.effective_message
    chat=u.effective_chat
    members=getattr(m,"new_chat_members",None)
    if not chat or chat.type not in ("group","supergroup") or not members:
        return
    if not await asyncio.to_thread(group_filter_enabled,chat.id):
        return
    # Delete only the actual service message; never delete a member's ordinary text.
    try:
        await c.bot.delete_message(chat_id=chat.id,message_id=m.message_id)
    except Exception as exc:
        kind=type(exc).__name__
        logging.warning("Group join notice could not be deleted (%s)",kind,
                        extra={"safe_error_kind":kind})
    await welcome_group_members(c,chat,members,getattr(m,"date",None),checked=True)


async def bot_group_membership(u,c):
    change=getattr(u,"my_chat_member",None)
    if not change or change.chat.type not in ("group","supergroup"):
        return
    chat_id=change.chat.id
    old=group_member_present(change.old_chat_member)
    new=group_member_present(change.new_chat_member)
    if old and not new:
        await db_query("DELETE FROM pending_deletes WHERE chat=%s",(chat_id,))
        return
    if old or not new or not await asyncio.to_thread(group_filter_enabled,chat_id):
        return
    await db_query("INSERT INTO filter_groups(id,enabled,delete_members) VALUES (%s,TRUE,FALSE) ON CONFLICT(id) DO NOTHING",(chat_id,))
    try:
        await c.bot.send_message(chat_id,
            "👑 JK CINEMA CLUB • WELCOME\n\n"
            "🎬 Movie & Series search is ready!\n"
            "🔎 Type a movie name directly — no command needed.\n"
            "📱 Open Movie App Link for streaming, downloads and music.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🎬 MOVIE APP LINK",url=f"https://t.me/{c.bot.username}?start=movieapp")]]))
    except Exception:
        logging.warning("Group auto-filter welcome could not be delivered")


async def group_guard_message(u,c):
    if await group_guard.inspect(u,c,db_query,CLEANUP_EXCLUDED):
        raise ApplicationHandlerStop


async def group_guard_command(u,c):
    try:
        await group_guard.command(u,c,db_query,CLEANUP_EXCLUDED)
    except Exception:
        logging.warning("Group guard command unavailable")
        await u.effective_message.reply_text("Group guard is temporarily unavailable.")
    raise ApplicationHandlerStop


async def group_search(u,c):
    if not u.effective_user or u.effective_user.is_bot:
        return
    m=u.effective_message
    if getattr(m,"sender_chat",None) or getattr(m,"is_automatic_forward",False):
        return
    name=m.text.strip()
    if not (2<=len(name)<=150) or name.startswith(("http://","https://","@","#")):
        return
    if not await asyncio.to_thread(group_filter_enabled,u.effective_chat.id):
        return
    uid=u.effective_user.id
    if not is_admin(uid):
        allowed,_=extras.spam_check(c,uid)
        if not allowed:
            return
        banned,maintenance=(await db_query("SELECT EXISTS(SELECT 1 FROM banned_users WHERE uid=%s),maintenance FROM bot_preferences WHERE id=1",(uid,)))[0]
        if banned or maintenance:
            return
    # Ordinary conversation should not cause 'no results' spam or be deleted.
    # Smart search runs independently of moderation; honor explicit smart OFF.
    # Require title-like queries and keep unmatched conversation silent.
    smart=False
    if 4<=len(name)<=75 and len(name.split())<=6:
        try:
            config=await group_guard.settings(c,db_query,u.effective_chat.id,CLEANUP_EXCLUDED)
            smart=bool(config and config[4])
        except Exception:
            logging.warning("Group smart search settings unavailable")
    if smart and name.casefold() in {"hello","thanks","thank you","good morning","good night","kaise ho","kya hua","good evening"}:
        smart=False
    opts={"smart":True} if smart else {}
    await listing(m,c,name=name,quiet=True,requester=result_requester(u.effective_user),**opts)


async def plans_command(u,c):
    reset_support(c)
    if u.effective_chat.type!="private":
        await u.effective_message.reply_text("Open the private bot to view Premium.")
        return
    qr_enabled=bharatpe_enabled()
    keys=[]
    if qr_enabled:
        keys.append([InlineKeyboardButton("📲 BHARATPE QR • MANUAL APPROVAL",callback_data="bharatpe",style="success")])
    elif LOG_CHANNEL:
        keys.append([InlineKeyboardButton("🧾 Previous BharatPe receipt / UTR",callback_data="oldpayment")])
    keys.append([InlineKeyboardButton("⭐ TELEGRAM STARS",callback_data="starplans",style="primary")])
    keys.append([InlineKeyboardButton("🎟️ Redeem Code",callback_data="vf:redeem")])
    keys.append([InlineKeyboardButton("🏷️ Discount Coupon",callback_data="vf:coupon"),InlineKeyboardButton("👑 My VIP",callback_data="vf:vip",style="success")])
    keys.extend(extras.menu()[:1])
    if qr_enabled and LOG_CHANNEL:
        keys.append([InlineKeyboardButton("🧾 Previous BharatPe receipt / UTR",callback_data="oldpayment")])
    keys.append([InlineKeyboardButton("💬 Payment Help",callback_data="payhelp"),InlineKeyboardButton("‹ Back",callback_data="home")])
    await menu_reply(u,c,
        "👑 𝐕𝐈𝐏 • 𝐏𝐀𝐘𝐌𝐄𝐍𝐓 𝐂𝐋𝐔𝐁\n"
        "━━━━━━━━━━━━━━━━\n"
        "💎 Verification-free access\n"
        "⚡ Premium tools\n\n"
        "💳 𝐂𝐇𝐎𝐎𝐒𝐄 𝐏𝐀𝐘𝐌𝐄𝐍𝐓 𝐌𝐄𝐓𝐇𝐎𝐃\n"
        + ("📲 BharatPe: manual admin approval.\n" if qr_enabled else
           "🧾 BharatPe: previous receipt review only.\n" if LOG_CHANNEL else "")
        + "⭐ Telegram Stars: automatic activation after confirmed payment.\n\n"
        "Select a method to see available options.",
        reply_markup=InlineKeyboardMarkup(keys))


async def star_plans_command(u,c):
    reset_support(c)
    if u.effective_chat.type!="private":
        await u.effective_message.reply_text("Open the private bot to view Premium.")
        return
    plans=await price_settings.stars_plans(db_query)
    buttons=[InlineKeyboardButton(f"💎 {days}D · ⭐ {price}",callback_data="payplan:"+n,
                                  style="success" if n=="month" else "primary")
             for n,(price,days) in plans.items()]
    keys=[buttons[i:i+2] for i in range(0,len(buttons),2)]
    keys.append([InlineKeyboardButton("🏷️ Discount Coupon",callback_data="vf:coupon"),InlineKeyboardButton("💬 Payment Help",callback_data="payhelp")])
    keys.append([InlineKeyboardButton("‹ Back to Payment Methods",callback_data="plans")])
    await menu_reply(u,c,
        "⭐ 𝐓𝐄𝐋𝐄𝐆𝐑𝐀𝐌 𝐒𝐓𝐀𝐑𝐒 • 𝐕𝐈𝐏\n"
        "━━━━━━━━━━━━━━━━\n"
        "Choose your VIP plan. D = days.\n"
        "Automatic activation after confirmed payment.\n"
        "One-time payment • No automatic renewal."
        + ("\n\nPlans are currently unavailable. Use Payment Help." if not plans else ""),
        reply_markup=InlineKeyboardMarkup(keys))


async def payment_help(u,c):
    if u.effective_chat.type!="private":
        return
    keys=[[InlineKeyboardButton("💳 Payment Methods",callback_data="plans",style="primary"),
           InlineKeyboardButton("👑 My VIP",callback_data="vf:vip",style="success")]]
    if bharatpe_enabled():
        keys.append([InlineKeyboardButton("📲 BharatPe QR",callback_data="bharatpe",style="success")])
    if LOG_CHANNEL:
        keys.append([InlineKeyboardButton("🧾 Previous BharatPe receipt",callback_data="oldpayment")])
    keys.append([InlineKeyboardButton("💬 Contact Support",callback_data="support"),InlineKeyboardButton("🔙 Back",callback_data="plans")])
    await menu_reply(u,c,
        "💳 PAYMENT HELP\n\n"
        "1. Select Telegram Stars, then a VIP plan, and complete checkout.\n"
        "2. VIP activates after Telegram confirms the payment. Check My VIP.\n"
        "3. If payment succeeded but VIP is missing, use /paysupport or Contact Support with your actual receipt.\n\n"
        + ("BharatPe QR: pay the displayed amount and send the actual 12-digit UTR. VIP activates only after an admin verifies receipt. " if bharatpe_enabled() else "Older BharatPe receipts can be reviewed by an admin where enabled. ")
        + "Never share an OTP, UPI PIN or card details.",
        reply_markup=InlineKeyboardMarkup(keys))


def bharatpe_qr_id():
    import re
    value=os.getenv("BHARATPE_QR_FILE_ID","").strip()
    return value if re.fullmatch(r"[A-Za-z0-9_-]{1,1024}",value) else ""


def bharatpe_enabled():
    # Separate explicit deployment opt-in; the compliant Stars-only checkout
    # remains the default. A QR alone must not silently enable new purchases.
    return (os.getenv("BHARATPE_CHECKOUT","off").strip().lower()=="on"
            and bool(bharatpe_qr_id()) and LOG_CHANNEL.startswith("-100")
            and LOG_CHANNEL[1:].isascii() and LOG_CHANNEL[1:].isdigit())


async def bharatpe_plans(u,c):
    if u.effective_chat.type!="private":
        return
    if not bharatpe_enabled():
        await u.effective_message.reply_text("BharatPe QR is unavailable. Use VIP Plans or Payment Help.")
        return
    rows=await db_query("SELECT name,price,days FROM plans WHERE price>0 AND days>0 ORDER BY days")
    buttons=[InlineKeyboardButton(f"💎 {days}D · ₹{price}",callback_data=f"bharatplan:{plan}",style="success" if plan=="month" else "primary")
             for plan,price,days in rows if plan in price_settings.BY_NAME]
    keys=[buttons[i:i+2] for i in range(0,len(buttons),2)]
    keys.append([InlineKeyboardButton("⭐ Telegram Stars",callback_data="starplans"),InlineKeyboardButton("💬 Payment Help",callback_data="payhelp")])
    keys.append([InlineKeyboardButton("‹ Back to Payment Methods",callback_data="plans")])
    await menu_reply(u,c,
        "👑 𝐁𝐇𝐀𝐑𝐀𝐓𝐏𝐄 • 𝐕𝐈𝐏\n━━━━━━━━━━━━━━━━\n"
        "Choose a duration to view its QR and exact rupee amount.\n"
        "🕒 VIP activates after manual admin approval, not on UTR submission.",
        reply_markup=InlineKeyboardMarkup(keys))


async def bharatpe_checkout(u,c,plan):
    if u.effective_chat.type!="private":
        return
    m=u.effective_message
    if not bharatpe_enabled() or plan not in price_settings.BY_NAME:
        await m.reply_text("BharatPe QR is unavailable. Open /plans again.")
        return
    rows=await db_query("SELECT price,days FROM plans WHERE name=%s AND price>0 AND days>0",(plan,))
    if not rows:
        await m.reply_text("Plan unavailable. Open /plans again.")
        return
    price,days=rows[0]
    # Persist the quote before displaying payment instructions, including across deploys.
    await db_query("INSERT INTO selected_payment_plan(uid,plan,quoted_price,quoted_days) VALUES (%s,%s,%s,%s) "
                   "ON CONFLICT(uid) DO UPDATE SET plan=EXCLUDED.plan,quoted_price=EXCLUDED.quoted_price,quoted_days=EXCLUDED.quoted_days",
                   (u.effective_user.id,plan,price,days))
    try:
        await m.reply_photo(photo=bharatpe_qr_id(),caption=(
            "👑 𝐕𝐈𝐏 • 𝐐𝐑 𝐏𝐀𝐘𝐌𝐄𝐍𝐓\n━━━━━━━━━━━━━━━━\n"
            f"💎 Plan: {days} days\n💰 Amount: ₹{price}\n\n"
            "1. Scan the QR and pay the exact amount. Check the recipient before paying.\n"
            "2. Send the actual 12-digit UTR/RRN here (no command needed).\n"
            "3. Wait for the admin to check the received payment. VIP is not automatic.\n"
            "Never send your UPI PIN or OTP."),
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("💬 Payment Help",callback_data="payhelp")],
                                                [InlineKeyboardButton("‹ Change Plan",callback_data="bharatpe")]]))
    except Exception:
        logging.warning("BharatPe QR delivery unavailable")
        await m.reply_text("QR could not be displayed. Do not pay until the QR and amount are visible. Contact admin or use Stars.")


async def payment_qr_check(u,c):
    # Legacy QR diagnostics are restricted to administrators in private chats.
    # This is not a checkout or a method for purchasing VIP.
    if not u.effective_user or not is_admin(u.effective_user.id) or u.effective_chat.type!="private":
        return
    m=u.effective_message
    qr=os.getenv("BHARATPE_QR_FILE_ID","").strip()
    if not qr:
        await m.reply_text("🧾 Legacy QR: NOT CONFIGURED.\nSend a photo to this bot privately with caption /paymentqr, then set BHARATPE_QR_FILE_ID to the returned file ID and redeploy. Stars checkout remains available.")
        return
    import re
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,1024}",qr):
        await m.reply_text("⚠️ Legacy QR: invalid file ID format. Send the QR photo to this bot with caption /paymentqr and use the returned file ID, not a link or a channel ID.")
        return
    try:
        await m.reply_photo(photo=qr,caption="✅ Legacy QR loaded from deployment variables. Admin diagnostic only — not for new VIP purchases.\n"+("QR checkout: ON" if bharatpe_enabled() else "QR checkout: OFF\nCheck BHARATPE_CHECKOUT and LOG_CHANNEL_ID. A QR file ID alone does not enable checkout."),protect_content=True)
    except Exception:
        logging.warning("Legacy QR diagnostic photo unavailable")
        await m.reply_text("⚠️ Legacy QR could not be displayed. Ensure the file ID belongs to this bot, set BHARATPE_QR_FILE_ID again and redeploy. A temporary Telegram error is also possible. Stars checkout remains available.")


async def previous_payment_help(u,c):
    if u.effective_chat.type!="private":
        return
    if not LOG_CHANNEL:
        await u.effective_message.reply_text("Payment receipt review is unavailable. Contact admin.")
        return
    if bharatpe_enabled():
        # The QR menu already lists all rupee plans. Do not duplicate that
        # catalogue in this legacy receipt-review screen or reset a saved quote.
        keys=[
            [InlineKeyboardButton("📲 Open BharatPe QR checkout",callback_data="bharatpe",style="success")],
            [InlineKeyboardButton("💬 Payment Support",callback_data="support")],
            [InlineKeyboardButton("‹ Back to VIP Plans",callback_data="plans")],
        ]
        await menu_reply(u,c,
            "🧾 𝐉𝐊 • 𝐏𝐀𝐘𝐌𝐄𝐍𝐓 𝐑𝐄𝐕𝐈𝐄𝐖\n━━━━━━━━━━━━━━━━\n"
            "✅ Already paid?\n"
            "🔢 Send your actual 12-digit UTR if you already selected a plan.\n"
            "💬 For an older receipt without a selected plan, contact Payment Support.\n"
            "🕒 VIP activates after admin approval.",
            reply_markup=InlineKeyboardMarkup(keys))
        return
    keys=[[InlineKeyboardButton(f"{days} days • ₹{price}",callback_data=f"utrplan:{plan}")] for plan,price,days in sql("SELECT name,price,days FROM plans ORDER BY days")]
    keys.append([InlineKeyboardButton("⭐ Buy Premium with Stars",callback_data="plans")])
    await menu_reply(u,c,"🧾 𝐉𝐊 • 𝐏𝐑𝐄𝐕𝐈𝐎𝐔𝐒 𝐏𝐀𝐘𝐌𝐄𝐍𝐓\n━━━━━━━━━━━━━━━━\n💳 Already paid via BharatPe?\n1. Select your previously paid plan.\n2. Send the actual 12-digit UTR.\n3. Wait for admin approval.\n\nThis menu reviews existing payments, not a new purchase.",reply_markup=InlineKeyboardMarkup(keys))


async def search(u,c):
    reset_support(c)
    if getattr(c,"user_data",None) is not None:
        c.user_data.pop("font_until",None)
        c.user_data.pop("voice_until",None)
        c.user_data.pop("voice_lang",None)
    if u.effective_chat.type=="private" and not is_admin(u.effective_user.id) and not (await db_query("SELECT private_enabled FROM search_preferences WHERE id=1"))[0][0]:
        await u.effective_message.reply_text("Private searching is disabled.")
        return
    if u.effective_chat.type!="private" and not (await asyncio.to_thread(group_filter_enabled, u.effective_chat.id)):
        return
    group=u.effective_chat.type in ("group","supergroup")
    requester=result_requester(u.effective_user) if group and not getattr(u.effective_message,"sender_chat",None) else None
    if not c.args:
        await u.effective_message.reply_text("Send a movie or series title to search. Example: /search Example Film 2026")
        return
    await listing(u.effective_message,c,name=" ".join(c.args),requester=requester)

async def submit_utr(u,c):
    reset_support(c)
    m=u.effective_message
    if m.chat.type!="private":
        return
    if not LOG_CHANNEL:
        await m.reply_text("Payment setup pending.")
        return
    args=list(c.args or [])
    selected=None
    if len(args)==1:
        selected=sql("SELECT plan,quoted_price,quoted_days FROM selected_payment_plan WHERE uid=%s",(u.effective_user.id,))
        if not selected:
            await m.reply_text(usage_examples.usage("utr"))
            return
        args=[selected[0][0],args[0]]
    if len(args)!=2 or len(args[1])!=12 or not args[1].isascii() or not args[1].isdigit():
        await m.reply_text(usage_examples.usage("utr"))
        return
    plan,utr=args
    plan=price_settings.normalize(plan)
    uid=u.effective_user.id
    if selected is None:
        selected=sql("SELECT plan,quoted_price,quoted_days FROM selected_payment_plan WHERE uid=%s",(uid,))
    quote=selected[0] if selected and selected[0][0]==plan else None
    rows=[(quote[1],quote[2])] if quote and quote[1] is not None and quote[2] is not None else sql("SELECT price,days FROM plans WHERE name=%s",(plan,))
    if not rows:
        await m.reply_text("Invalid plan.\n"+usage_examples.usage("utr"))
        return
    price,days=rows[0]
    saved=sql("INSERT INTO payment_requests(uid,plan,price,days,utr) VALUES (%s,%s,%s,%s,%s) ON CONFLICT(utr) DO NOTHING RETURNING id,price,days",(uid,plan,price,days,utr))
    if not saved:
        saved=sql("SELECT id,price,days FROM payment_requests WHERE utr=%s AND uid=%s AND plan=%s AND status='pending'",(utr,uid,plan))
        if not saved:
            await m.reply_text("UTR already submitted. Contact admin.")
            return
    rid,price,days=saved[0]
    try:
        await c.bot.send_message(int(LOG_CHANNEL),f"#PaymentRequest\nUser: {uid}\nPlan: {plan} ({days} days)\nAmount: ₹{price}\nUTR: {utr}\nVerify actual received amount and that this UTR belongs to this payment before approving.",reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ Accept",callback_data=f"payreview:yes:{rid}",style="success"),InlineKeyboardButton("❌ Reject",callback_data=f"payreview:no:{rid}",style="danger")]]))
    except Exception:
        await m.reply_text("Request saved but log delivery failed. Retry the same command.")
        return
    sql("DELETE FROM selected_payment_plan WHERE uid=%s",(uid,))
    await m.reply_text("UTR submitted. Awaiting admin verification.")

SUPPORT_TTL=600
SUPPORT_COOLDOWN=30
SUPPORT_DAILY_LIMIT=20
SUPPORT_MAX_TEXT=1500


def reset_support(c):
    data=getattr(c,"user_data",None)
    if data is not None:
        data.pop("support_mode",None)


async def support_reset_on_command(u,c):
    reset_support(c)
    vip_features.clear_state(c)


def support_mode(c,target=None):
    for key in ("font_until","voice_until","voice_lang","ai_photo"):
        c.user_data.pop(key,None)
    c.user_data["support_mode"]={"target":target,"until":time.time()+SUPPORT_TTL}


def support_private(u):
    return bool(u.effective_user and u.effective_chat and u.effective_chat.type=="private"
                and u.effective_chat.id==u.effective_user.id)


async def support_begin(u,c):
    if not support_private(u):
        return
    if c.user_data.get("index_wizard"):
        await u.effective_message.reply_text("Finish the index request or use /indexcancel first.")
        return
    support_mode(c)
    await menu_reply(u,c,
        "💬 SUPPORT • NEW TICKET\n\nType your question below. It will be sent privately to the bot administrator. "
        "You will receive a ticket number after successful delivery. The admin can reply here.\n\n"
        "📝 Example: Hello Admin, mera verification link open nahi ho raha hai. Please help.\n"
        "Follow-up mein purana ticket number likhein.\n\nDo not send passwords, OTPs or card details.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back",callback_data="supportcancel")]]))


async def support_cancel(u,c):
    if not support_private(u):
        return
    reset_support(c)
    if getattr(u,"callback_query",None):
        await start(u,c)
        return
    await u.effective_message.reply_text("Support closed. Send a movie title to search or use /support again.")


async def support_reply_begin(u,c,value):
    if not support_private(u) or not is_admin(u.effective_user.id):
        return
    if not value.isascii() or not value.isdecimal() or len(value)>18 or not int(value):
        return
    if c.user_data.get("index_wizard"):
        await u.effective_message.reply_text("Finish the index request or use /indexcancel first.")
        return
    target=int(value)
    try:
        available=await db_query("SELECT uid FROM support_rate WHERE uid=%s",(target,))
    except Exception:
        await u.effective_message.reply_text("Support is temporarily unavailable. Try again shortly.")
        return
    if not available:
        await u.effective_message.reply_text("This support request is unavailable.")
        return
    support_mode(c,target)
    await u.effective_message.reply_text(
        f"Replying privately to member {target}. Type your reply below.\nExample: Please try verification again and let me know if it works.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✖ Cancel",callback_data="supportcancel")]]))


async def support_ticket_reply(u,c,tid):
    if not support_private(u) or not is_admin(u.effective_user.id):
        return
    if c.user_data.get("index_wizard"):
        await u.effective_message.reply_text("Finish or cancel the index request first.")
        return
    target=await operations.ticket_target(db_query,tid)
    if target is None:
        await u.effective_message.reply_text("This ticket is unavailable or closed.")
        return
    support_mode(c,target)
    c.user_data["support_mode"]["ticket"]=tid
    await u.effective_message.reply_text(f"Replying to private ticket #{tid}. Type your reply.\nExample: Please try verification again and let me know if it works.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✖ Cancel",callback_data="supportcancel")]]))


async def support_text(u,c,value):
    data=getattr(c,"user_data",None)
    mode=data.get("support_mode") if data is not None else None
    if not mode or not support_private(u):
        return False
    m=u.effective_message
    if mode["until"]<=time.time():
        reset_support(c)
        await m.reply_text("Support session expired. Use /support or tap Reply again. Your message was not sent.")
        return True
    if not value or len(value)>SUPPORT_MAX_TEXT:
        await m.reply_text(f"Please send a text message of up to {SUPPORT_MAX_TEXT} characters.")
        return True
    uid=u.effective_user.id
    target=mode["target"]
    if target is not None:
        if not is_admin(uid):
            reset_support(c)
            return True
        tid=mode.get("ticket")
        if tid is not None and await operations.ticket_target(db_query,tid)!=target:
            reset_support(c)
            await m.reply_text("This ticket is closed or unavailable.")
            return True
        try:
            heading=f"💬 SUPPORT • REPLY TO TICKET #{tid}" if tid is not None else "💬 SUPPORT • ADMIN REPLY"
            await c.bot.send_message(target,heading+"\n\n"+value,
                protect_content=True,reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("💬 Reply",callback_data="support")]]))
        except Exception:
            await m.reply_text("Reply could not be delivered. The member may have blocked the bot. Try again later.")
            return True
        reset_support(c)
        if tid is not None:
            try:
                await operations.ticket_state(db_query,tid,("pending","open","replied"),"replied")
            except Exception:
                logging.warning("Ticket status update failed after reply")
        await m.reply_text("✅ Reply sent to the member.")
        return True
    now=int(time.time())
    # Do not store support message text in the database or send it to a log
    # channel. Reserve a durable per-user anti-spam allowance before relaying.
    try:
        reserved=await db_query(
            "INSERT INTO support_rate(uid,last_sent,day,daily_count) VALUES (%s,%s,%s,1) "
            "ON CONFLICT(uid) DO UPDATE SET last_sent=EXCLUDED.last_sent,day=EXCLUDED.day,"
            "daily_count=CASE WHEN support_rate.day=EXCLUDED.day THEN support_rate.daily_count+1 ELSE 1 END "
            "WHERE support_rate.last_sent<=%s AND (support_rate.day<>EXCLUDED.day OR support_rate.daily_count<%s) RETURNING uid",
            (uid,now,now//86400,now-SUPPORT_COOLDOWN,SUPPORT_DAILY_LIMIT))
    except Exception:
        logging.warning("Support rate check failed")
        await m.reply_text("Support is temporarily unavailable. Your message was not sent; try again shortly.")
        return True
    if not reserved:
        await m.reply_text("Please wait 30 seconds before another support message. Daily limit: 20 messages.")
        return True
    try:
        tid=await operations.create_ticket(db_query,uid)
    except Exception:
        await m.reply_text("Could not create a support ticket. Your message was not sent. Try again shortly.")
        return True
    try:
        await c.bot.send_message(ADMIN,f"📩 SUPPORT TICKET #{tid}\nMember ID: {uid}\n\n{value}",
            protect_content=True,reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("💬 Reply",callback_data=f"adm:ops_ticketreply:{tid}"),
                InlineKeyboardButton("Close",callback_data=f"adm:ops_ticketclose:{tid}")]]))
    except Exception:
        logging.warning("Support message delivery unavailable")
        try: await operations.ticket_state(db_query,tid,("pending",),"failed")
        except Exception: pass
        await m.reply_text("Could not reach support right now. Please try again in 30 seconds.")
        return True
    reset_support(c)
    try:
        await operations.ticket_state(db_query,tid,("pending",),"open")
    except Exception:
        logging.warning("Ticket status update failed after support delivery")
        await m.reply_text(f"✅ Message sent to support (ticket #{tid}), but the status could not be recorded. Keep this number.")
        return True
    await m.reply_text(f"✅ Ticket #{tid} sent to support. The administrator can reply here.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("💬 New ticket",callback_data="support")],[InlineKeyboardButton("🏠 Home",callback_data="home")]]))
    return True


# Instagram downloads are independent of the catalogue. Only one public
# Reel job per instance, no login/cookies, and no queued background backlog.
REEL_MAX_BYTES=45*1024*1024
REEL_DOWNLOAD_TIMEOUT=50
REEL_COOLDOWN=30
REEL_HELP=(
    "📸 𝐉𝐊 • INSTAGRAM REELS\n"
    "━━━━━━━━━━━━━━━━\n"
    "✅ Copy a public Reel link from Instagram.\n"
    "✅ Paste the link directly into this private chat.\n"
    "✅ Receive the MP4 video with source audio when available (up to 45 MB).\n\n"
    "Example: https://www.instagram.com/reel/EXAMPLE_ID/\n"
    "Or: /reel https://www.instagram.com/reel/EXAMPLE_ID/\n\n"
    "Download only your own or authorized Reels. Private, login-required "
    "and unavailable videos are not supported."
)
REEL_UNAVAILABLE=(
    "❌ Reel unavailable. Instagram may require login or restrict access, "
    "or the video may exceed 45 MB. Try a different authorized public Reel. "
    "Private and restricted videos are not supported."
)


def reel_enabled():
    return os.getenv("REELS_ENABLED","1").strip().lower() not in ("0","false","off","no")


def instagram_url(value):
    # Recognize only the exact Instagram host. Never treat an arbitrary
    # website, redirect link or user-supplied URL as a download target.
    try:
        parsed=urlparse(value.strip())
        return parsed.scheme.lower()=="https" and parsed.netloc.lower() in (
            "instagram.com","www.instagram.com","m.instagram.com")
    except (TypeError,ValueError,AttributeError):
        return False


def canonical_reel(value):
    import re
    if not isinstance(value,str) or len(value)>2048 or not instagram_url(value):
        return None
    parsed=urlparse(value.strip())
    if any(ch.isspace() for ch in value.strip()):
        return None
    match=re.fullmatch(r"/(?:reel|reels)/([A-Za-z0-9_-]{1,64})/?",parsed.path)
    if not match:
        return None
    # Drop all tracking parameters and fragments; only the post code leaves
    # the bot. No credentials, host overrides, ports or user info are accepted.
    return f"https://www.instagram.com/reel/{match.group(1)}/"


async def reel_menu(u,c):
    if u.effective_chat.type!="private":
        await u.effective_message.reply_text("Open the private bot to download Reels.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Open Bot",url=f"https://t.me/{c.bot.username}")]]))
        return
    if not reel_enabled():
        await u.effective_message.reply_text("Reel downloader is temporarily unavailable.")
        return
    reset_support(c)
    vip_features.clear_state(c)
    for key in ("font_until","voice_until","voice_lang"):
        c.user_data.pop(key,None)
    await menu_reply(u,c,REEL_HELP,disable_web_page_preview=True,
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("‹ Back",callback_data="home")]]))


async def fetch_public_reel(url,folder):
    """Run an isolated, bounded downloader, without inherited secrets."""
    import sys
    from pathlib import Path
    if url!=canonical_reel(url):
        raise ValueError("Invalid Reel URL")
    folder=Path(folder)
    path=folder/"reel.mp4"
    # Linux/Koyeb child file-size limit also covers servers with missing
    # Content-Length. Prefer original separate video/audio streams when
    # available (some Instagram MP4 variants omit sound), otherwise use
    # the original direct MP4. FFmpeg merges by stream copy, no re-encoding.
    runner=("import resource,runpy;"
        f"resource.setrlimit(resource.RLIMIT_FSIZE,({REEL_MAX_BYTES},{REEL_MAX_BYTES}));"
        "runpy.run_module('yt_dlp',run_name='__main__')")
    argv=[sys.executable,"-c",runner,
        "--ignore-config","--no-plugin-dirs","--no-cache-dir",
        "--no-cookies","--no-cookies-from-browser","--no-js-runtimes",
        "--use-extractors","instagram","--no-playlist","--playlist-items","1",
        "--socket-timeout","8","--retries","0","--fragment-retries","0","--extractor-retries","0",
        "--format",("bestvideo[ext=mp4][protocol^=http][url^='https://']+"
            "bestaudio[ext~='^(m4a|mp4|aac)$'][protocol^=http][url^='https://']/"
            "best[ext=mp4][protocol=https][acodec^=mp4a]/"
            "best[ext=mp4][protocol=https][acodec=aac]/"
            "best[ext=mp4][protocol=https]/bestvideo[ext=mp4][protocol=https]"),
        "--merge-output-format","mp4",
        "--max-filesize",str(REEL_MAX_BYTES),"--fixup","never",
        "--no-progress","--no-warnings","--output","reel.%(ext)s","--",url]
    env={"PATH":os.environ.get("PATH","/usr/local/bin:/usr/bin:/bin"),
         "HOME":str(folder),"LANG":"C.UTF-8"}
    proc=await asyncio.create_subprocess_exec(*argv,cwd=str(folder),env=env,start_new_session=True,
        stdin=asyncio.subprocess.DEVNULL,stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL)
    try:
        rc=await asyncio.wait_for(proc.wait(),REEL_DOWNLOAD_TIMEOUT)
    finally:
        if proc.returncode is None:
            # Kill FFmpeg descendants as well on timeouts or shutdown.
            import signal
            try:
                os.killpg(proc.pid,signal.SIGKILL)
            except ProcessLookupError:
                pass
            await proc.wait()
    if rc or not path.is_file() or not (0<path.stat().st_size<=REEL_MAX_BYTES):
        raise ValueError("Reel unavailable")
    # Verify the expected ISO base media file signature before sending.
    with path.open("rb") as media:
        header=media.read(12)
    if len(header)<12 or header[4:8]!=b"ftyp":
        raise ValueError("Invalid MP4")
    return path


async def reel_has_audio(path):
    """Return True/False for an actual audio stream, or None if probing failed."""
    proc=None
    try:
        proc=await asyncio.create_subprocess_exec(
            "ffprobe","-v","error","-protocol_whitelist","file,pipe",
            "-show_entries","stream=codec_type","-of","json","-i",str(path),
            stdin=asyncio.subprocess.DEVNULL,stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env={"PATH":os.environ.get("PATH","/usr/local/bin:/usr/bin:/bin"),"LANG":"C.UTF-8"})
        output,_=await asyncio.wait_for(proc.communicate(),5)
        if proc.returncode:
            return None
        streams=json.loads(output).get("streams",[])
        if not any(stream.get("codec_type")=="video" for stream in streams):
            return None
        return any(stream.get("codec_type")=="audio" for stream in streams)
    except asyncio.CancelledError:
        raise
    except Exception:
        logging.debug("Reel audio check unavailable")
        return None
    finally:
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()


def reel_audio_caption(has_audio):
    if has_audio is True:
        return "🔊 Audio track included • Tap the video to unmute."
    if has_audio is False:
        return "🔇 No audio track available from Instagram."
    return "🎧 Audio could not be checked • Tap the video to unmute."


async def reel_worker(m,url,state,uid):
    import tempfile
    progress=None
    failure=None
    try:
        try:
            progress=await m.reply_text("⏳ Please wait... Downloading your Reel.",
                disable_notification=True,read_timeout=5,connect_timeout=3,write_timeout=5,pool_timeout=1)
        except Exception:
            # An optional notification must not prevent a successful result.
            logging.debug("Reel progress unavailable")
        with tempfile.TemporaryDirectory(prefix="jk-reel-") as folder:
            path=await fetch_public_reel(url,folder)
            has_audio=await reel_has_audio(path)
            from telegram import InputFile
            with path.open("rb") as media:
                # Stream the file handle rather than allocating an entire
                # additional video-sized bytes object on a small instance.
                video=InputFile(media,filename="Instagram_Reel.mp4",read_file_handle=False)
                await m.reply_video(video=video,supports_streaming=True,
                    caption="✅ 𝐉𝐊 • REEL DOWNLOAD\n📸 Instagram Reel\n"+reel_audio_caption(has_audio)+"\n💾 Save authorized content only.",
                    connect_timeout=5,pool_timeout=2,read_timeout=30,write_timeout=45)
    except asyncio.CancelledError:
        raise
    except asyncio.TimeoutError:
        failure="⏳ Reel download timed out. Try a shorter public Reel later."
    except Exception:
        # Do not expose the original URL, downloader stderr, or internal details.
        logging.debug("Reel download unavailable")
        failure=REEL_UNAVAILABLE
    finally:
        try:
            if failure:
                if progress:
                    try:
                        await progress.edit_text(failure,read_timeout=5,connect_timeout=3,pool_timeout=1)
                    except Exception:
                        await m.reply_text(failure,read_timeout=5,connect_timeout=3,pool_timeout=1)
                else:
                    await m.reply_text(failure,read_timeout=5,connect_timeout=3,pool_timeout=1)
            elif progress:
                await progress.delete(read_timeout=5,connect_timeout=3,pool_timeout=1)
        except Exception:
            logging.debug("Reel status update unavailable")
        finally:
            state["active"].discard(uid)


async def start_reel_download(u,c,value):
    m=u.effective_message
    if u.effective_chat.type!="private":
        await reel_menu(u,c)
        return
    if not reel_enabled():
        await m.reply_text("Reel downloader is temporarily unavailable.")
        return
    url=canonical_reel(value)
    if not url:
        await m.reply_text("Send a full public Instagram Reel link.\n"
            "Example: https://www.instagram.com/reel/EXAMPLE_ID/\n"
            "Open the Reel first; short share redirects and profiles are not supported.",
            disable_web_page_preview=True)
        return
    uid=u.effective_user.id
    state=c.bot_data.setdefault("_reel_jobs",{"active":set(),"last":{}})
    now=time.monotonic()
    if uid in state["active"]:
        await m.reply_text("⏳ Your Reel is already being downloaded.")
        return
    if state["active"]:
        await m.reply_text("⏳ Reel downloader is busy. Try again shortly. Movie search is still available.")
        return
    remaining=REEL_COOLDOWN-(now-state["last"].get(uid,now-REEL_COOLDOWN))
    if remaining>0:
        await m.reply_text(f"Please wait {int(remaining)+1} seconds before another Reel.")
        return
    state["active"].add(uid)
    state["last"].pop(uid,None)
    state["last"][uid]=now
    while len(state["last"])>256:
        state["last"].pop(next(iter(state["last"])))
    task=reel_worker(m,url,state,uid)
    try:
        c.application.create_task(task,update=u)
    except Exception:
        task.close()
        state["active"].discard(uid)
        await m.reply_text("Reel downloader is temporarily unavailable.")


async def reel_command(u,c):
    if not c.args:
        await reel_menu(u,c)
    else:
        await start_reel_download(u,c," ".join(c.args))


async def text_search(u,c):
    value=u.effective_message.text.strip()
    if await support_text(u,c,value):
        return
    state=getattr(c,"user_data",{}).get("vip_input")
    if state and state.get("kind")=="welcome_text":
        vip_features.clear_state(c)
        if is_admin(u.effective_user.id) and u.effective_chat.type=="private" and state.get("until",0)>time.time():
            if 1<=len(value)<=220:
                await db_query("UPDATE bot_preferences SET welcome=%s WHERE id=1",(value,))
                await u.effective_message.reply_text("✅ Welcome message updated.")
            else:
                await u.effective_message.reply_text("Welcome text must have 1–220 characters. Example: Welcome to VIP Cinema! Try again from Admin → Bot Management.")
        return
    if state and state.get("kind")=="custom_caption":
        vip_features.clear_state(c)
        if is_admin(u.effective_user.id) and u.effective_chat.type=="private" and state.get("until",0)>time.time():
            await extras.save_caption(u.effective_message,db_query,c,value)
        return
    if state and state.get("kind") in ("post_publish","post_publish_confirm"):
        if u.effective_chat.type=="private" and u.effective_chat.id==u.effective_user.id:
            await movie_posts.choose_channel(u.effective_message,c,db_query,u.effective_user.id,value)
        else:
            vip_features.clear_state(c)
        return
    if state and state.get("kind")=="post":
        vip_features.clear_state(c)
        if state.get("until",0)>time.time() and await post_draft_access(u):
            await movie_posts.create_post(u.effective_message,c,db_query,value)
        return
    if await member_plus.input_text(u,c,db_query,value,request_submit):
        return
    if await vip_features.input_text(u,c,db_query,value,STARS_PLANS):
        return
    if len(value)==12 and value.isascii() and value.isdigit() and (await db_query("SELECT plan FROM selected_payment_plan WHERE uid=%s",(u.effective_user.id,))):
        old_args=c.args
        try:
            c.args=[value]
            await submit_utr(u,c)
        finally:
            c.args=old_args
        return
    if getattr(c,"user_data",None) is not None:
        if c.user_data.get("voice_until",0)>time.time():
            await voice_result(u,c,value,c.user_data.get("voice_lang") or detect_language(value))
            return
        c.user_data.pop("voice_until",None)
        c.user_data.pop("voice_lang",None)
        until=c.user_data.get("font_until",0)
        if until>time.time():
            await font_result(u,c,value)
            return
        c.user_data.pop("font_until",None)
    # Public Instagram links are not catalogue queries. Other input flows
    # above retain priority; group chatter never starts a Reel download.
    if u.effective_chat.type=="private" and instagram_url(value):
        await start_reel_download(u,c,value)
        return
    # Direct redemption works without a command or prompt and independently of search.
    # Existing explicit support/admin/font/voice/other input flows keep priority.
    if vip_features.private(u) and vip_features.is_redeem_code(value):
        lang=await vip_features.lang_for(db_query,u.effective_user.id)
        success=await vip_features.redeem(u.effective_message,db_query,u.effective_user.id,value,lang)
        vip_reactions.for_update(u,c,"premium" if success else "invalid",db_query,True if success else None)
        return
    if not is_admin(u.effective_user.id) and not (await db_query("SELECT private_enabled FROM search_preferences WHERE id=1"))[0][0]:
        return
    await listing(u.effective_message,c,name=value)


async def premium_tool_access(u,c,tool):
    if u.effective_chat.type!="private":
        await u.effective_message.reply_text("Open the private bot to use "+tool+".")
        return False
    if await asyncio.to_thread(active,u.effective_user.id):
        return True
    c.user_data.pop("font_until",None)
    c.user_data.pop("voice_until",None)
    c.user_data.pop("voice_lang",None)
    c.user_data.pop("ai_photo",None)
    await menu_reply(u,c,
        f"💎 {tool} is available only to active Premium members.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("💎 Buy Premium",callback_data="plans"),InlineKeyboardButton("🔙 Back",callback_data="advanced")]]))
    return False


async def font_begin(u,c):
    reset_support(c)
    if not await premium_tool_access(u,c,"Stylish Fonts"):
        return
    if c.user_data.get("index_wizard"):
        await u.effective_message.reply_text("Finish the index request or use /indexcancel first.")
        return
    c.user_data.pop("voice_until",None)
    c.user_data.pop("voice_lang",None)
    c.user_data.pop("ai_photo",None)
    c.user_data["font_until"]=time.time()+FONT_TTL
    await menu_reply(u,c,
        f"✍️ STYLISH FONT GENERATOR\n\nSend your name or text (up to {MAX_FONT_TEXT} characters).\nFor example: Jaynath VIP\nUse /fontcancel to go back.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back",callback_data="fontcancel")]]))


async def font_cancel(u,c):
    if u.effective_chat.type!="private":
        return
    c.user_data.pop("font_until",None)
    if getattr(u,"callback_query",None):
        await advanced_page(u,c)
        return
    await u.effective_message.reply_text("Font mode closed. Send a title to search or /font to style text.")


async def font_result(u,c,value):
    if not await premium_tool_access(u,c,"Stylish Fonts"):
        return
    from html import escape
    try:
        styles=generate_styles(value)
    except ValueError as exc:
        await u.effective_message.reply_text(str(exc))
        return
    c.user_data.pop("font_until",None)
    c.user_data.pop("voice_until",None)
    c.user_data.pop("voice_lang",None)
    lines=["<b>✍️ STYLISH FONTS</b>","Tap a copy button to use the text in your name or bio.",""]
    keys=[]
    for label,styled in styles:
        lines.append(f"<b>{label}</b>\n<code>{escape(styled)}</code>")
        keys.append(InlineKeyboardButton("📋 "+label,copy_text=CopyTextButton(text=styled)))
    rows=[keys[i:i+2] for i in range(0,len(keys),2)]
    rows.append([InlineKeyboardButton("✍️ Style another text",callback_data="font")])
    await u.effective_message.reply_text("\n\n".join(lines),parse_mode="HTML",reply_markup=InlineKeyboardMarkup(rows))


async def font_command(u,c):
    if u.effective_chat.type!="private":
        await u.effective_message.reply_text("Open the private bot and use /font.")
        return
    if c.user_data.get("index_wizard"):
        await u.effective_message.reply_text("Finish the index request or use /indexcancel first.")
        return
    value=" ".join(c.args or []).strip()
    if value:
        await font_result(u,c,value)
    else:
        await font_begin(u,c)


async def voice_begin(u,c):
    reset_support(c)
    if not await premium_tool_access(u,c,"Voice Generator"):
        return
    if c.user_data.get("index_wizard"):
        await u.effective_message.reply_text("Finish the index request or use /indexcancel first.")
        return
    c.user_data.pop("font_until",None)
    c.user_data.pop("voice_until",None)
    c.user_data.pop("voice_lang",None)
    c.user_data.pop("ai_photo",None)
    await menu_reply(u,c,
        "🔊 TEXT TO VOICE\n\nChoose your voice language.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🇮🇳 Hindi",callback_data="voicelang:hi"),InlineKeyboardButton("🇬🇧 English",callback_data="voicelang:en")],
            [InlineKeyboardButton("🔙 Back",callback_data="voicecancel")]]))


async def voice_choose(u,c,language):
    if language not in VOICE_LANGUAGES or not await premium_tool_access(u,c,"Voice Generator"):
        return
    if c.user_data.get("index_wizard"):
        await u.effective_message.reply_text("Finish the index request or use /indexcancel first.")
        return
    c.user_data.pop("font_until",None)
    c.user_data.pop("ai_photo",None)
    c.user_data["voice_until"]=time.time()+VOICE_TTL
    c.user_data["voice_lang"]=language
    await menu_reply(u,c,
        f"🔊 {VOICE_LANGUAGES[language]} voice\n\nSend your text (up to {MAX_VOICE_TEXT} characters).\nExample: {'नमस्ते दोस्तों' if language=='hi' else 'Welcome to VIP Cinema'}.\nUse /voicecancel to close.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back",callback_data="voicecancel")]]))


async def voice_cancel(u,c):
    if u.effective_chat.type!="private":
        return
    c.user_data.pop("voice_until",None)
    c.user_data.pop("voice_lang",None)
    if getattr(u,"callback_query",None):
        await advanced_page(u,c)
        return
    await u.effective_message.reply_text("Voice mode closed.")


async def voice_result(u,c,value,language):
    if not await premium_tool_access(u,c,"Voice Generator"):
        return
    import io
    try:
        value=validate_voice(value,language)
    except ValueError as exc:
        await u.effective_message.reply_text(str(exc))
        return
    if time.monotonic()-c.user_data.get("voice_last",-1000)<8:
        await u.effective_message.reply_text("Please wait a few seconds before creating another voice note.")
        return
    c.user_data["voice_last"]=time.monotonic()
    try:
        output=await asyncio.to_thread(synthesize_voice,value,language)
    except (VoiceError,VoiceBusy):
        await u.effective_message.reply_text("Voice generator is busy or unavailable. Try again shortly.")
        return
    c.user_data.pop("voice_until",None)
    c.user_data.pop("voice_lang",None)
    c.user_data.pop("font_until",None)
    voice=io.BytesIO(output)
    voice.name="voice.ogg"
    await u.effective_message.reply_voice(
        voice=voice,caption=f"🔊 {VOICE_LANGUAGES[language]} • Generated voice",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔊 Create another voice",callback_data="voice")]]))


async def voice_command(u,c):
    if u.effective_chat.type!="private":
        await u.effective_message.reply_text("Open the private bot and use /voice.")
        return
    if c.user_data.get("index_wizard"):
        await u.effective_message.reply_text("Finish the index request or use /indexcancel first.")
        return
    args=list(c.args or [])
    language=args.pop(0).lower() if args and args[0].lower() in VOICE_LANGUAGES else None
    value=" ".join(args).strip()
    if value:
        c.user_data.pop("font_until",None)
        c.user_data.pop("voice_until",None)
        c.user_data.pop("voice_lang",None)
        await voice_result(u,c,value,language or detect_language(value))
    elif language:
        await voice_choose(u,c,language)
    else:
        await voice_begin(u,c)


async def myid(u,c):
    await u.effective_message.reply_text(str(u.effective_user.id))

def index_credentials_ready():
    api_id=os.getenv("API_ID","").strip()
    return bool(api_id.isascii() and api_id.isdecimal() and int(api_id)>0 and os.getenv("API_HASH","").strip())


def preferred_index_transport():
    return "mtproto" if index_credentials_ready() else "botapi"


class IndexChannelError(ValueError):
    """Fixed, safe diagnostic text for a channel permission check."""


async def authorized_index_channel(c,reference):
    """Require the bot to be a channel admin; the configured operator need not be."""
    try:
        chat=await c.bot.get_chat(reference)
    except Exception:
        raise IndexChannelError("Channel unavailable. Add the bot as an administrator in the original channel and send its post link again.") from None
    if chat.type!="channel":
        raise IndexChannelError("Only channels can be indexed.")
    if getattr(chat,"has_protected_content",False):
        raise IndexChannelError("This channel restricts saving content and cannot be indexed.")
    try:
        member=await c.bot.get_chat_member(chat.id,c.bot.id)
    except Exception:
        raise IndexChannelError("Could not check the bot's channel membership. Verify the bot is an administrator in the original channel.") from None
    if member.status not in ("administrator","creator"):
        raise IndexChannelError("The bot is not a channel administrator. Add the bot as an administrator and try again.")
    return chat


def index_channel_error(exc):
    return str(exc) if isinstance(exc,IndexChannelError) else "Channel check failed. Verify the original channel and bot administrator access."


def index_wizard_state(c):
    return c.user_data.get("index_wizard")


def index_wizard_clear(c):
    c.user_data.pop("index_wizard",None)


async def index_confirm(m,c,chat,first,last):
    nonce=secrets.token_hex(6)
    transport=preferred_index_transport()
    c.user_data["index_wizard"]={"stage":"confirm","channel":str(chat.id),"title":chat.title or str(chat.id),
                                 "first":first,"last":last,"nonce":nonce,"at":time.time(),"transport":transport}
    old=index_sql("SELECT channel,next_id,last_id FROM index_checkpoint WHERE id=1 AND next_id<=last_id")
    warning="\nThis will replace the unfinished checkpoint, not any saved files." if old else ""
    mode="MTProto • fast scan (100 messages per batch)" if transport=="mtproto" else "Bot API • no API_ID/API_HASH required. Temporary silent forwards appear in your private admin chat and are deleted after reading. Slower than MTProto."
    await m.reply_text(
        f"Index this channel in {INDEX_BACKEND}?\n\nChannel: {chat.title or chat.id}\nLast message ID: {last}\n"
        f"Skip: {first-1}\nMessages to check: {last-first+1}{warning}\nMode: {mode}\n\nConfirm you have permission to distribute these files.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ YES",callback_data=f"ixconfirm:{nonce}")],
                                          [InlineKeyboardButton("❌ CLOSE",callback_data=f"ixclose:{nonce}")]]))


async def index_command(u,c):
    reset_support(c)
    m=u.effective_message
    if not is_admin(u.effective_user.id) or m.chat.type!="private":
        return
    if not INDEX_ENABLED:
        index_wizard_clear(c)
        await m.reply_text(NEON_INDEX_PAUSED)
        return
    if c.bot_data.get("index_running"):
        await m.reply_text("Wait until the current indexing process completes, or use /indexstop.")
        return
    index_wizard_clear(c)
    c.user_data.pop("font_until",None)
    c.user_data.pop("voice_until",None)
    c.user_data.pop("voice_lang",None)
    c.user_data.pop("ai_photo",None)
    if c.args:
        # Keep the old optional numeric syntax for the configured channel.
        try:
            if not INDEX_CHANNEL or len(c.args) not in (1,2):
                raise ValueError()
            first,last=(1,message_id(c.args[0])) if len(c.args)==1 else tuple(message_id(i) for i in c.args)
            if first>last:
                raise ValueError()
            channel=int(INDEX_CHANNEL)
        except (ValueError,TypeError):
            await m.reply_text(usage_examples.usage("index"))
            return
        try:
            chat=await authorized_index_channel(c,channel)
        except Exception as exc:
            await m.reply_text(index_channel_error(exc))
            return
        await index_confirm(m,c,chat,first,last)
        return
    reference_message=getattr(m,"reply_to_message",None)
    if reference_message:
        try:
            reference,last=parse_reference(reference_message)
        except ValueError:
            pass
        else:
            try:
                chat=await authorized_index_channel(c,reference)
            except Exception as exc:
                await m.reply_text(index_channel_error(exc))
                return
            c.user_data["index_wizard"]={"stage":"skip","channel":str(chat.id),"title":chat.title or str(chat.id),"last":last,"at":time.time()}
            await m.reply_text(f"Channel: {chat.title or chat.id}\nLast message ID: {last}\n\nSend skip message number.\nExample: 0 starts from the first message. To skip 100 messages, send 100 (if available).")
            return
    c.user_data["index_wizard"]={"stage":"reference","at":time.time()}
    await m.reply_text("Forward the last message of your authorized channel, or send its Telegram message link.\nExample format: https://t.me/c/1234567890/120 (replace with your own link).\n\nSend /indexcancel to close.")


async def index_wizard_input(u,c):
    """Intercept only the owner's active private index conversation."""
    if not u.effective_user or not is_admin(u.effective_user.id) or u.effective_chat.type!="private":
        return
    if (getattr(u.effective_message,"caption",None) or "").strip()=="/verifyvideo":
        return
    state=index_wizard_state(c)
    if not state:
        return
    m=u.effective_message
    if time.time()-state["at"]>WIZARD_TTL:
        index_wizard_clear(c)
        await m.reply_text("Index request expired. Start again with /index.")
        raise ApplicationHandlerStop
    if state["stage"] in ("dbadd","dbremove"):
        await database_input(u,c,state["stage"])
        raise ApplicationHandlerStop
    if c.bot_data.get("index_running"):
        index_wizard_clear(c)
        await m.reply_text("An index is already running. Wait or use /indexstop.")
        raise ApplicationHandlerStop
    if state["stage"]=="reference":
        try:
            reference,last=parse_reference(m)
        except ValueError:
            await m.reply_text("Invalid reference. Forward a channel post or send its /c/ or public message link.\nExample format: https://t.me/c/1234567890/120 (use your own link).")
            raise ApplicationHandlerStop
        try:
            chat=await authorized_index_channel(c,reference)
        except Exception as exc:
            await m.reply_text(index_channel_error(exc))
            raise ApplicationHandlerStop
        c.user_data["index_wizard"]={"stage":"skip","channel":str(chat.id),"title":chat.title or str(chat.id),"last":last,"at":time.time()}
        await m.reply_text(f"Channel: {chat.title or chat.id}\nLast message ID: {last}\n\nSend skip message number.\nExample: 0 starts from the first message. To skip 100 messages, send 100 (if available).")
    elif state["stage"]=="skip":
        try:
            first=first_after_skip(m.text or "",state["last"])
        except ValueError:
            await m.reply_text(f"Send a whole number from 0 to {state['last']-1}. Example: 0 (start from first message).")
            raise ApplicationHandlerStop
        try:
            chat=await authorized_index_channel(c,int(state["channel"]))
        except Exception as exc:
            index_wizard_clear(c)
            await m.reply_text(index_channel_error(exc)+" Start again with /index.")
            raise ApplicationHandlerStop
        await index_confirm(m,c,chat,first,state["last"])
    else:
        await m.reply_text("Tap YES or CLOSE on the confirmation, or use /indexcancel.")
    raise ApplicationHandlerStop


async def launch_index(c,channel,first,last,progress_message=None,register=False,title=None,transport=None):
    if not INDEX_ENABLED:
        if progress_message:
            await progress_message.reply_text(NEON_INDEX_PAUSED)
        return False
    if c.bot_data.get("index_running"):
        return False
    transport=transport or preferred_index_transport()
    job=secrets.token_hex(8)
    # Save the checkpoint before scheduling the background job.
    if register:
        sql(database_channels.REGISTER_SQL,(int(channel),title or channel))
    index_sql("INSERT INTO index_checkpoint(id,channel,next_id,last_id,resume_enabled,paused,job_key,transport) "
        "VALUES (1,%s,%s,%s,TRUE,FALSE,%s,%s) ON CONFLICT(id) DO UPDATE SET channel=EXCLUDED.channel,"
        "next_id=EXCLUDED.next_id,last_id=EXCLUDED.last_id,resume_enabled=TRUE,paused=FALSE,job_key=EXCLUDED.job_key,transport=EXCLUDED.transport",
        (str(channel),first,last,job,transport))
    c.bot_data.update(index_running=True,index_stop=False,index_job=job)
    c.bot_data["resume_task"]=asyncio.create_task(range_worker(c,first,last,str(channel),job,progress_message,transport))
    return True


async def index_confirmation(u,c,d):
    q=u.callback_query
    if not is_admin(u.effective_user.id) or q.message.chat.type!="private":
        return
    action,nonce=d.split(":",1)
    state=index_wizard_state(c)
    if not state or state["stage"]!="confirm" or state["nonce"]!=nonce or time.time()-state["at"]>WIZARD_TTL:
        await q.message.reply_text("This index request has expired. Use /index again.")
        return
    if action=="ixclose":
        index_wizard_clear(c)
        await q.edit_message_text("Index request closed.")
        return
    if c.bot_data.get("index_running"):
        await q.message.reply_text("Index already running.")
        return
    try:
        chat=await authorized_index_channel(c,int(state["channel"]))
    except Exception as exc:
        index_wizard_clear(c)
        await q.edit_message_text(index_channel_error(exc))
        return
    index_wizard_clear(c)
    started=await launch_index(c,str(chat.id),state["first"],state["last"],q.message,register=True,title=chat.title,transport=state["transport"])
    if not started:
        await q.message.reply_text("Index already running.")


async def resume_index(c,m,job=None):
    if not INDEX_ENABLED:
        await m.reply_text(NEON_INDEX_PAUSED)
        return
    if c.bot_data.get("index_running"):
        await m.reply_text("Index already running.")
        return
    rows=index_sql("SELECT channel,next_id,last_id,job_key,paused,transport FROM index_checkpoint WHERE id=1 AND next_id<=last_id")
    if not rows:
        await m.reply_text("No unfinished index.")
        return
    channel,first,last,old_job,paused,transport=rows[0]
    if job is not None and (job!=old_job or not paused):
        await m.reply_text("That index control is no longer active.")
        return
    try:
        chat=await authorized_index_channel(c,int(channel))
    except Exception as exc:
        await m.reply_text(index_channel_error(exc))
        return
    if transport=="mtproto" and not index_credentials_ready():
        if m.chat.type!="private":
            await m.reply_text("Use /indexresume in private chat to confirm the Bot API fallback.")
            return
        # Explicit YES for changed transport; saved rows stay in place.
        await index_confirm(m,c,chat,first,last)
        return
    if transport=="botapi" and index_credentials_ready():
        transport="mtproto"
        await m.reply_text("⚡ API_ID and API_HASH detected. Resuming in fast MTProto mode from the saved checkpoint.")
    await launch_index(c,channel,first,last,transport=transport)


async def index_control(u,c,d):
    q=u.callback_query
    if not is_admin(u.effective_user.id) or (q.message.chat.type!="private" and str(q.message.chat_id)!=LOG_CHANNEL):
        return
    _,action,job=d.split(":",2)
    if action=="resume":
        await resume_index(c,q.message,job)
        return
    if action not in ("pause","cancel"):
        return
    if c.bot_data.get("index_running") and c.bot_data.get("index_job")==job:
        c.bot_data["index_stop"]=True
        index_sql("UPDATE index_checkpoint SET resume_enabled=FALSE,paused=%s WHERE id=1 AND job_key=%s",(action=="pause",job))
        await q.message.reply_text(("Pausing" if action=="pause" else "Cancelling")+" indexing after the current batch.")
    elif action=="cancel":
        rows=index_sql("UPDATE index_checkpoint SET resume_enabled=FALSE,paused=FALSE WHERE id=1 AND job_key=%s AND paused RETURNING id",(job,))
        if rows:
            await q.edit_message_reply_markup(reply_markup=None)
            await q.message.reply_text("Index cancelled. Already saved files were kept.")


async def range_worker(c,first,last,channel,job,progress_message=None,transport=None):
    if not INDEX_ENABLED:
        c.bot_data["index_running"]=False
        return
    from history_index import history_worker
    recipient=getattr(progress_message,"chat_id",None)
    await history_worker(c,first,last,index_sql,channel,LOG_CHANNEL,INDEX_ACCESS,recipient if is_admin(recipient) else ADMIN,send_log,job,progress_message,transport,
                         save_catalogue=mongo_save if MONGO_INDEX_ENABLED else None)


async def database_page(m,c,page=0):
    rows,total,auto,files,page,pages=await database_channels.page(db_query,page)
    auto=bool(auto and INDEX_ENABLED)
    mongo_count=await asyncio.to_thread(mongo_catalog.count) if MONGO_INDEX_ENABLED else 0
    lines=["🗄️ DATABASE MANAGEMENT",f"Active channels: {total} | Catalogue files: {files+mongo_count}",
           f"Neon files: {files} | MongoDB files: {mongo_count}",
           "Auto Index: "+("ON" if auto else "OFF"),"",
           "Per-channel counts below are from the old Neon catalogue.",
           "Index backend: "+INDEX_BACKEND,
           "Neon indexing: "+("ENABLED" if NEON_INDEX_ENABLED else "PAUSED • existing files preserved")]
    for channel,title,count in rows:
        lines.append(f"{str(title)[:60]} | {channel} | {count} files")
    keys=[[InlineKeyboardButton("➕ Add Channel",callback_data="adm:db_add"),InlineKeyboardButton("➖ Remove Channel",callback_data="adm:db_remove")],
          [InlineKeyboardButton("🔄 Auto Index: "+("ON" if auto else "OFF"),callback_data="adm:db_toggle")]]
    nav=[]
    if page>0: nav.append(InlineKeyboardButton("◀️",callback_data=f"adm:db_page:{page-1}"))
    if page+1<pages: nav.append(InlineKeyboardButton("▶️",callback_data=f"adm:db_page:{page+1}"))
    if nav: keys.append(nav)
    keys.append([InlineKeyboardButton("🔄 Refresh",callback_data=f"adm:db_page:{page}"),InlineKeyboardButton("Back",callback_data="adm:refresh")])
    await m.reply_text("\n".join(lines),reply_markup=InlineKeyboardMarkup(keys))


async def database_action(u,c,action):
    m=u.effective_message if getattr(u,"effective_message",None) else u.callback_query.message
    if not is_admin(u.effective_user.id) or m.chat.type!="private":
        return
    if action in ("add","remove"):
        if action=="remove" and c.bot_data.get("index_running"):
            await m.reply_text("Stop or finish the current history index before removing a channel.")
            return
        reset_support(c)
        vip_features.clear_state(c)
        c.user_data["index_wizard"]={"stage":"db"+action,"at":time.time()}
        await m.reply_text(
            "Send a channel ID (-100...) or forward a post from a channel you have permission to distribute. Add the bot as admin first."
            if action=="add" else "Send the channel ID to remove. Existing catalogue files will be kept.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Cancel",callback_data="adm:db_page:0")]]))
        return
    index_wizard_clear(c)
    if action=="toggle":
        if not INDEX_ENABLED:
            await m.reply_text(NEON_INDEX_PAUSED)
            return
        await db_query("UPDATE database_channel_settings SET auto_index=NOT auto_index WHERE id=1")
        await database_page(m,c)
    elif action.startswith("page:") and action[5:].isascii() and action[5:].isdigit() and len(action[5:])<=8:
        await database_page(m,c,int(action[5:]))


async def database_input(u,c,stage):
    m=u.effective_message
    if not is_admin(u.effective_user.id) or m.chat.type!="private":
        return
    try:
        if stage=="dbadd":
            chat=await authorized_index_channel(c,database_channels.reference(m))
            await database_channels.register(db_query,chat)
            message=f"✅ Channel added: {chat.title or chat.id}. New files are indexed when Auto Index is ON. Use /index for older files."
        else:
            if c.bot_data.get("index_running"):
                await m.reply_text("Stop or finish the current history index first.")
                return
            cid=database_channels.numeric_id(m.text or "")
            rows=await database_channels.remove(index_db_query,cid)
            message="✅ Channel removed. Saved files kept." if rows else "Channel is not active."
    except (ValueError,IndexChannelError) as exc:
        await m.reply_text(str(exc) or "Invalid channel. Send its ID or forward its post.")
        return
    index_wizard_clear(c)
    await m.reply_text(message,reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🗄️ Database Management",callback_data="adm:db_page:0")]]))


async def indexed_channels(u,c):
    m=u.effective_message
    if is_admin(u.effective_user.id) and m.chat.type=="private":
        await database_page(m,c)


async def admin_panel(m,edit=False):
    now=int(time.time())
    stats=(await db_query(
        "SELECT COUNT(*),COUNT(*) FILTER (WHERE joined_at>%s),"
        "(SELECT COUNT(*) FROM members WHERE expiry>%s),(SELECT COUNT(*) FROM catalogue),"
        "(SELECT enabled FROM fsub_settings WHERE id=1),(SELECT enabled FROM verification_settings WHERE id=1),"
        "(SELECT enabled FROM delete_settings WHERE id=1),"
        "(SELECT group_search_enabled FROM delete_settings WHERE id=1),"
        "(SELECT private_enabled FROM search_preferences WHERE id=1),"
        "(SELECT protect FROM search_preferences WHERE id=1),"
        "(SELECT result_links FROM search_preferences WHERE id=1),"
        "(SELECT enabled FROM stream_settings WHERE id=1),(SELECT share_links FROM stream_settings WHERE id=1) FROM users",
        (now-86400,now)))[0]
    users=stats[:2]
    members,files,fsub,verify,delete,group_delete,private_enabled,protect,result_links,stream_enabled,share_links=stats[2:]
    keys=[]
    for label,action,enabled in (("Force Subscribe","fsub",fsub),("Verification","verify",verify)):
        keys.append([InlineKeyboardButton(label+": "+("ON" if enabled else "OFF"),callback_data="adm:"+action)])
    keys.append([InlineKeyboardButton("Auto Delete: "+("ON" if delete else "OFF")+" | Group Search: "+"Instant / 10m",callback_data="adm:delete")])
    keys.append([InlineKeyboardButton("Private search: "+("ON" if private_enabled else "OFF"),callback_data="adm:pm"),InlineKeyboardButton("Protect files: "+("ON" if protect else "OFF"),callback_data="adm:protect")])
    keys.append([InlineKeyboardButton("Result mode: "+("LINKS" if result_links else "BUTTONS"),callback_data="adm:resultmode")])
    keys.append([InlineKeyboardButton("Verification details",callback_data="adm:verifystatus"),InlineKeyboardButton("Refresh Stats",callback_data="adm:refresh")])
    keys.append([InlineKeyboardButton("Streaming: "+("ON" if stream_enabled else "OFF"),callback_data="adm:stream"),
                 InlineKeyboardButton("🎬 Media Status",callback_data="adm:mediastatus")])
    keys.append([InlineKeyboardButton("📊 VIP Dashboard",callback_data="adm:dashboard")])
    keys.append([InlineKeyboardButton("🔗 Permanent Sharing: "+("ON" if share_links else "OFF"),callback_data="adm:sharelinks",style="success" if share_links else "primary")])
    keys.append([InlineKeyboardButton("🧾 Legacy QR Check",callback_data="adm:paymentqr")])
    keys.append([InlineKeyboardButton("🛡 Extra Features",callback_data="adm:extras"),InlineKeyboardButton("📋 All Commands",callback_data="commands")])
    keys.append([InlineKeyboardButton("🛠 Bot Management",callback_data="adm:ops_menu"),InlineKeyboardButton("📅 Coming Soon",callback_data="adm:comingmanage")])
    keys.append([InlineKeyboardButton("🚩 File Reports",callback_data="mp:adminreports"),InlineKeyboardButton("🗄️ Database",callback_data="adm:db_page:0")])
    await m.reply_text(f"⚙️ ADMIN CONTROL PANEL\nUsers: {users[0]}\nNew users (24h): {users[1]}\nActive VIP: {members}\nCatalogue: {files}\nUse /commands for advanced controls. /logs for errors. /speed for response checks. /load for CPU and RAM.",reply_markup=InlineKeyboardMarkup(keys))

async def access_guard(u,c):
    if not u.effective_user or is_admin(u.effective_user.id) or not u.effective_chat:
        return
    if not (u.message or u.callback_query):
        return
    if u.effective_chat.type!="private":
        if u.message and not u.callback_query and not (getattr(u.message,"text","") or "").startswith("/"):
            return
        if not await asyncio.to_thread(group_filter_enabled,u.effective_chat.id):
            return
    allowed,warn=extras.spam_check(c,u.effective_user.id)
    if not allowed:
        if u.callback_query:
            await u.callback_query.answer("Too many requests. Please wait a few seconds." if warn else None)
        elif warn:
            await u.effective_message.reply_text("🛡 Too many requests. Please wait a few seconds.")
        raise ApplicationHandlerStop
    banned,maintenance=(await db_query("SELECT EXISTS(SELECT 1 FROM banned_users WHERE uid=%s),maintenance FROM bot_preferences WHERE id=1",(u.effective_user.id,)))[0]
    if banned or maintenance:
        msg="Access restricted. Contact admin." if banned else "Bot is under maintenance. Please try later."
        if u.callback_query:
            await u.callback_query.answer(msg,show_alert=True)
        else:
            await u.effective_message.reply_text(msg)
        raise ApplicationHandlerStop

async def request_movie(u,c):
    if u.effective_chat.type!="private":
        return
    title=" ".join(c.args).strip()
    if not title:
        await member_plus.route(u,c,db_query,admin_ids(),"mp:requestnew")
        return
    await request_submit(u,c,title)


async def request_submit(u,c,title):
    if u.effective_chat.type!="private":
        return
    title=" ".join(title.split())
    if not title or len(title)>200 or not member_plus.normalize(title):
        vip_reactions.for_update(u,c,"invalid",db_query)
        await u.effective_message.reply_text(usage_examples.usage("request")+"\nMaximum 200 characters.")
        return
    uid=u.effective_user.id
    now=int(time.time())
    rows=await db_query("INSERT INTO movie_requests(uid,title,created) SELECT %s,%s,%s WHERE NOT EXISTS(SELECT 1 FROM movie_requests WHERE uid=%s AND created>%s) AND (SELECT count(*) FROM movie_requests r WHERE r.uid=%s AND r.created>%s AND NOT EXISTS(SELECT 1 FROM member_request_status s WHERE s.request_id=r.id))<20 RETURNING id",(uid,title,now,uid,now-300,uid,now-90*86400))
    if not rows:
        await u.effective_message.reply_text("Please wait 5 minutes before another request, or cancel an old request (20 pending requests maximum).",reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("My Requests",callback_data="mp:requests")]]))
        return
    rid=rows[0][0]
    await send_log(c,f"#MovieRequest {rid}\nTitle: {title}")
    vip_reactions.for_update(u,c,"request",db_query)
    await u.effective_message.reply_text(f"✅ Request #{rid} saved. We will notify you privately if a matching catalogue file becomes available. Only owned or licensed content may be added.",reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("📮 My Requests",callback_data="mp:requests")]]))


async def member_plus_command(u,c):
    if not vip_features.private(u): return
    cmd=u.effective_message.text.split()[0].split("@")[0].lower().lstrip("/")
    if cmd in ("filereports","requestdone","setcast"):
        await member_plus.owner_command(u,c,db_query,admin_ids(),cmd)
        return
    action={"myrequests":"requests","episodes":"episodes","favourite":"actors","myreports":"reports"}.get(cmd)
    if action:
        await member_plus.route(u,c,db_query,admin_ids(),"mp:"+action)


async def makecode_command(u,c):
    """Owner-only code creation with explicit feedback instead of silent denial."""
    if not u.effective_user or not u.effective_chat:
        return
    m=u.effective_message
    uid=u.effective_user.id
    if u.effective_chat.type!="private":
        if is_admin(uid):
            await m.reply_text("Open the private bot chat to generate a redeem code.")
        return
    if not is_admin(uid):
        await m.reply_text(
            "🔒 Redeem code generation is admin-only.\n"
            f"Your Telegram user ID: {uid}\n\n"
            "If this is your own bot, compare /myid with ADMIN_ID in your Koyeb service settings. "
            "Use the configured admin account. Access has not been granted.")
        return
    args=list(c.args or [])
    if not 1<=len(args)<=3 or not all(x.isascii() and x.isdecimal() and len(x)<=4 for x in args):
        await m.reply_text(usage_examples.MAKECODE_HELP)
        return
    days=int(args[0])
    uses=int(args[1]) if len(args)>1 else 1
    hours=int(args[2]) if len(args)>2 else 24
    try:
        await vip_features.make_code(m,db_query,days,uses,hours)
    except Exception as exc:
        logging.warning("Redeem code generation failed: %s",type(exc).__name__)
        await m.reply_text("Could not confirm redeem code generation. Check /logs or the deployment runtime logs, then try again.")


async def post_draft_access(u):
    if not u.effective_user or not u.effective_chat or u.effective_chat.type!="private" or u.effective_chat.id!=u.effective_user.id:
        return False
    if not is_admin(u.effective_user.id) and not (await db_query("SELECT private_enabled FROM search_preferences WHERE id=1"))[0][0]:
        await u.effective_message.reply_text("Private catalogue searching is disabled.")
        return False
    return True


async def post_command(u,c,args=None):
    if not await post_draft_access(u):return
    if index_wizard_state(c):
        await u.effective_message.reply_text("Finish the index request or use /indexcancel first.")
        return
    reset_support(c)
    vip_features.clear_state(c)
    args=c.args if args is None else args
    if args:await movie_posts.create_post(u.effective_message,c,db_query," ".join(args))
    else:
        vip_features.set_state(c,"post")
        await u.effective_message.reply_text("🎬 Send the movie or series title (optionally year). Example: Example Film (2026). Use /start to cancel.")


async def admin(u,c):
    if not u.effective_user or not is_admin(u.effective_user.id):
        return
    m=u.effective_message
    cmd=m.text.split()[0].split("@")[0].lower()
    a=c.args
    try:
        if cmd in ("/setprice","/setplans","/setstars"):
            if m.chat.type!="private":
                await m.reply_text("Open the private bot chat to manage plan prices.")
                return
            await price_settings.admin_prices(m,db_query,a or [],stars=cmd=="/setstars")
            return
        if cmd in ("/ban","/unban","/maintenanceon","/maintenanceoff","/setwelcome","/requests"):
            if m.chat.type!="private":
                return
            if cmd in ("/ban","/unban"):
                target=int(a[0])
                if is_admin(target):
                    raise ValueError()
                if cmd=="/ban":
                    sql("INSERT INTO banned_users VALUES (%s) ON CONFLICT DO NOTHING",(target,))
                else:
                    sql("DELETE FROM banned_users WHERE uid=%s",(target,))
            elif cmd in ("/maintenanceon","/maintenanceoff"):
                sql("UPDATE bot_preferences SET maintenance=%s WHERE id=1",(cmd=="/maintenanceon",))
            elif cmd=="/setwelcome":
                welcome=" ".join(a).strip()
                if not welcome or len(welcome)>2000:
                    raise ValueError()
                sql("UPDATE bot_preferences SET welcome=%s WHERE id=1",(welcome,))
            else:
                rows=sql("SELECT r.id,r.title FROM movie_requests r WHERE NOT EXISTS (SELECT 1 FROM member_request_status s WHERE s.request_id=r.id) ORDER BY r.id DESC LIMIT 15")
                await m.reply_text(("\n".join(f"#{i}: {title}" for i,title in rows) or "No pending requests.")+"\n\nManual match: /requestdone REQUEST_ID FILE_ID\nExample: /requestdone 12 42 (replace both IDs).")
                return
            await m.reply_text("Updated.")
            return
        if cmd in ("/streamon","/streamoff","/streamstatus"):
            if m.chat.type!="private":
                return
            if cmd!="/streamstatus":
                await db_query("UPDATE stream_settings SET share_epoch=share_epoch+CASE WHEN enabled AND NOT %s THEN 1 ELSE 0 END,enabled=%s WHERE id=1",(cmd=="/streamon",cmd=="/streamon"))
                if cmd=="/streamoff":
                    await db_query("DELETE FROM stream_grants")
            enabled,protected=(await db_query("SELECT ss.enabled,sp.protect FROM stream_settings ss JOIN search_preferences sp ON sp.id=1 WHERE ss.id=1"))[0]
            server=bool(c.bot_data.get("stream_server")) and media_stream.configured()
            missing=media_stream.configuration_issue()
            detail="YES" if server else ("NO — check "+missing if missing else "NO — check deployment logs")
            await m.reply_text(f"Browser streaming: {'ON' if enabled else 'OFF'}\nServer configured: {detail}\nFile protection: {'ON (browser links blocked)' if protected else 'OFF'}\nConcurrent transfers: {media_stream.MAX_STREAMS}\nVideo actions appear automatically on newly delivered videos. Streaming is ON by default; admin settings persist across deployments.")
            return
        if cmd in ("/pmsearchon","/pmsearchoff","/protecton","/protectoff"):
            if m.chat.type!="private":
                return
            column="private_enabled" if cmd.startswith("/pmsearch") else "protect"
            sql("UPDATE search_preferences SET "+column+"=%s WHERE id=1",(cmd.endswith("on"),))
            if cmd=="/protecton":
                await db_query("DELETE FROM stream_grants")
            await m.reply_text("Setting updated.")
            return
        if cmd in ("/verifystages","/verifystatus","/verifyresetme"):
            if m.chat.type!="private":
                return
            if cmd=="/verifystages":
                if a and a[0]!="1":
                    await m.reply_text("Verification is fixed to one step.\n"+usage_examples.example_line("verifystages"))
                    return
                sql("UPDATE verification_settings SET stages=1 WHERE id=1")
            elif cmd=="/verifyresetme":
                sql("DELETE FROM verified_users WHERE uid=%s",(u.effective_user.id,))
                sql("DELETE FROM verification_tokens WHERE uid=%s",(u.effective_user.id,))
                await m.reply_text("Only your verification was reset. Premium membership is unchanged.")
            await show_verification_status(u,c)
            return
        if cmd in ("/deleteon","/deleteoff","/setdelete"):
            if cmd=="/setdelete":
                minutes=int(a[0])
                if not 1<=minutes<=1440:
                    raise ValueError()
                sql("UPDATE delete_settings SET minutes=%s WHERE id=1",(minutes,))
                await m.reply_text(f"New private chat messages and other scheduled replies expire after {minutes} minutes when Auto Delete is ON. Group search requests delete immediately; results expire after 10 minutes.")
            else:
                sql("WITH switched AS (UPDATE delete_settings SET enabled=%s,group_search_enabled=TRUE WHERE id=1 RETURNING enabled) DELETE FROM pending_deletes WHERE NOT welcome AND NOT group_search AND EXISTS (SELECT 1 FROM switched WHERE NOT enabled)",(cmd=="/deleteon",))
                await m.reply_text("Auto-delete ON. Group search requests delete immediately; results expire after 10 minutes." if cmd=="/deleteon" else "General auto-delete OFF. Group search cleanup stays active.")
            return
        if cmd=="/fsubadd":
            if m.chat.type!="private":
                return
            if not a or len(a)>2:
                await m.reply_text(usage_examples.usage("fsubadd")+"\nOr set AUTH_CHANNEL in deployment variables.")
                return
            try:
                channel=force_subscribe.channel_id(a[0])
                link=force_subscribe.join_link(a[1]) if len(a)==2 else None
                existing=await db_query("SELECT link,env_managed FROM fsub_channels WHERE id=%s",(channel,))
                if existing and existing[0][1]:
                    await m.reply_text("This channel uses AUTH_CHANNEL variables. Edit those variables and redeploy.")
                    return
                link=await force_subscribe.resolve(c.bot,channel,link,existing[0][0] if existing and not link else None)
            except force_subscribe.FsubConfigError as exc:
                await m.reply_text(str(exc)+"\n"+usage_examples.example_line("fsubadd"))
                return
            await db_query("INSERT INTO fsub_channels(id,link,env_managed) VALUES (%s,%s,FALSE) ON CONFLICT(id) DO UPDATE SET link=EXCLUDED.link",(channel,link))
            await m.reply_text("Force Subscribe chat saved. Use /fsubon to enable it. Ensure any supplied private link matches the chat ID.")
            return
        if cmd=="/fsubremove":
            if m.chat.type!="private":
                return
            channel=force_subscribe.channel_id(a[0])
            rows=await db_query("SELECT env_managed FROM fsub_channels WHERE id=%s",(channel,))
            if rows and rows[0][0]:
                await m.reply_text("Remove or change AUTH_CHANNEL and AUTH_CHANNEL_LINK in variables, then redeploy.")
                return
            await db_query("DELETE FROM fsub_requests WHERE channel=%s",(channel,))
            await db_query("DELETE FROM fsub_channels WHERE id=%s",(channel,))
            await db_query("UPDATE fsub_settings SET enabled=FALSE WHERE id=1 AND NOT EXISTS(SELECT 1 FROM fsub_channels)")
            await m.reply_text("Channel removed.")
            return
        if cmd in ("/fsubon","/fsuboff"):
            if m.chat.type!="private":
                return
            if cmd=="/fsubon" and not (await db_query("SELECT id FROM fsub_channels LIMIT 1")):
                await m.reply_text("Set AUTH_CHANNEL and optional AUTH_CHANNEL_LINK in deployment variables, or use /fsubadd CHANNEL_ID. Check /fsublist for setup status.")
                return
            await db_query("UPDATE fsub_settings SET enabled=%s WHERE id=1",(cmd=="/fsubon",))
            await m.reply_text("Force subscribe enabled." if cmd=="/fsubon" else "Force subscribe disabled.")
            return
        if cmd=="/fsublist":
            if m.chat.type!="private":
                return
            enabled=(await db_query("SELECT enabled FROM fsub_settings WHERE id=1"))[0][0]
            chats=await db_query("SELECT id,env_managed FROM fsub_channels ORDER BY id")
            setup_status=c.bot_data.get("fsub_env_status","Environment setup status unavailable.")
            details="\n".join(f"{cid} • {'Variables' if managed else 'Manual'}" for cid,managed in chats) or "No configured chats."
            await m.reply_text(f"Force Subscribe: {'ON' if enabled else 'OFF'}\n{details}\n\n{setup_status}\nUse /fsubon or /fsuboff to change the gate.")
            return
        if cmd=="/setskip":
            await m.reply_text("Use /index. It will ask how many messages to skip before confirmation.")
            return
        if cmd in ("/indexpause","/indexresume","/index","/indexstop","/indexcancel","/channel"):
            if m.chat.type!="private":
                return
            if cmd=="/index":
                await index_command(u,c)
            elif cmd=="/channel":
                await indexed_channels(u,c)
            elif cmd=="/indexresume":
                await resume_index(c,m)
            elif cmd in ("/indexstop","/indexcancel"):
                if index_wizard_state(c):
                    was_database=index_wizard_state(c)["stage"] in ("dbadd","dbremove")
                    index_wizard_clear(c)
                    await m.reply_text("Index request closed.")
                    if cmd=="/indexcancel" or was_database:
                        return
                if c.bot_data.get("index_running"):
                    c.bot_data["index_stop"]=True
                index_sql("UPDATE index_checkpoint SET resume_enabled=FALSE,paused=FALSE WHERE id=1")
                await m.reply_text("Index cancellation requested. Already saved files are kept.")
            elif cmd=="/indexpause":
                if not c.bot_data.get("index_running"):
                    await m.reply_text("No active index.")
                    return
                c.bot_data["index_stop"]=True
                index_sql("UPDATE index_checkpoint SET resume_enabled=FALSE,paused=TRUE WHERE id=1")
                await m.reply_text("Index will pause after the current batch.")
            return
        if cmd=="/logtest":
            result=await send_log(c,"Log channel test")
            if result=="OK":
                await m.reply_text("✅ Log channel test delivered.")
            elif result=="NotConfigured":
                await m.reply_text("⚠️ LOG_CHANNEL_ID is not configured.")
            else:
                await m.reply_text(f"❌ Log channel test failed: {result}. Check LOG_CHANNEL_ID and the bot's channel posting permission.")
            return
        if cmd=="/indexstatus":
            count=sql("SELECT COUNT(*) FROM catalogue WHERE unique_file_id IS NOT NULL")[0][0]
            checkpoint=index_sql("SELECT channel,next_id,last_id,paused,resume_enabled,transport FROM index_checkpoint WHERE id=1")
            state=("none" if not checkpoint else f"Channel {checkpoint[0][0]}: {checkpoint[0][1]} / {checkpoint[0][2]} (paused={checkpoint[0][3]}, auto_resume={checkpoint[0][4]}, mode={checkpoint[0][5]})")
            configured=index_credentials_ready()
            mongo_count=await asyncio.to_thread(mongo_catalog.count) if MONGO_INDEX_ENABLED else 0
            await m.reply_text(f"Backend: {INDEX_BACKEND}\nMongoDB files: {mongo_count}\nIndex channel configured: {bool(INDEX_CHANNEL)}\nMTProto credentials configured: {configured}\nNew index mode: {preferred_index_transport()}\nIndexed files: {count}\nCheckpoint: {state}\nRunning: {bool(c.bot_data.get('index_running'))}\nDefault access: {INDEX_ACCESS}")
            return
        if cmd=="/verifyon":
            if not os.getenv("SOFTURL_API","").strip():
                await m.reply_text("Set SOFTURL_API first.")
                return
            sql("UPDATE verification_settings SET enabled=TRUE WHERE id=1")
            await m.reply_text("Verification enabled • one step. Non-premium users must verify.")
            return
        if cmd=="/verifyoff":
            sql("UPDATE verification_settings SET enabled=FALSE WHERE id=1")
            await m.reply_text("Verification disabled.")
            return
        if cmd=="/setverify":
            hours=int(a[0])
            if not 1<=hours<=168:
                raise ValueError()
            sql("UPDATE verification_settings SET hours=%s WHERE id=1",(hours,))
            await m.reply_text(f"New verifications last {hours} hours.")
            return
        if cmd=="/dashboard":
            if m.chat.type=="private": await vip_features.admin_dashboard(m,db_query)
            return
        if cmd in ("/clone","/giveclone"):
            if m.chat.type=="private" and u.effective_user.id==ADMIN:
                await m.reply_text("Clone Bot is no longer available. Open /admin for current controls.")
            return
        if cmd=="/admin":
            if m.chat.type=="private":
                index_wizard_clear(c)
                await admin_panel(m)
            return
        if cmd=="/addmovie":
            if MONGO_INDEX_ENABLED:
                await m.reply_text("New catalogue uses MongoDB. Send an authorized media file to index it; text-only catalogue entries are not supported yet.")
                return
            if not INDEX_ENABLED:
                await m.reply_text(NEON_INDEX_PAUSED)
                return
            n,d,v=map(str.strip," ".join(a).split("|",2))
            if not n or v not in ("free","vip"):
                raise ValueError()
            i=sql("INSERT INTO catalogue(name,description,file_id,kind,access) VALUES (%s,%s,'','text',%s) RETURNING id",(n,d,v))[0][0]
            await m.reply_text(f"Movie added: {i}")
        elif cmd=="/deletemovie":
            movie_id=int(a[0])
            if mongo_catalog.is_mongo_id(movie_id):
                if MONGO_INDEX_ENABLED and await asyncio.to_thread(mongo_catalog.remove,movie_id):
                    SEARCH_CACHE.invalidate()
                    await m.reply_text("Deleted MongoDB catalogue record.")
                else:
                    await m.reply_text("MongoDB record unavailable.")
                return
            sql("DELETE FROM catalogue WHERE id=%s",(movie_id,))
            await m.reply_text("Deleted")
        elif cmd=="/addvip":
            uid=int(a[0])
            days=sql("SELECT days FROM plans WHERE name=%s",(price_settings.normalize(a[1]),))[0][0]
            now=int(time.time())
            rows=sql("INSERT INTO members VALUES (%s,%s) ON CONFLICT(id) DO UPDATE SET expiry=GREATEST(members.expiry,%s)+%s RETURNING expiry",(uid,now+days*86400,now,days*86400))
            await m.reply_text("VIP activated")
            if rows:
                await log_premium_event(c,uid,now,rows[0][0],"Admin grant",days=days)
                await vip_welcome.notify(c.bot,uid,rows[0][0],"admin")
        elif cmd=="/removevip":
            sql("DELETE FROM members WHERE id=%s",(int(a[0]),))
            await m.reply_text("VIP removed")
        elif cmd=="/members":
            rows=sql("SELECT id,expiry FROM members WHERE expiry>%s",(int(time.time()),))
            await m.reply_text("Active members: "+str(len(rows))+"\n"+"\n".join(str(i) for i,e in rows[:100]))
        elif cmd=="/users":
            await m.reply_text("Users: "+str(sql("SELECT COUNT(*) FROM users")[0][0]))
        elif cmd=="/broadcast":
            if not a:
                raise ValueError()
            sent=0
            for (uid,) in sql("SELECT id FROM users"):
                try:
                    await c.bot.send_message(uid," ".join(a))
                    sent+=1
                except Exception:
                    pass
                import asyncio
                await asyncio.sleep(0.08)
            await m.reply_text(f"Sent: {sent}")
    except (ValueError,IndexError):
        await m.reply_text(usage_examples.usage(cmd))

def index_media(m):
    if not INDEX_ENABLED:
        return []
    from history_index import thumbnail_file_id
    status,media,kind=classify_message(m)
    if status!="supported":
        return []
    filename=media.file_name or ""
    caption=(m.caption or "").strip()
    name=filename or (caption.splitlines()[0] if caption else "")
    if not name or not media.file_unique_id or not media.file_id:
        return []
    thumb=thumbnail_file_id(media)
    if MONGO_INDEX_ENABLED:
        if not sql(database_channels.ACTIVE_SQL,(m.chat_id,)):
            return []
        return mongo_save([(name,caption,media.file_id,kind,INDEX_ACCESS,media.file_unique_id,media.file_size,thumb)],m.chat_id)
    return sql(
        "WITH allowed AS ("+database_channels.ACTIVE_SQL+"), "
        "inserted AS (INSERT INTO catalogue(name,description,file_id,kind,access,unique_file_id,file_size,thumbnail_file_id) "
        "SELECT %s,%s,%s,%s,%s,%s,%s,%s FROM allowed ON CONFLICT(unique_file_id) DO NOTHING RETURNING id), "
        "tracked AS (INSERT INTO catalogue_channel_files(channel_id,unique_file_id) SELECT %s,%s FROM allowed "
        "ON CONFLICT DO NOTHING), repaired AS (UPDATE catalogue SET file_size=COALESCE(file_size,%s), "
        "thumbnail_file_id=COALESCE(thumbnail_file_id,%s) WHERE unique_file_id=%s "
        "AND (file_size IS NULL OR (thumbnail_file_id IS NULL AND %s::text IS NOT NULL)) AND EXISTS(SELECT 1 FROM allowed)) SELECT id FROM inserted",
        (m.chat_id,name,caption,media.file_id,kind,INDEX_ACCESS,media.file_unique_id,media.file_size,thumb,
         m.chat_id,media.file_unique_id,media.file_size,thumb,media.file_unique_id,thumb))


async def channel_index(u,c):
    if not INDEX_ENABLED:
        return
    m=u.channel_post
    if not m or classify_message(m)[0]!="supported":
        return
    if not await db_query(database_channels.ACTIVE_SQL,(m.chat_id,)):
        return
    try:
        await authorized_index_channel(c,m.chat_id)
    except IndexChannelError:
        return
    try:
        rows=await asyncio.to_thread(index_media,m)
        if rows and not MONGO_INDEX_ENABLED:
            try: await vip_features.record_release(db_query,rows[0][0])
            except Exception: logging.warning("Release alert event unavailable")
        await send_log(c, f"Indexed file ID: {rows[0][0]}" if rows else "Duplicate or unnamed file skipped",routine=True)
    except Exception:
        await send_log(c,"Channel indexing error")
        raise

async def upload(u,c):
    m=u.effective_message
    caption=(getattr(m,"caption",None) or "").strip()
    if caption=="/verifyvideo":
        if is_admin(u.effective_user.id) and m.chat.type=="private":
            if getattr(m,"video",None):
                await db_query("INSERT INTO verification_tutorial(id,file_id) VALUES (2,%s) ON CONFLICT(id) DO UPDATE SET file_id=EXCLUDED.file_id",(m.video.file_id,))
                await m.reply_text("✅ Verification tutorial saved. How to Verify now sends this video.")
            else:
                await m.reply_text("Send the tutorial as a Telegram video (not as a document) with caption /verifyvideo.")
        return
    if not is_admin(u.effective_user.id):
        return
    if m.photo and (m.caption or "").strip()=="/welcomephoto":
        await m.reply_text("Set WELCOME_PHOTO_ID in Koyeb to:\n"+m.photo[-1].file_id)
        return
    if m.photo and (m.caption or "").strip()=="/paymentqr":
        await m.reply_text("BHARATPE_QR_FILE_ID:\n"+m.photo[-1].file_id+"\nSet this in your deployment; /paymentqr checks the photo. Telegram requires Stars for digital purchases; QR checkout is disabled by default.")
        return
    if not INDEX_ENABLED:
        await m.reply_text(NEON_INDEX_PAUSED)
        return
    origin=m.forward_origin
    if origin and getattr(getattr(origin,"chat",None),"type",None)=="channel":
        await m.reply_text("Use /index first, then forward the last message of the authorized channel.")
        return
    try:
        n,d,a=map(str.strip,(m.caption or "").split("|",2))
        if not n or a not in ("free","vip"):
            raise ValueError()
    except ValueError:
        if m.photo:
            await m.reply_text("Photo received. Examples: send a photo with caption /welcomephoto for the welcome image, or /paymentqr for the legacy receipt QR. For catalogue metadata, use Example Film | Short description | free.")
            return
        media=m.video or m.document
        if not media:
            return
        d=(m.caption or "").strip()
        n=media.file_name or (d.splitlines()[0] if d else "Video "+media.file_unique_id)
        a="vip"
    kind,fid=("video",m.video.file_id) if m.video else ("document",m.document.file_id) if m.document else ("photo",m.photo[-1].file_id)
    media=m.video or m.document or m.photo[-1]
    from history_index import thumbnail_file_id
    thumb=thumbnail_file_id(media)
    if MONGO_INDEX_ENABLED:
        rows=await asyncio.to_thread(mongo_save,[(n,d,fid,kind,a,media.file_unique_id,media.file_size,thumb)])
        await m.reply_text(f"MongoDB file saved: {rows[0][0]} | {n}" if rows else "Already indexed (MongoDB or Neon).")
        return
    rows=sql("WITH inserted AS (INSERT INTO catalogue(name,description,file_id,kind,access,file_size,unique_file_id,thumbnail_file_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(unique_file_id) DO NOTHING RETURNING id), repaired AS (UPDATE catalogue SET thumbnail_file_id=%s WHERE unique_file_id=%s AND thumbnail_file_id IS NULL AND %s::text IS NOT NULL) SELECT id FROM inserted",(n,d,fid,kind,a,media.file_size,media.file_unique_id,thumb,thumb,media.file_unique_id,thumb))
    if rows and kind in ("video","document"):
        try: await vip_features.record_release(db_query,rows[0][0])
        except Exception: logging.warning("Release alert event unavailable")
    await m.reply_text(f"Uploaded: {rows[0][0]} | {n} | {a.upper()}" if rows else "Already indexed.")

async def delete_worker(app):
    import asyncio
    from telegram.error import BadRequest, Forbidden
    while True:
        try:
            await chat_cleanup.drain_due(db_query,app.bot,CLEANUP_EXCLUDED,(BadRequest,Forbidden))
        except DatabaseUnavailable:
            pass  # Shared DB gate logs outages once per recovery attempt.
        except Exception:
            logging.warning("Auto delete worker error")
        if DB_GATE.status()!="READY":
            now=time.monotonic()
            last=app.bot_data.get("_db_outage_notice")
            if last is None or now-last>=1800:
                app.bot_data["_db_outage_notice"]=now
                try:
                    await asyncio.wait_for(app.bot.send_message(ADMIN,
                        "⚠️ JK • DATABASE ALERT\nDatabase connection unavailable. Automatic bounded retries are active. Check Neon usage and /load."),timeout=5)
                except Exception:
                    logging.debug("Database alert delivery unavailable")
        else:
            app.bot_data.pop("_db_outage_notice",None)
        await asyncio.sleep(10)

def backup_payload():
    import json,gzip
    tables=("support_rate","users","members","plans","catalogue","stars_orders","sponsor_ads","studio_orders","payment_requests","fsub_channels","fsub_settings","fsub_env_state","delete_settings","pending_deletes","verification_settings","verified_users","filter_groups","search_preferences","selected_payment_plan","index_checkpoint","index_channels","database_channel_settings","catalogue_channel_files","vip_reminders","bot_preferences","banned_users","movie_requests","movie_popularity","ai_photo_usage","stream_settings","clone_assignments")+vip_features.BACKUP_TABLES+movie_posts.BACKUP_TABLES+extras.BACKUP_TABLES+operations.BACKUP_TABLES+member_plus.BACKUP_TABLES+group_guard.BACKUP_TABLES+("daily_file_quota",)
    if MONGO_INDEX_ENABLED:
        tables+=("mongo_index_checkpoint","mongo_vip_outbox")
    with psycopg.connect(os.environ["DATABASE_URL"],sslmode="require") as db:
        with db.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            data={}
            for table in tables:
                cur.execute("SELECT * FROM "+table)
                data[table]={"columns":[x.name for x in cur.description],"rows":cur.fetchall()}
    payload=gzip.compress(json.dumps(data,default=str).encode())
    if len(payload)>49*1024*1024:
        raise ValueError("Backup exceeds Telegram upload limit")
    return payload


async def backup_data(bot):
    import io
    payload=await asyncio.to_thread(backup_payload)
    await bot.send_document(ADMIN,document=io.BytesIO(payload),filename="vip-backup-"+str(int(time.time()))+".json.gz",caption="Private database snapshot. Keep secure; contains user and payment records.")

async def maintenance_worker(app):
    import asyncio
    while True:
        try:
            now=int(time.time())
            if os.getenv("AUTO_BACKUP","off").lower()=="on":
                rows=(await db_query("SELECT last_run FROM maintenance_jobs WHERE name='backup'"))
                if not rows or now-rows[0][0]>=86400:
                    await backup_data(app.bot)
                    (await db_query("INSERT INTO maintenance_jobs VALUES ('backup',%s) ON CONFLICT(name) DO UPDATE SET last_run=EXCLUDED.last_run",(now,)))
        except Exception:
            logging.warning("Automatic backup failed")
        try:
            await db_query("DELETE FROM stream_grants g WHERE expiry<=%s OR NOT EXISTS(SELECT 1 FROM catalogue c WHERE c.id=g.movie_id)",(now,))
            await db_query("DELETE FROM daily_file_quota WHERE day<%s",(daily_quota.day(now)-7,))
            for table in ("web_sessions","web_link_tokens","web_verify_tokens","web_download_grants","web_quotes"):
                await db_query("DELETE FROM "+table+" WHERE expires<=%s",(now,))
            await db_query("DELETE FROM verification_tokens WHERE expiry<=%s",(now,))
            await db_query("DELETE FROM group_welcome_claims WHERE joined<%s",(now-86400,))
            await db_query("DELETE FROM group_search_pages WHERE expires<=%s",(now,))
            await db_query("DELETE FROM group_guard_activity WHERE day<%s",(now//86400-90,))
            await db_query("DELETE FROM group_guard_warnings WHERE updated<%s",(now-90*86400,))
        except Exception:
            logging.warning("Expired browser link cleanup failed")
        try:
            for uid,expiry,lang in (await db_query("SELECT m.id,m.expiry,COALESCE(s.lang,'en') FROM members m LEFT JOIN vip_user_settings s ON s.uid=m.id WHERE m.expiry>%s AND m.expiry<=%s AND NOT EXISTS (SELECT 1 FROM vip_reminders r WHERE r.uid=m.id AND r.expiry=m.expiry) AND NOT EXISTS(SELECT 1 FROM banned_users b WHERE b.uid=m.id) LIMIT 100",(now,now+86400))):
                # At most once per expiry, including when a user has blocked the bot.
                claimed=await db_query("INSERT INTO vip_reminders VALUES (%s,%s) ON CONFLICT DO NOTHING RETURNING uid",(uid,expiry))
                if not claimed: continue
                try:
                    message=vip_features.tr(lang,"👑 Your VIP membership expires within 24 hours. Renew if you want to continue.","👑 आपका VIP 24 घंटे में समाप्त होगा। जारी रखने के लिए रिन्यू करें।")
                    await app.bot.send_message(uid,message,reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(vip_features.tr(lang,"💎 Renew Premium","💎 प्रीमियम रिन्यू"),callback_data="plans"),InlineKeyboardButton("👑 My VIP",callback_data="vf:vip")]]))
                except Exception:
                    continue
        except Exception:
            logging.warning("VIP reminder worker failed")
        try:
            await member_plus.worker_once(app.bot,db_query,now)
        except Exception:
            logging.warning("Member request / episode alert worker failed")
        try:
            await vip_features.alert_worker_once(app.bot,db_query,now)
        except Exception:
            logging.warning("Release alert worker failed")
        try:
            await operations.monitor_health(app,db_query,ADMIN)
            await db_query("DELETE FROM ops_tickets WHERE updated<%s",(int(time.time())-90*86400,))
            await db_query("DELETE FROM ops_schedules WHERE created<%s AND status IN ('done','cancelled','draft')",(int(time.time())-90*86400,))
        except Exception:
            logging.warning("Operations maintenance unavailable")
        await asyncio.sleep(300)

async def movie_app_page(u,c,edit=False):
    """Public cinema promo with actual indexed-file count and current access mode."""
    if not vip_features.private(u):
        return
    link=web_portal.url(media_stream.browser_base())
    if not link:
        await u.effective_message.reply_text("JK Cinema website is temporarily unavailable.")
        return
    count_text="Temporarily unavailable"
    free=None
    try:
        rows=await db_query("SELECT (SELECT COUNT(*) FROM catalogue WHERE file_id IS NOT NULL AND file_id<>'' AND kind IN ('video','document') AND file_size>0), (SELECT free_mode FROM web_access_settings WHERE id=1)")
        if rows:
            count_text=f"{int(rows[0][0]):,}"
            free=rows[0][1]
    except Exception:
        logging.warning("Movie app live count unavailable")
    access=("✅ Unlimited free movie & series access" if free is True else
            f"✅ Free access: {daily_quota.LIMIT} files/day after required verification\n💎 VIP: unlimited file access" if free is False else
            "✅ Free account • Current access limits shown on website")
    text=("👑 <b>JK CINEMA CLUB</b> 👑\n━━━━━━━━━━━━━━━━━━\n"
          "🎬 <b>Movies, Web Series &amp; Music</b>\n"
          "🟢 <b>LIVE MOVIE &amp; SERIES FILES:</b> "+count_text+"\n\n"
          "▶️ Watch online • 📥 Direct download\n"
          "✨ HD qualities &amp; language selection\n"
          "📺 Season &amp; episode search • Continue Watching\n"
          "🎵 Hindi, Bhojpuri &amp; more music\n"
          +access+"\n\n"
          "📱 <b>Telegram channel/group joining is not required.</b>\n"
          "Create a free account and enjoy the available library.\n━━━━━━━━━━━━━━━━━━")
    keys=InlineKeyboardMarkup([
        [InlineKeyboardButton("🌐 OPEN MOVIE WEBSITE",url=link,style="success")],
        [InlineKeyboardButton("📲 DOWNLOAD ANDROID APP",url="https://github.com/sunil143786/vip-movie-bot/releases/download/jk-cinema-android-v1.0/JK-Cinema.apk")],
        [InlineKeyboardButton("↻ REFRESH LIVE COUNT",callback_data="movieapp:refresh"),InlineKeyboardButton("🏠 BACK",callback_data="home")]
    ])
    if edit and u.callback_query:
        from telegram.error import BadRequest
        try:await u.callback_query.message.edit_text(text,parse_mode="HTML",reply_markup=keys,disable_web_page_preview=True)
        except BadRequest as exc:
            if "message is not modified" not in str(exc).casefold():raise
    else:
        await u.effective_message.reply_text(text,parse_mode="HTML",reply_markup=keys,disable_web_page_preview=True)


async def website_command(u,c):
    if not vip_features.private(u):
        return
    link=web_portal.url(media_stream.browser_base())
    if not link:
        await u.effective_message.reply_text("Website is temporarily unavailable.")
        return
    if koyeb_deploy.owner_private(u,ADMIN,clone_setup.clone_mode()):
        await u.effective_message.reply_text("🌐 JK CINEMA WEBSITE\nPublic link for sharing:\n"+link+"\n\nOwner login requires your passcode each time you open its button.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔐 OWNER WEBSITE",url=link+"?owner=1",style="success")],[InlineKeyboardButton("🌐 PUBLIC WEBSITE",url=link)]]))
        return
    await u.effective_message.reply_text("🌐 JK CINEMA WEBSITE\nShare this public website link. Telegram is optional.\n"+link,
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🌐 OPEN WEBSITE",url=link,style="success")]]))


async def setownercode_command(u,c):
    if not koyeb_deploy.owner_private(u,ADMIN,clone_setup.clone_mode()):
        return
    m=u.effective_message
    if not web_portal.url(media_stream.browser_base()):
        await m.reply_text("Website is unavailable.")
        return
    args=c.args or []
    if len(args)>1 or (args and not web_portal.valid_owner_passcode(args[0])):
        # Best effort: keep an accidentally sent credential out of chat history.
        try:await m.delete()
        except Exception:pass
        await m.reply_text("Use /setownercode to generate a strong permanent passcode, or /setownercode YOUR_PRIVATE_CODE (8–128 characters, letters and numbers, at least 6 different characters, no spaces).")
        return
    code=args[0] if args else secrets.token_hex(12).upper()
    while not web_portal.valid_owner_passcode(code):
        code=secrets.token_hex(12).upper()
    if args:
        try:await m.delete()
        except Exception:pass
    await web_portal.set_owner_passcode(db_query,ADMIN,code)
    msg="🔐 OWNER PASSCODE SET\n\n"+("Your generated permanent passcode:\n"+code+"\n\n" if not args else "")+(
        "Use Owner Login on the website. Your passcode works until you replace it using /setownercode. All previous owner website sessions have been signed out. Keep the passcode private; it cannot be recovered from the database.")
    keys=InlineKeyboardMarkup([[InlineKeyboardButton("📋 COPY PASSCODE",copy_text=CopyTextButton(text=code))],
        [InlineKeyboardButton("🔐 OWNER WEBSITE",url=web_portal.url(media_stream.browser_base())+"?owner=1")]])
    await m.reply_text(msg,reply_markup=keys)


async def webresetpremium_command(u,c):
    if not koyeb_deploy.owner_private(u,ADMIN,clone_setup.clone_mode()):
        return
    m=u.effective_message
    args=c.args or []
    key="webresetpremium_confirmation"
    if not args:
        local,linked=await web_portal.premium_reset_preview(db_query)
        if not local and not linked:
            c.user_data.pop(key,None)
            await m.reply_text("No active website VIP memberships to reset.")
            return
        code=secrets.token_hex(3).upper()
        c.user_data[key]=(code,time.monotonic()+120)
        await m.reply_text(f"⚠️ RESET ALL WEBSITE PREMIUM\nActive website-only VIP: {local}\nActive linked VIP: {linked}\n\nOnly website VIP will be reset. Telegram bot VIP remains unchanged, even for linked members. Existing payment history and accounts remain. Future membership updates or payment approvals may restore website VIP. This action cannot be undone.\n\nTo confirm within 2 minutes, send:\n/webresetpremium CONFIRM {code}\n\nOr cancel with /webresetpremium cancel")
        return
    if len(args)==1 and args[0].lower()=="cancel":
        c.user_data.pop(key,None)
        await m.reply_text("Website premium reset cancelled.")
        return
    confirmation=c.user_data.get(key)
    if (len(args)!=2 or args[0].upper()!="CONFIRM" or not confirmation
            or time.monotonic()>confirmation[1] or args[1].upper()!=confirmation[0]):
        await m.reply_text("Invalid or expired confirmation. Start again with /webresetpremium.")
        return
    c.user_data.pop(key,None)
    local,linked,revoked=await web_portal.reset_all_website_premium(db_query)
    await m.reply_text(f"✅ Website VIP reset complete.\nWebsite-only memberships reset: {local}\nLinked website memberships reset: {linked}\nWebsite media links revoked: {revoked}\nTelegram bot VIP, accounts and payment history preserved.")


async def webprice_command(u,c):
    if not vip_features.private(u) or not is_admin(u.effective_user.id):
        return
    await u.effective_message.reply_text(await web_portal.set_web_price(db_query,c.args or []))


async def webpayments_command(u,c):
    if not vip_features.private(u) or not is_admin(u.effective_user.id):
        return
    rows=await db_query("SELECT p.id,a.username,p.price,p.days,p.utr FROM payment_requests p JOIN web_accounts a ON a.id=p.web_account_id WHERE p.status='pending' ORDER BY p.id LIMIT 15")
    if not rows:
        await u.effective_message.reply_text("No pending website payments.")
        return
    for rid,username,price,days,utr in rows:
        await u.effective_message.reply_text(f"🌐 Website Payment #{rid}\nAccount: {username}\n₹{price} • {days} days\nUTR: {utr}\nVerify actual receipt before approval.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ Approve",callback_data=f"webpay:yes:{rid}"),InlineKeyboardButton("❌ Reject",callback_data=f"webpay:no:{rid}")]]))


async def mini_app_command(u,c):
    # Legacy command aliases now open the standalone website rather than a WebApp.
    await website_command(u,c)


async def file_limit_command(u,c):
    if not vip_features.private(u):
        return
    uid=u.effective_user.id
    if is_admin(uid) or await asyncio.to_thread(active,uid):
        await u.effective_message.reply_text("💎 UNLIMITED FILE ACCESS\nYour daily file limit is unlimited.")
        return
    left=await daily_quota.remaining(db_query,uid)
    await u.effective_message.reply_text(f"📁 DAILY FILE ALLOWANCE\nRemaining: {left}/15 files\nResets at 12:00 AM IST.\nVIP members have unlimited file access.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("💎 GET VIP",callback_data="plans",style="success")]]))


async def backup_command(u,c):
    if u.effective_user.id!=ADMIN or u.effective_chat.type!="private":
        return
    try:
        await backup_data(c.bot)
    except Exception:
        await u.effective_message.reply_text("Backup failed. Check deployment logs.")

async def shutdown_delete(app):
    client=app.bot_data.pop("verification_http",None)
    if client is not None:
        await client.aclose()
    for key in ("maintenance_task","auto_resume_task","resume_task","schedule_task","fsub_task","mongo_vip_task"):
        task=app.bot_data.get(key)
        if task:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
    task=app.bot_data.get("delete_task")
    if task:
        task.cancel()
        await asyncio.gather(task,return_exceptions=True)

async def auto_resume_index(app):
    """Recover from deploy/restart without resetting a durable checkpoint."""
    if not INDEX_ENABLED:
        return
    from types import SimpleNamespace
    ctx=SimpleNamespace(bot=app.bot,bot_data=app.bot_data)
    # Let HTTP health checks and Telegram webhook startup settle first.
    await asyncio.sleep(20)
    while True:
        try:
            rows=await index_db_query("SELECT channel,transport,job_key FROM index_checkpoint WHERE id=1 AND resume_enabled AND NOT paused AND next_id<=last_id")
            if not rows or app.bot_data.get("index_running"):
                return
            channel,transport,previous_job=rows[0]
            await authorized_index_channel(ctx,int(channel))
            if transport=="mtproto" and not index_credentials_ready():
                raise ValueError("MTProto credentials unavailable")
            if transport=="botapi" and index_credentials_ready():
                transport="mtproto"
            if app.bot_data.get("index_running"):
                return
            job=secrets.token_hex(8)
            app.bot_data.update(index_running=True,index_stop=False,index_job=job)
            try:
                # Compare-and-swap ownership and use the latest committed cursor.
                # Never overwrite a manual pause/cancel or a newer index job.
                claimed=await index_db_query(
                    "UPDATE index_checkpoint SET job_key=%s,transport=%s WHERE id=1 AND channel=%s "
                    "AND job_key IS NOT DISTINCT FROM %s AND resume_enabled AND NOT paused "
                    "AND next_id<=last_id RETURNING next_id,last_id",
                    (job,transport,str(channel),previous_job))
                if claimed and not app.bot_data.get("index_stop"):
                    first,last=claimed[0]
                    app.bot_data["resume_task"]=asyncio.create_task(range_worker(ctx,first,last,str(channel),job,transport=transport))
                    return
            finally:
                if "resume_task" not in app.bot_data and app.bot_data.get("index_job")==job:
                    app.bot_data.pop("index_job",None)
                    app.bot_data["index_running"]=False
            return
        except Exception:
            # Keep the saved checkpoint on temporary startup/network failure.
            # Admin pause/cancel is checked again before each retry.
            logging.warning("Automatic index resume waiting for channel/database access")
            await asyncio.sleep(30)


async def startup(app):
    import asyncio
    await extras.load_settings(db_query,app.bot_data)
    await vip_reactions.load_settings(db_query,app.bot_data)
    await media_spoilers.load_settings(db_query,app.bot_data)
    await operations.load_settings(db_query,app.bot_data)
    try:
        await asyncio.wait_for(help_catalog.sync_menus(app.bot,ADMIN,admin_ids()[1:]),timeout=10)
    except Exception:
        logging.warning("Telegram command menu sync unavailable; /commands remains available")
    try:
        app.bot_data["fsub_env_status"]=await asyncio.wait_for(
            force_subscribe.sync_environment(app.bot,db_query),timeout=25)
    except force_subscribe.FsubConfigError as exc:
        app.bot_data["fsub_env_status"]="AUTH_CHANNEL setup failed: "+str(exc)+" Existing settings retained."
        logging.warning("Force Subscribe environment setup invalid")
    except Exception:
        app.bot_data["fsub_env_status"]="AUTH_CHANNEL setup unavailable. Existing settings retained. Check bot admin rights and retry deployment."
        logging.warning("Force Subscribe environment setup unavailable")
    app.bot_data["delete_task"]=asyncio.create_task(delete_worker(app))
    app.bot_data["fsub_task"]=asyncio.create_task(fsub_worker(app))
    app.bot_data["maintenance_task"]=asyncio.create_task(maintenance_worker(app))
    app.bot_data["schedule_task"]=asyncio.create_task(operations.schedule_worker(app,db_query))
    app.bot_data["auto_resume_task"]=asyncio.create_task(auto_resume_index(app))
    if MONGO_INDEX_ENABLED:
        app.bot_data["mongo_vip_task"]=asyncio.create_task(mongo_vip.worker(app,db_query))
    from datetime import datetime
    from zoneinfo import ZoneInfo
    if LOG_CHANNEL:
        try:
            now=datetime.now(ZoneInfo("Asia/Kolkata"))
            await app.bot.send_message(int(LOG_CHANNEL),f"#BotStartup\nDate: {now:%Y-%m-%d}\nTime: {now:%H:%M:%S}\nTimezone: Asia/Kolkata\nBot initialized")
        except Exception:
            logging.warning("Startup log failed")

async def stars_checkout(u,c):
    q=u.pre_checkout_query
    if q.invoice_payload.startswith((group_clone.PREFIX,developer_studio.PREFIX,sponsored_ads.PREFIX)):
        # No new charge for a discontinued service, including old invoices.
        # Successful-payment events already in flight still settle below.
        await q.answer(ok=False,error_message="This service is discontinued. Contact /paysupport.")
        return
    try:
        rows=(await db_query("SELECT uid,price FROM stars_orders WHERE payload=%s AND charge IS NULL AND (recipient IS NULL OR (EXISTS(SELECT 1 FROM users WHERE id=recipient) AND NOT EXISTS(SELECT 1 FROM banned_users WHERE uid=recipient)))",(q.invoice_payload,)))
        ok=bool(rows and rows[0]==(q.from_user.id,q.total_amount) and q.currency=="XTR")
    except Exception:
        ok=False
    await q.answer(ok=ok,error_message=None if ok else "Invalid or unavailable order. Please create a new invoice.")

async def stars_paid(u,c):
    p=u.effective_message.successful_payment
    if p.invoice_payload.startswith(group_clone.PREFIX):
        await group_clone.paid(u,c,db_query,ADMIN)
        raise ApplicationHandlerStop
    if p.invoice_payload.startswith(developer_studio.PREFIX):
        await developer_studio.paid(u,c,db_query,ADMIN)
        raise ApplicationHandlerStop
    if p.invoice_payload.startswith(sponsored_ads.PREFIX):
        await sponsored_ads.paid(u,c,db_query,ADMIN)
        raise ApplicationHandlerStop
    uid=u.effective_user.id
    if p.currency!="XTR":
        return
    now=int(time.time())
    rows=await db_query("WITH paid AS (UPDATE stars_orders SET charge=%s WHERE payload=%s AND uid=%s AND price=%s AND charge IS NULL RETURNING COALESCE(recipient,uid) AS target,days), grant_vip AS (INSERT INTO members(id,expiry) SELECT target,%s+days*86400::bigint FROM paid ON CONFLICT(id) DO UPDATE SET expiry=GREATEST(members.expiry,%s)+(EXCLUDED.expiry-%s) RETURNING id,expiry) SELECT g.id,g.expiry,p.days FROM grant_vip g JOIN paid p ON p.target=g.id",(p.telegram_payment_charge_id,p.invoice_payload,uid,p.total_amount,now,now,now))
    if rows:
        target,expiry,days=rows[0]
        await log_premium_event(c,target,now,expiry,"Telegram Stars",f"{p.total_amount} XTR",days,user=u.effective_user if target==uid else None)
        if target==uid:
            confirmation=await vip_welcome.reply(u.effective_message,uid,rows[0][1],"payment",getattr(u.effective_user,"first_name",None))
        else:
            confirmation=await u.effective_message.reply_text(f"🎁 Gift payment successful! VIP was activated for Telegram ID {target}.")
            await vip_welcome.notify(c.bot,target,rows[0][1],"gift")
        vip_reactions.for_update(u,c,"payment",db_query,True if target==uid else None,confirmation=confirmation)
    else:
        await u.effective_message.reply_text("Payment already processed or needs review. Use /paysupport if VIP is not active.")
    raise ApplicationHandlerStop

async def paysupport(u,c):
    if u.effective_chat.type!="private":
        return
    await u.effective_message.reply_text("For payment support, contact the bot administrator. Keep your Telegram Stars receipt.")
    await send_log(c,f"#PaymentSupport User: {u.effective_user.id}")

async def vip_user_command(u,c):
    if not vip_features.private(u): return
    cmd=u.effective_message.text.split()[0].split("@")[0].lower().lstrip("/")
    uid=u.effective_user.id
    if cmd in ("redeem","details","coupon") and c.args:
        lang=await vip_features.lang_for(db_query,uid)
        value=" ".join(c.args)
        if cmd=="redeem":
            success=await vip_features.redeem(u.effective_message,db_query,uid,value,lang)
            vip_reactions.for_update(u,c,"premium" if success else "invalid",db_query,True if success else None)
        elif cmd=="coupon": await vip_features.apply_coupon(u,c,db_query,value)
        else: await vip_features.movie_details(u.effective_message,value[:150],lang,db=db_query)
        return
    await vip_features.route(u,c,db_query,"vf:"+("search" if cmd=="smartsearch" else cmd),STARS_PLANS,owner=is_admin(uid))


async def ops_user_action(u,c,action):
    if not operations.private(u):
        return
    m=menu_view(u,c).effective_message if action in ("last","recommend","leaderboard","feedback","announcements","ann_toggle") else u.effective_message
    uid=u.effective_user.id
    if action=="last":
        await operations.last_file(m,db_query,uid)
    elif action=="recommend":
        if not is_admin(uid) and not (await db_query("SELECT private_enabled FROM search_preferences WHERE id=1"))[0][0]:
            await m.reply_text("Private searching is disabled.")
            return
        await operations.recommendations(m,db_query,uid)
    elif action=="leaderboard":
        await operations.leaderboard(m,db_query,uid)
    elif action=="feedback":
        await operations.feedback_page(m,db_query,uid)
    elif action.startswith("rate:"):
        confirmation=await operations.rate(m,db_query,uid,action[5:])
        if confirmation is not None:
            vip_reactions.for_update(u,c,"feedback",db_query,confirmation=confirmation)
    elif action=="tickets":
        await m.reply_text("My Tickets has been removed. Contact /support for assistance.")
    elif action in ("announcements","ann_toggle"):
        await operations.announcements(m,db_query,uid,action=="ann_toggle")


async def ops_admin_action(u,c,action):
    if not operations.private(u) or not is_admin(u.effective_user.id):
        return
    m=u.effective_message
    if action=="menu":
        await operations.admin_page(m,db_query,c)
    elif action=="analytics":
        await operations.analytics(m,db_query)
    elif action=="duplicates":
        await operations.duplicates(m,db_query)
    elif action=="dbhealth":
        await operations.dbhealth(m,db_query,c)
    elif action=="inbox":
        await operations.tickets_page(m,db_query)
    elif action in ("welcome_notice","health_alerts"):
        await db_query("UPDATE ops_settings SET "+action+"=NOT "+action+" WHERE id=1")
        await operations.admin_page(m,db_query,c)
    elif action=="welcome_text":
        if c.user_data.get("index_wizard"):
            await m.reply_text("Finish or cancel the index request first.")
            return
        vip_features.set_state(c,"welcome_text")
        await m.reply_text("Send your new welcome text (max 220 characters).\nExample: Welcome to VIP Cinema! Send a movie name to search.\nUse /admin to cancel.")
    elif action=="schedules":
        await operations.schedules(m,db_query)
    elif action=="custom_help":
        await m.reply_text("📣 CUSTOM BROADCAST\nReply to your own text, photo or video with /custombroadcast OR /custombroadcast Button Label | https://example.com. Review the draft and tap Confirm. Only opted-in members receive it.")
    elif action.startswith(("ticketreply:","ticketclose:","scheduleconfirm:","schedulecancel:")):
        sub,value=action.split(":",1)
        if not operations.valid_id(value):
            return
        number=int(value)
        if sub=="ticketreply":
            await support_ticket_reply(u,c,number)
        elif sub=="ticketclose":
            rows=await operations.ticket_state(db_query,number,("pending","open","replied"),"closed")
            await m.reply_text(f"Ticket #{number} closed." if rows else "Ticket unavailable or already closed.")
        else:
            await operations.schedule_action(m,db_query,number,sub=="scheduleconfirm")


async def ops_command(u,c):
    cmd=u.effective_message.text.split()[0].split("@")[0].lower()
    member={"/continue":"last","/recommend":"recommend","/leaderboard":"leaderboard","/feedback":"feedback","/tickets":"tickets","/announcements":"announcements"}
    owner={"/analytics":"analytics","/duplicates":"duplicates","/dbhealth":"dbhealth","/ticketsadmin":"inbox","/schedules":"schedules"}
    if cmd in member:
        await ops_user_action(u,c,member[cmd])
    elif operations.private(u) and is_admin(u.effective_user.id):
        if cmd in owner:
            await ops_admin_action(u,c,owner[cmd])
        elif cmd=="/custombroadcast":
            await operations.custom_draft(u.effective_message,db_query,c.args)
        elif cmd=="/makecoupon":
            await vip_features.make_coupon(u.effective_message,db_query,c.args,await price_settings.stars_plans(db_query))
        elif cmd=="/comingadd":
            await vip_features.add_coming(u.effective_message,db_query,c.args)
        elif cmd=="/comingremove":
            if len(c.args)==1 and vip_features.valid_id(c.args[0]):
                await vip_features.remove_coming(u.effective_message,db_query,int(c.args[0]))
            else:
                await u.effective_message.reply_text(usage_examples.usage("comingremove"))
        elif cmd=="/schedule":
            await operations.schedule_draft(u.effective_message,db_query,c.args)
        elif cmd=="/schedulecancel":
            if len(c.args)==1 and operations.valid_id(c.args[0]):
                await operations.schedule_action(u.effective_message,db_query,int(c.args[0]),False)
            else:
                await u.effective_message.reply_text(usage_examples.usage("schedulecancel"))


async def extra_user_action(u,c,action):
    if not vip_features.private(u):
        return
    m=menu_view(u,c).effective_message if action in ("trial","refer","status") else u.effective_message
    uid=u.effective_user.id
    if action=="trial":
        await extras.trial_page(m,db_query,uid)
    elif action=="claim":
        rows=await extras.claim_trial(db_query,uid)
        if rows:
            confirmation=await vip_welcome.reply(m,uid,rows[0][0],"trial",getattr(u.effective_user,"first_name",None))
            vip_reactions.for_update(u,c,"trial",db_query,True,confirmation=confirmation)
        else:
            await extras.trial_page(m,db_query,uid)
    elif action=="refer":
        await extras.referral_page(m,db_query,uid,c.bot.username)
    elif action=="status":
        await extras.status_page(m,c,db_query)


async def extra_command(u,c):
    command=u.effective_message.text.split()[0].split("@")[0].lower()
    await extra_user_action(u,c,{"/trial":"trial","/refer":"refer","/status":"status"}.get(command,""))


async def speed_command(u,c):
    if not u.effective_user or not is_admin(u.effective_user.id) or u.effective_chat.type!="private":
        return
    then=time.perf_counter()
    try:
        await db_query("SELECT 1")
        db_ms=f"{(time.perf_counter()-then)*1000:.0f} ms"
    except Exception:
        db_ms="unavailable"
    then=time.perf_counter()
    try:
        await c.bot.get_me()
        telegram_ms=f"{(time.perf_counter()-then)*1000:.0f} ms"
    except Exception:
        telegram_ms="unavailable"
    hits,misses,entries=SEARCH_CACHE.stats()
    await u.effective_message.reply_text(f"⚡ Response check\nDatabase: {db_ms}\nTelegram API: {telegram_ms}\nIndex running: {bool(c.bot_data.get('index_running'))}\nSmart Cache: {entries} entries • {hits} hits • {misses} misses")


def load_memory_snapshot():
    """Read current Linux memory metrics; never expose environment variables."""
    from pathlib import Path
    def read_number(path):
        try:
            raw=Path(path).read_text().strip()
            value=int(raw)
            return value if 0<=value<2**60 else None
        except (OSError,ValueError):
            return None
    rss=None
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                rss=int(line.split()[1])*1024
                break
    except (OSError,ValueError,IndexError):
        pass
    used=read_number("/sys/fs/cgroup/memory.current")
    limit=read_number("/sys/fs/cgroup/memory.max")
    if used is None:
        used=read_number("/sys/fs/cgroup/memory/memory.usage_in_bytes")
        limit=read_number("/sys/fs/cgroup/memory/memory.limit_in_bytes")
    return rss,used,limit


async def load_command(u,c):
    if not u.effective_user or not is_admin(u.effective_user.id) or u.effective_chat.type!="private":
        return
    t0,p0=time.monotonic(),time.process_time()
    await asyncio.sleep(0.3)
    cpu=100*(time.process_time()-p0)/max(0.001,time.monotonic()-t0)
    rss,used,limit=await asyncio.to_thread(load_memory_snapshot)
    def mib(n):
        return f"{n/1024**2:.1f} MiB" if isinstance(n,int) else "Unavailable"
    search=c.bot_data.get("_search_load",{})
    service=c.bot_data.get("media_service")
    available=getattr(getattr(service,"slots",None),"_value",None)
    streams=f"{media_stream.MAX_STREAMS-available}/{media_stream.MAX_STREAMS}" if isinstance(available,int) else "Unavailable"
    queue=getattr(c.application,"update_queue",None)
    pending=queue.qsize() if queue is not None else "Unavailable"
    pool={}
    try:
        if DB_POOL is not None:
            pool=DB_POOL.get_stats()
    except Exception:
        pass
    hits,misses,entries=SEARCH_CACHE.stats()
    await u.effective_message.reply_text(
        "⚡ JK • LIVE LOAD\n\n"
        f"CPU (bot process): {cpu:.1f}% of one core\n"
        f"Bot RAM: {mib(rss)}\n"
        f"Container RAM: {mib(used)} / {mib(limit)}\n"
        f"Telegram update queue: {pending}\n"
        f"Search: {search.get('active',0)}/{SEARCH_QUERY_SLOTS} active • {search.get('waiting',0)} waiting\n"
        f"DB pool: {pool.get('pool_available','?')}/{pool.get('pool_size','?')} available • {pool.get('requests_waiting','?')} waiting\n"
        f"DB retry gate: {DB_GATE.status()}\n"
        f"Browser transfers: {streams}\n"
        f"Reel jobs: {len(c.bot_data.get('_reel_jobs',{}).get('active',()))}\n"
        f"Index running: {'YES' if c.bot_data.get('index_running') else 'NO'}\n"
        f"Index backend: {INDEX_BACKEND}\n"
        f"Neon catalogue indexing: {'ON' if NEON_INDEX_ENABLED else 'PAUSED'}\n"
        f"Mongo VIP sync: {c.bot_data.get('_mongo_vip_sync_state','Starting') if MONGO_INDEX_ENABLED else 'Not configured'}\n"
        f"Search cache: {entries} entries • {hits} hits / {misses} misses\n"
        f"Routine index logs skipped during channel errors: {_routine_log_skipped}\n\n"
        "Snapshot only; CPU is sampled over 0.3 seconds."
    )


async def mongo_status_command(u,c):
    if not u.effective_user or not is_admin(u.effective_user.id) or u.effective_chat.type!="private":
        return
    if not MONGO_INDEX_ENABLED:
        await u.effective_message.reply_text("MongoDB is not configured. Set MONGODB_URI as a private Koyeb variable.")
        return
    try:
        count=await asyncio.to_thread(mongo_catalog.count)
    except mongo_catalog.MongoUnavailable:
        await u.effective_message.reply_text("MongoDB could not be reached. Check the URI, Atlas database user and network access. No Neon indexing fallback was enabled.")
        return
    await u.effective_message.reply_text(f"✅ MongoDB catalogue reachable\nFiles: {count}\nNeon indexing: PAUSED\nExisting Neon files are retained.")


async def mongo_vip_status_command(u,c):
    if not u.effective_user or not is_admin(u.effective_user.id) or u.effective_chat.type!="private":
        return
    m=u.effective_message
    if not MONGO_INDEX_ENABLED:
        await m.reply_text("MongoDB is not configured.")
        return
    try:
        now=int(time.time())
        pending,authoritative=(await db_query(
            "SELECT (SELECT count(*) FROM mongo_vip_outbox WHERE synced_revision<revision),"
            "(SELECT count(*) FROM members WHERE expiry>%s)",(now,)))[0]
        copied=await asyncio.to_thread(mongo_vip.active_count,now)
    except (DatabaseUnavailable,mongo_catalog.MongoUnavailable):
        await m.reply_text("VIP synchronization status unavailable. Existing payment data is retained.")
        return
    await m.reply_text(
        f"👑 JK • VIP DATABASE\nNeon active VIP: {authoritative}\nMongoDB active VIP: {copied}\nPending records: {pending}\n"
        f"Sync: {c.bot_data.get('_mongo_vip_sync_state','Starting')}\n"
        "Payment and access authority: Neon (MongoDB synchronized copy).")


async def retired_reply(u):
    if u.effective_chat and u.effective_chat.type=="private":
        await u.effective_message.reply_text("This feature has been removed. Open /start for current features. For previous payments, contact /paysupport.")


async def sponsor_command(u,c):
    cmd=u.effective_message.text.split()[0].split("@")[0].lower()
    # Unlisted admin-only recovery for existing paid/unpaid records.
    if is_admin(u.effective_user.id) and cmd in ("/ads","/adreject","/adstop"):
        await sponsored_ads.command(u,c,db_query,is_admin,ADMIN)
    else:
        await retired_reply(u)


async def studio_command(u,c):
    cmd=u.effective_message.text.split()[0].split("@")[0].lower()
    if is_admin(u.effective_user.id) and cmd in ("/serviceorders","/servicereject","/servicedeliver","/servicerefund"):
        await developer_studio.command(u,c,db_query,is_admin,ADMIN)
    else:
        await retired_reply(u)


async def group_clone_command(u,c):
    if group_clone.private(u) and any(group_clone.TOKEN_RE.fullmatch(v) for v in (c.args or [])):
        try:
            await u.effective_message.delete()
        except Exception:
            pass
        await c.bot.send_message(u.effective_user.id,"Never send a bot token in Telegram chat. If you sent one, revoke it in BotFather. New clone enrollment is closed.")
        return
    cmd=u.effective_message.text.split()[0].split("@")[0].lower()
    if (is_admin(u.effective_user.id) and cmd in ("/cloneusers","/cloneadminrelease")) or cmd in ("/clonerelease","/delclone"):
        await group_clone.command(u,c,db_query,is_admin)
    else:
        await retired_reply(u)

def main():
    from psycopg_pool import ConnectionPool
    global DB_POOL
    DB_POOL=ConnectionPool(os.environ["DATABASE_URL"],kwargs={"sslmode":"require","prepare_threshold":None,"connect_timeout":5},min_size=1,max_size=4,timeout=5,max_waiting=12,max_idle=120,max_lifetime=900,reconnect_timeout=60,open=True)
    try:
        DB_POOL.wait(timeout=30)
        run_bot()
    finally:
        DB_POOL.close()
        DB_POOL=None


def run_bot():
    # Validate isolation before any app migrations or webhook registration.
    token=os.environ["BOT_TOKEN"]
    bot_id=clone_setup.token_bot_id(token)
    is_clone=clone_setup.clone_mode()
    admin_ids()  # Validate delegate ID before any database or webhook changes.
    if is_clone:
        expected=clone_setup.clone_webhook_url(media_stream.browser_base(),os.getenv("KOYEB_PUBLIC_DOMAIN",""),os.getenv("WEBHOOK_SECRET",""))
        asyncio.run(clone_setup.verify_clone_token(token,expected))
    connection=DB_POOL.connection() if DB_POOL is not None else psycopg.connect(os.environ["DATABASE_URL"],sslmode="require")
    with connection as db:
        clone_setup.claim_database(db,bot_id,is_clone)
    setup()
    use_stream=media_stream.configured() or group_clone.configured(media_stream.browser_base()) or mini_app.configured(media_stream.browser_base()) or web_portal.enabled(media_stream.browser_base())
    builder=Application.builder().bot(chat_cleanup.make_bot(token,db_query,CLEANUP_EXCLUDED,ADMIN)).concurrent_updates(UserUpdateProcessor()).post_init(startup).post_stop(shutdown_delete)
    app=(builder.updater(None) if use_stream else builder).build()
    app.add_handler(MessageHandler(filters.UpdateType.MESSAGE & (filters.ChatType.PRIVATE | filters.ChatType.GROUPS),chat_cleanup.incoming_handler(db_query,CLEANUP_EXCLUDED)),group=-5)
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.COMMAND,support_reset_on_command),group=-4)
    app.add_handler(MessageHandler(filters.ChatType.GROUPS & (filters.UpdateType.MESSAGE | filters.UpdateType.EDITED_MESSAGE) & ~filters.StatusUpdate.ALL,group_guard_message),group=-4)
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.User(admin_ids()) & ~filters.COMMAND & ~filters.SUCCESSFUL_PAYMENT,index_wizard_input),group=-3)
    app.add_handler(CommandHandler(["groupguard","groupbad","grouptop","groupinactive","groupmod"],group_guard_command),group=-2)
    app.add_handler(PreCheckoutQueryHandler(stars_checkout),group=-2)
    app.add_handler(MessageHandler(filters.SUCCESSFUL_PAYMENT,stars_paid),group=-2)
    app.add_handler(CommandHandler("paysupport",paysupport),group=-2)
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE | filters.ChatType.GROUPS,access_guard),group=-1)
    app.add_handler(CallbackQueryHandler(access_guard),group=-1)
    app.add_handler(CommandHandler(["clone","clonebot","setcloneprice","clonerelease","delclone","cloneusers","cloneadminrelease"],group_clone_command))
    app.add_handler(CommandHandler(["studio","botsetup","logomaker","aivoice","serviceorder","myservices","serviceorders","servicequote","servicereject","servicedeliver","servicerefund"],studio_command))
    app.add_handler(CommandHandler(["advertise","adrequest","myads","sponsors","ads","adapprove","adreject","adstop"],sponsor_command))
    app.add_handler(CommandHandler("post",post_command))
    app.add_handler(CommandHandler("request",request_movie))
    app.add_handler(CommandHandler(["myrequests","episodes","favourite","myreports","filereports","requestdone","setcast"],member_plus_command))
    app.add_handler(CommandHandler("support",support_begin))
    app.add_handler(CommandHandler("supportcancel",support_cancel))
    app.add_handler(CommandHandler("utr",submit_utr))
    app.add_handler(CommandHandler("plans",plans_command))
    app.add_handler(CommandHandler("paymentqr",payment_qr_check))
    app.add_handler(CommandHandler(["watchlist","history","redeem","details","alerts","language","smartsearch","vip","coupon","coming","surprise"],vip_user_command))
    app.add_error_handler(capture_error)
    app.add_handler(CommandHandler("logs",logs_command))
    app.add_handler(CommandHandler(["deploy","redeploy"],redeploy_command))
    app.add_handler(CommandHandler("speed",speed_command))
    app.add_handler(CommandHandler("load",load_command))
    app.add_handler(CommandHandler("mongostatus",mongo_status_command))
    app.add_handler(CommandHandler("mongovipstatus",mongo_vip_status_command))
    app.add_handler(CommandHandler(["trial","refer","status"],extra_command))
    app.add_handler(CommandHandler(["continue","recommend","leaderboard","feedback","tickets","announcements","analytics","duplicates","dbhealth","ticketsadmin","schedules","schedule","schedulecancel","custombroadcast","makecoupon","comingadd","comingremove"],ops_command))
    app.add_handler(CommandHandler("backup",backup_command))
    app.add_handler(CommandHandler("start",start))
    app.add_handler(CommandHandler(["app","cinema"],mini_app_command))
    app.add_handler(CommandHandler("website",website_command))
    app.add_handler(CommandHandler("webpayments",webpayments_command))
    app.add_handler(CommandHandler(["webprice","setwebprice","setwebplans"],webprice_command))
    app.add_handler(CommandHandler("webresetpremium",webresetpremium_command))
    app.add_handler(CommandHandler(["setownercode","webownercode"],setownercode_command))
    app.add_handler(CommandHandler("limit",file_limit_command))
    app.add_handler(CommandHandler(["help","features"],features_page))
    app.add_handler(CommandHandler(["commands","allcommands"],commands_page))
    app.add_handler(CommandHandler("about",about_page))
    app.add_handler(CommandHandler("verify",verification_link))
    app.add_handler(CommandHandler("myid",myid))
    app.add_handler(CommandHandler("makecode",makecode_command))
    app.add_handler(CommandHandler("font",font_command))
    app.add_handler(CommandHandler("fontcancel",font_cancel))
    app.add_handler(CommandHandler("voice",voice_command))
    app.add_handler(CommandHandler("voicecancel",voice_cancel))
    app.add_handler(CommandHandler("search",search))
    app.add_handler(CommandHandler("movies",search))
    app.add_handler(CommandHandler("reel",reel_command))
    app.add_handler(CommandHandler(["ban","unban","maintenanceon","maintenanceoff","setwelcome","requests","admin","addmovie","deletemovie","addvip","removevip","setprice","setplans","setstars","members","users","broadcast","verifyon","verifyoff","setverify","indexstatus","logtest","index","indexstop","indexpause","indexresume","indexcancel","channel","setskip","fsubadd","fsubremove","fsubon","fsuboff","fsublist","deleteon","deleteoff","setdelete","verifystages","verifystatus","verifyresetme","pmsearchon","pmsearchoff","protecton","protectoff","streamon","streamoff","streamstatus","dashboard"],admin))
    app.add_handler(MessageHandler(filters.ChatType.GROUPS & filters.StatusUpdate.NEW_CHAT_MEMBERS,group_join_message))
    app.add_handler(ChatJoinRequestHandler(join_request))
    app.add_handler(ChatMemberHandler(membership_changed,ChatMemberHandler.CHAT_MEMBER))
    app.add_handler(ChatMemberHandler(bot_group_membership,ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(CallbackQueryHandler(buttons))
    app.add_handler(MessageHandler(filters.UpdateType.CHANNEL_POST & (filters.VIDEO | filters.Document.ALL),channel_index))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & (filters.VIDEO | filters.Document.ALL | filters.PHOTO),upload))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.TEXT & ~filters.COMMAND,text_search))
    app.add_handler(MessageHandler(filters.ChatType.GROUPS & filters.UpdateType.MESSAGE & filters.TEXT & ~filters.COMMAND,group_search))
    if use_stream:
        asyncio.run(media_stream.run_webhook_and_media(app,db_query,admin_ids(),startup,shutdown_delete))
        return
    app.run_webhook(listen="0.0.0.0",port=int(os.getenv("PORT","8000")),url_path="telegram",webhook_url=(media_stream.browser_base() or os.environ["WEBHOOK_URL"].strip().rstrip("/"))+"/telegram",secret_token=os.environ["WEBHOOK_SECRET"],bootstrap_retries=5,allowed_updates=["message","edited_message","callback_query","channel_post","chat_join_request","chat_member","my_chat_member","pre_checkout_query"])

if __name__=="__main__":
    main()


