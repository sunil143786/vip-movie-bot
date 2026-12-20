import os
import time
import secrets
import hashlib
import httpx
from urllib.parse import urlparse
import logging
import psycopg
import asyncio
import json
from functools import partial
from contextlib import asynccontextmanager
from types import SimpleNamespace
import media_stream
import audio_info
import group_guard
import force_subscribe
import clone_setup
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
from search_filters import FILTERS, PAGE_SIZE, build_where, filter_label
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

async def capture_error(u,c):
    err=c.error
    logging.error("Unhandled bot error",exc_info=(type(err),err,err.__traceback__) if err else None)

INDEX_CHANNEL = os.getenv("INDEX_CHANNEL_ID","").strip()
INDEX_ACCESS = "free"
LOG_CHANNEL = os.getenv("LOG_CHANNEL_ID","").strip()
CLEANUP_EXCLUDED = chat_cleanup.excluded_chats(INDEX_CHANNEL, LOG_CHANNEL, os.getenv("INDEX_STORAGE_ID"))

async def send_log(c, message):
    if not LOG_CHANNEL:
        return
    try:
        await c.bot.send_message(chat_id=int(LOG_CHANNEL),text=message[:4000])
    except Exception:
        logging.warning("Log channel delivery failed")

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


def sql(query, args=()):
    # A pooled connection commits or rolls back on leaving the context, then is reused.
    connection=DB_POOL.connection() if DB_POOL is not None else psycopg.connect(os.environ["DATABASE_URL"],sslmode="require")
    with connection as db:
        with db.cursor() as cur:
            # No bind parameters: use unparameterized execution so SQL percent
            # signs (e.g. LIKE patterns or migration blocks) remain literal.
            if args:
                cur.execute(query, args)
            else:
                cur.execute(query)
            rows=cur.fetchall() if cur.description else []
    # Only invalidate after the transaction successfully commits.
    SEARCH_CACHE.after_write(query)
    return rows


async def db_query(query,args=()):
    """Keep slow PostgreSQL network I/O off the Telegram event loop."""
    return await asyncio.to_thread(sql,query,args)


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
    sql("CREATE TABLE IF NOT EXISTS index_channels (id BIGINT PRIMARY KEY, title TEXT NOT NULL)")
    database_channels.setup(sql,INDEX_CHANNEL)
    sql("CREATE TABLE IF NOT EXISTS vip_reminders (uid BIGINT, expiry BIGINT, PRIMARY KEY(uid,expiry))")
    sql("CREATE TABLE IF NOT EXISTS maintenance_jobs (name TEXT PRIMARY KEY, last_run BIGINT NOT NULL)")
    sql("CREATE TABLE IF NOT EXISTS members (id BIGINT PRIMARY KEY, expiry BIGINT)")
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
    sql("CREATE TABLE IF NOT EXISTS filter_groups (id BIGINT PRIMARY KEY, enabled BOOLEAN NOT NULL DEFAULT TRUE)")
    sql("CREATE TABLE IF NOT EXISTS group_welcome_claims (chat BIGINT NOT NULL,uid BIGINT NOT NULL,joined BIGINT NOT NULL,PRIMARY KEY(chat,uid))")
    sql("CREATE INDEX IF NOT EXISTS group_welcome_claims_joined ON group_welcome_claims(joined)")
    # Preserve old explicitly enabled groups' cleanup policy. New groups only
    # expire bot replies and actual searches, never arbitrary group chatter.
    sql("ALTER TABLE filter_groups ADD COLUMN IF NOT EXISTS delete_members BOOLEAN NOT NULL DEFAULT TRUE")
    sql("ALTER TABLE filter_groups ALTER COLUMN delete_members SET DEFAULT FALSE")
    sql("CREATE TABLE IF NOT EXISTS search_preferences (id INTEGER PRIMARY KEY, private_enabled BOOLEAN NOT NULL DEFAULT TRUE, protect BOOLEAN NOT NULL DEFAULT FALSE)")
    sql("INSERT INTO search_preferences(id) VALUES (1) ON CONFLICT DO NOTHING")
    sql("ALTER TABLE search_preferences ADD COLUMN IF NOT EXISTS result_links BOOLEAN NOT NULL DEFAULT TRUE")
    apply_media_defaults()
    sql("ALTER TABLE catalogue ADD COLUMN IF NOT EXISTS file_size BIGINT")
    sql("ALTER TABLE catalogue ADD COLUMN IF NOT EXISTS unique_file_id TEXT")
    sql("CREATE UNIQUE INDEX IF NOT EXISTS catalogue_unique_file ON catalogue(unique_file_id)")
    vip_features.setup(sql)
    movie_posts.setup(sql)
    extras.setup(sql)
    operations.setup(sql)
    price_settings.setup(sql)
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

def home(username,lang="en"):
    """Main Telegram keyboard; colours depend on the user's Telegram client."""
    t=lambda en,hi:vip_features.tr(lang,en,hi)
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(t("👥 ᴀᴅᴅ ᴛᴏ ɢʀᴏᴜᴘ","👥 ग्रुप में जोड़ें"),url=f"https://t.me/{username}?startgroup=start",style="success")],
        [InlineKeyboardButton(t("⚙️ ꜰᴇᴀᴛᴜʀᴇs","⚙️ सुविधाएँ"),callback_data="features",style="primary"),
         InlineKeyboardButton(t("💎 ɢᴇᴛ ᴠɪᴘ","💎 प्रीमियम लें"),callback_data="plans",style="success")],
        [InlineKeyboardButton(t("ℹ️ ᴀʙᴏᴜᴛ ʙᴏᴛ","ℹ️ जानकारी"),callback_data="about")],
        [InlineKeyboardButton(t("⚡ ᴀᴅᴠᴀɴᴄᴇᴅ ꜰᴇᴀᴛᴜʀᴇs","⚡ एडवांस सुविधाएँ"),callback_data="advanced",style="primary")],
        [InlineKeyboardButton(t("💬 sᴜᴘᴘᴏʀᴛ","💬 सहायता"),callback_data="support",style="success")],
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


async def advanced_page(u,c):
    if not u.effective_user or not u.effective_chat or u.effective_chat.type!="private":
        return
    lang=await vip_features.lang_for(db_query,u.effective_user.id)
    await u.effective_message.reply_text(
        vip_features.tr(lang,"⚡ Advanced Features","⚡ एडवांस सुविधाएँ"),
        reply_markup=advanced_menu(lang))


async def features_page(u,c):
    if u.effective_chat.type!="private":
        return
    keys=[
        [InlineKeyboardButton("📋 All Commands",callback_data="commands")],
        [InlineKeyboardButton("⚡ Advanced Features",callback_data="advanced")],
        [InlineKeyboardButton("💎 Premium",callback_data="plans"),InlineKeyboardButton("♻️ Verify",callback_data="verify")],
    ]
    if getattr(u,"effective_user",None) and is_admin(u.effective_user.id):
        keys.append([InlineKeyboardButton("⚙️ Admin Panel",callback_data="adm:refresh")])
    keys.append([InlineKeyboardButton("🏠 Back",callback_data="home")])
    await u.effective_message.reply_text(help_catalog.features_text(),reply_markup=InlineKeyboardMarkup(keys))


async def commands_page(u,c):
    if not u.effective_user or not u.effective_chat:
        return
    m=u.effective_message
    if u.effective_chat.type!="private":
        await m.reply_text("Open the private bot to see the command list.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Open Bot",url=f"https://t.me/{c.bot.username}")]]))
        return
    for page in help_catalog.command_pages(help_catalog.MEMBER_SECTIONS,"📋 MEMBER COMMANDS"):
        await m.reply_text(page,reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⚙️ Features",callback_data="features")]]))
    if is_admin(u.effective_user.id):
        note="Button settings: /admin → Extra Features (Anti Spam, Custom Caption, Free Trial, Refer & Earn), Bot Management (welcome text/notices, database alerts, custom broadcast). Group filter commands must be used in the group."
        for page in help_catalog.command_pages(help_catalog.admin_sections(u.effective_user.id==ADMIN),"🛠 ADMIN COMMANDS",note):
            await m.reply_text(page,reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⚙️ Admin Panel",callback_data="adm:refresh")]]))


async def about_page(u,c):
    if u.effective_chat.type!="private":
        return
    await u.effective_message.reply_text(
        f"ℹ️ JK • ABOUT\n\nBot: @{c.bot.username}\n"
        "Auto-filter and authorized media catalogue.\n"
        "Secure verification, membership and channel indexing.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⚙️ Features",callback_data="features"),InlineKeyboardButton("🏠 Back",callback_data="home")]]))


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


def verification_buttons(movie_id=None,batch_key=None):
    suffix=f":{movie_id}" if movie_id else ""
    verify_data=f"verifybatch:{batch_key}" if batch_key else "verify"+suffix
    help_data=f"verifybatchhelp:{batch_key}" if batch_key else "verifyhelp"+suffix
    return [
        [InlineKeyboardButton("♻️ Verify Now",callback_data=verify_data)],
        [InlineKeyboardButton("❓ How to Verify",callback_data=help_data)],
        [InlineKeyboardButton("💎 Get Premium",callback_data="plans")],
        [InlineKeyboardButton(f"🎁 Free Trial • {extras.TRIAL_MINUTES} min",callback_data="extra:trial")],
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
    try:
        rows=await db_query("SELECT file_id FROM verification_tutorial WHERE id=1")
        video=rows[0][0] if rows else os.getenv("VERIFY_VIDEO_ID","").strip()
        if video:
            await m.reply_video(video=video,caption=caption,reply_markup=markup,supports_streaming=True)
            return
    except Exception:
        logging.warning("Verification tutorial unavailable")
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


async def verification_link(u,c,movie_id=None,batch_key=None):
    uid=u.effective_user.id
    m=u.effective_message
    if u.effective_chat.type!="private":
        await m.reply_text("Please open the bot in private chat.")
        return
    policy=(await asyncio.to_thread(verification_policy))
    is_premium=(await asyncio.to_thread(active, uid))
    stage=(await asyncio.to_thread(next_verification, uid,policy)) if not is_premium else 0
    if not stage:
        if batch_key:
            state=get_batch_state(c,batch_key)
            if state and state.get("batch_busy"):
                await m.reply_text("Verification is not required. Tap Get All Files to continue.",reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("♻️ Get All Files",callback_data=f"batchget:{batch_key}")]]))
            else:
                await deliver_batch(u,c,batch_key)
        elif movie_id:
            await deliver_file(u,c,movie_id)
        else:
            await m.reply_text((await asyncio.to_thread(current_verification_message, uid,policy[0],is_premium)))
        return
    api=os.getenv("SOFTURL_API","").strip()
    if not api:
        c.bot_data["verify_last_result"]="SOFTURL_API missing"
        await m.reply_text("Verification temporarily unavailable. Contact admin or choose Premium.",reply_markup=InlineKeyboardMarkup(verification_buttons(movie_id,batch_key)))
        return
    token=secrets.token_urlsafe(24)
    digest=hashlib.sha256(token.encode()).hexdigest()
    now=int(time.time())
    destination=f"https://t.me/{c.bot.username}?start=verify_{token}"
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response=await client.get("https://softurl.in/api",params={"api":api,"url":destination})
            response.raise_for_status()
            data=response.json()
        link=data.get("shortenedUrl","")
        parsed=urlparse(link)
        if str(data.get("status","")).casefold()!="success" or parsed.scheme!="https" or parsed.netloc.lower() not in ("softurl.in","www.softurl.in") or not parsed.path.strip("/"):
            raise ValueError("Unexpected shortlink response")
        c.bot_data["verify_last_result"]="Link created successfully"
    except httpx.HTTPStatusError as exc:
        c.bot_data["verify_last_result"]=f"SoftURL HTTP {exc.response.status_code}"
        await m.reply_text("Verification link unavailable. Try again or use Premium.",reply_markup=InlineKeyboardMarkup(verification_buttons(movie_id,batch_key)))
        return
    except Exception as exc:
        # Never include the API key, response body or URL in diagnostics.
        c.bot_data["verify_last_result"]="Shortlink error: "+type(exc).__name__
        await m.reply_text("Verification link unavailable. Try again or use Premium.",reply_markup=InlineKeyboardMarkup(verification_buttons(movie_id,batch_key)))
        return
    # Retain a single outstanding token per user, limited to 30 minutes.
    (await db_query("DELETE FROM verification_tokens WHERE expiry<=%s OR uid=%s",(now,uid)))
    (await db_query("INSERT INTO verification_tokens(digest,uid,expiry,stage,movie_id,batch_key) VALUES (%s,%s,%s,%s,%s,%s)",(digest,uid,now+1800,stage,movie_id,batch_key)))
    keys=verification_buttons(movie_id,batch_key)
    keys[0]=[InlineKeyboardButton("♻️ Verify Now",url=link)]
    await m.reply_text(
        "🔐 Verification • One step\n\n"
        f"Free access: complete verification to unlock eligible files for up to {policy[1]} hours.\n"
        "फाइल पाने के लिए Verify करें, Premium लें या Free Trial आज़माएँ।\n\n"
        f"🎁 Eligible members can try {extras.TRIAL_MINUTES} minutes of VIP once.\n"
        "💎 Premium members skip verification.\n"
        "Never enter passwords or install unknown apps on the external site.",
        reply_markup=InlineKeyboardMarkup(keys))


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
    await log_member_event(c,u.effective_user,"verify",now,expiry=expiry)
    message="✅ Verification successful! "
    message+="Tap Get All Files to continue." if batch_key else "Tap Get File to continue." if movie_id else "Search for your file."
    await m.reply_text(message,reply_markup=InlineKeyboardMarkup(keys))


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
            "✅ Group auto-filter ON. Type a title directly; receive matching files in private chat." if enabled else
            "Group auto-filter is OFF. Ask a group administrator if you want to enable it.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Open Bot",url=f"https://t.me/{c.bot.username}")]]))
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
        f'<b>👑 Jai Shree Krishna, <a href="tg://user?id={uid}">{name}</a>{" 💎" if is_premium else ""}!</b>\n'
        f'✨ {greeting}\n\n'
        '<b>🎬 𝐕𝐈𝐏 𝐂𝐈𝐍𝐄𝐌𝐀 𝐂𝐋𝐔𝐁</b>\n\n'
        +vip_features.tr(lang,"🔎 Send a Movie or Series name.","🔎 फ़िल्म या सीरीज़ का नाम भेजें।")+"\n"
        +vip_features.tr(lang,"⚡ Stream • Download eligible files.","⚡ उपलब्ध फ़ाइलें देखें और डाउनलोड करें।")+"\n"
        +vip_features.tr(lang,"💎 VIP • Skip verification.","💎 VIP • बिना वेरिफिकेशन।")+"\n"
        +vip_features.tr(lang,"👥 Add the bot to your group.","👥 बॉट को अपने ग्रुप में जोड़ें।")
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
        photo=os.getenv("WELCOME_PHOTO_ID","").strip()
        if photo:
            try:
                await u.effective_message.reply_photo(photo,caption=caption,parse_mode="HTML",reply_markup=home(c.bot.username,lang),**media_spoilers.send_kwargs(c,"photo"))
                return
            except Exception:
                logging.warning("Welcome photo unavailable")
        await u.effective_message.reply_text(caption,parse_mode="HTML",reply_markup=home(c.bot.username,lang))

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
        cached=_uncached_search_result(mode,name,page,selections,strict,suggest)
        if generation is not None:
            SEARCH_CACHE.save(key,generation,cached)
    links_mode=sql("SELECT result_links FROM search_preferences WHERE id=1")[0][0]
    return (*cached,links_mode)


def _uncached_search_result(mode,name,page,selections,strict=False,suggest=True):
    import re
    where,args=build_where(mode,name,selections)
    if strict:
        where+=" AND file_id IS NOT NULL AND file_id<>'' AND kind IN ('video','document')"
    total=sql("SELECT COUNT(*) FROM catalogue WHERE "+where,args)[0][0]
    terms=re.findall(r"[^\W_]+",name.casefold())[:12]
    corrected=""
    suggestions=[]
    # Do not suggest a different title simply because a selected filter has no matches.
    if suggest and not strict and not total and all(v=="all" for v in selections.values()) and terms and len("".join(terms))>=3:
        from difflib import SequenceMatcher
        candidates=sql("SELECT DISTINCT name FROM catalogue WHERE (%s='all' OR access=%s) AND name IS NOT NULL ORDER BY name LIMIT 5000",(mode,mode))
        query=" ".join(terms)
        scores={}
        seen=set()
        for (candidate,) in candidates:
            words=re.findall(r"[^\W_]+",candidate.casefold())
            for offset in range(min(5,len(words))):
                for length in range(max(1,len(terms)-1),len(terms)+2):
                    phrase=" ".join(words[offset:offset+length])
                    if not phrase or phrase in seen:
                        continue
                    seen.add(phrase)
                    matchers=(SequenceMatcher(None,query,phrase,autojunk=False),
                              SequenceMatcher(None,query.replace(" ",""),phrase.replace(" ",""),autojunk=False))
                    score=max((matcher.ratio() for matcher in matchers if matcher.quick_ratio()>=0.65),default=0)
                    if score>=0.65:
                        scores[phrase]=max(score,scores.get(phrase,0))
        ranked=sorted(scores,key=lambda p:(-scores[p],p))
        suggestions=ranked[:3]
        if ranked and scores[ranked[0]]>=(0.86 if suggest=="group" else 0.75) and (len(ranked)==1 or scores[ranked[0]]-scores[ranked[1]]>=(0.10 if suggest=="group" else 0.06)):
            fixed_where,fixed_args=build_where(mode,ranked[0],selections)
            fixed_total=sql("SELECT COUNT(*) FROM catalogue WHERE "+fixed_where,fixed_args)[0][0]
            if fixed_total:
                corrected=ranked[0]
                where,args,total=fixed_where,fixed_args,fixed_total
    pages=max(1,(total+PAGE_SIZE-1)//PAGE_SIZE)
    page=max(0,min(page,pages-1))
    rows=sql("SELECT id,name,file_size FROM catalogue WHERE "+where+" ORDER BY id DESC LIMIT %s OFFSET %s",args+[PAGE_SIZE,page*PAGE_SIZE])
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


async def listing(m,c,mode="all",name="",page=0,edit=False,quality="all",language="all",season="all",episode="all",year="all",strict=False,quiet=False,requester=None,smart=False):
    from html import escape
    selections=dict(quality=quality,language=language,season=season,episode=episode,year=year)
    name=name.strip()[:150]
    total,pages,page,rows,corrected,suggestions,links_mode=await asyncio.to_thread(search_result_data,mode,name,page,selections,strict,"group" if quiet and smart else not quiet)
    if quiet and not rows:
        return False
    if name and not edit:
        try: await vip_features.record_search(db_query)
        except Exception: logging.warning("Search counter unavailable")
    group=m.chat.type in ("group","supergroup")
    requester=requester if group else None
    key=secrets.token_hex(6)
    states=c.user_data.setdefault("search_pages",{})
    state=dict(mode=mode,name=corrected or name,selections=selections,page=page,pages=pages,chat=m.chat_id,ids=[r[0] for r in rows],created=int(time.time()),strict=strict,requester=requester)
    states[key]=state
    while len(states)>30:
        states.pop(next(iter(states)))
    def filter_button(kind,label):
        field,_,_=FILTERS[kind]
        chosen=selections[field]
        if chosen!="all":
            label+=" • "+(f"S{int(chosen):02d}" if kind=="sn" else f"E{int(chosen):02d}" if kind=="ep" else filter_label(kind,chosen))
        return InlineKeyboardButton(label,callback_data=f"fm:{key}:{kind}:0")

    keys=[
        [filter_button("lg","🎭 ᴄʜᴏᴏsᴇ ʟᴀɴɢᴜᴀɢᴇ")],
        [filter_button("ql","✨ ǫᴜᴀʟɪᴛʏ"),filter_button("yr","📅 ʏᴇᴀʀ")],
        [filter_button("sn","🍿 sᴇᴀsᴏɴ"),filter_button("ep","🎬 ᴇᴘɪsᴏᴅᴇ")],
    ]
    if rows:
        keys.append([InlineKeyboardButton("♻️ sᴇɴᴅ ᴀʟʟ",url=f"https://t.me/{c.bot.username}?start=batch_{key}")])
    if group:
        # Display the searched (or corrected) title; do not invent external metadata.
        title=escape((corrected or name or (mode.title()+" files")).upper()[:150])
        header=f"🎬 <b>Movie / Series:</b> {title}"
        mention=requester_line(requester)
        text=header+("\n"+mention if mention else "")+f"\n📁 <b>Files found:</b> {total}"
    else:
        text=f"<b>📂 Results for {escape(name or mode.title())}</b>\n\n<b>Files found:</b> {total}"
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
                keys.append([InlineKeyboardButton("📁 "+label[:90],url=url)])
        if links:
            text+="\n\n"+"\n\n".join(links)
    else:
        text+="\n\nNo matching files. Change a filter or search again."
    nav=[]
    if page>0:
        nav.append(InlineKeyboardButton("⪻ ʙᴀᴄᴋ",callback_data=f"pg:{key}:{page-1}"))
    nav.append(InlineKeyboardButton(f"JUMP PAGE {page+1}/{pages}",callback_data=f"jump:{key}:0" if pages>1 else "noop"))
    if page+1<pages:
        nav.append(InlineKeyboardButton("ɴᴇxᴛ ⪼",callback_data=f"pg:{key}:{page+1}"))
    keys.append(nav)
    if m.chat.type!="private":
        keys.append([InlineKeyboardButton("Open Bot",url=f"https://t.me/{c.bot.username}")])
    if corrected:
        text+="\n\n✨ Smart correction: "+escape(corrected[:150])
    elif not rows and suggestions:
        text+="\n\nDid you mean?"
        for suggestion in suggestions:
            sid=secrets.token_hex(6)
            states[sid]=dict(state,name=suggestion,page=0,ids=[])
            keys.append([InlineKeyboardButton(suggestion[:80],callback_data=f"pg:{sid}:0")])
    if any(v!="all" for v in selections.values()):
        keys.append([InlineKeyboardButton("Reset Filters",callback_data=f"reset:{key}")])
    if edit:
        await m.edit_text(text,parse_mode="HTML",disable_web_page_preview=True,reply_markup=InlineKeyboardMarkup(keys))
    else:
        sent=await m.reply_text(text,parse_mode="HTML",disable_web_page_preview=True,reply_markup=InlineKeyboardMarkup(keys))
        if group:
            await chat_cleanup.queue_group_search(db_query,m,sent,CLEANUP_EXCLUDED)
        user=getattr(m,"from_user",None)
        if user and not getattr(user,"is_bot",False) and not getattr(m,"sender_chat",None):
            event=("found" if rows else "missing") if name else "search"
            vip_reactions.schedule(c,m,event,getattr(user,"id",None),db_query)
    return True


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
                                    callback_data=f"pg:{key}:{page-1}")
    def enter(value,label):
        return InlineKeyboardButton(label,callback_data=f"jump:{key}:{value}" if 0<=value<=pages and value!=number else "noop")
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
        keys.append([go(number,f"✅ Go to page {number}") if number else InlineKeyboardButton("Enter a page number",callback_data="noop")])
    keys.append([go(current,"⪻ Back to Results")])
    await m.edit_text(text,parse_mode="HTML",reply_markup=InlineKeyboardMarkup(keys))


async def search_callback(u,c,d):
    q=u.callback_query
    parts=d.split(":")
    action,key=parts[:2]
    state=c.user_data.get("search_pages",{}).get(key)
    if not state or state["chat"]!=q.message.chat_id or int(time.time())-state["created"]>3600:
        await q.message.reply_text("Search expired or belongs to another user. Please search again.")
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
        keys=[[InlineKeyboardButton(("✓ " if selected==v else "")+filter_label(kind,v),callback_data=f"apply:{key}:{kind}:{v}") for v in choices[i:i+width]] for i in range(0,len(choices),width)]
        if len(values)>12:
            nav=[]
            if page:
                nav.append(InlineKeyboardButton("⪻",callback_data=f"fm:{key}:{kind}:{page-1}"))
            nav.append(InlineKeyboardButton(f"{page+1}/{(len(values)+11)//12}",callback_data="noop"))
            if (page+1)*12<len(values):
                nav.append(InlineKeyboardButton("⪼",callback_data=f"fm:{key}:{kind}:{page+1}"))
            keys.append(nav)
        keys.append([InlineKeyboardButton("⪻ ʙᴀᴄᴋ ᴛᴏ ᴍᴀɪɴ ᴘᴀɢᴇ",callback_data=f"pg:{key}:{state['page']}")])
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
            await q.message.reply_text("Receive all files from this page in private chat.",reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("♻️ Send All",url=f"https://t.me/{c.bot.username}?start=batch_{key}")]]))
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


def get_batch_state(c,key):
    import re
    if not re.fullmatch(r"[a-f0-9]{12}",key or ""):
        return None
    state=c.user_data.get("search_pages",{}).get(key)
    if not state or int(time.time())-state["created"]>3600 or not state.get("ids"):
        return None
    return state


async def deliver_batch(u,c,key):
    if u.effective_chat.type!="private":
        return
    m=u.effective_message
    state=get_batch_state(c,key)
    if not state:
        await m.reply_text("This search expired or belongs to another user. Search again.")
        return
    # A group result belongs to its original searcher; do not revive disabled group searches.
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
        if not get_batch_state(ctx,batch_key) and state:
            data.setdefault("search_pages",{})[batch_key]=state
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
        state=get_batch_state(c,batch_key) if batch_key and getattr(c,"user_data",None) is not None else None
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
    q=u.callback_query
    await q.answer()
    uid=u.effective_user.id
    d=q.data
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
        await member_plus.route(u,c,db_query,admin_ids(),d)
        return
    if d.startswith("vf:"):
        reset_support(c)
        await vip_features.route(u,c,db_query,d,STARS_PLANS,owner=is_admin(uid))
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
                sql("WITH switched AS (UPDATE delete_settings SET enabled=NOT (enabled OR group_search_enabled),group_search_enabled=NOT (enabled OR group_search_enabled) WHERE id=1 RETURNING enabled) DELETE FROM pending_deletes WHERE EXISTS (SELECT 1 FROM switched WHERE NOT enabled)")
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
        if get_batch_state(c,key):
            await verification_link(u,c,batch_key=key)
        else:
            await q.message.reply_text("Search expired. Please search again.")
    elif d.startswith("verifybatchhelp:"):
        key=d.split(":",1)[1]
        if q.message.chat.type=="private" and get_batch_state(c,key):
            await verification_help(u,c,batch_key=key)
    elif d.startswith("batchget:"):
        await deliver_batch(u,c,d.split(":",1)[1])
    elif d=="home":
        await start(u,c)
    elif d=="features":
        await features_page(u,c)
    elif d=="advanced":
        await advanced_page(u,c)
    elif d=="commands":
        await commands_page(u,c)
    elif d=="about":
        await about_page(u,c)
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
            rows=sql("WITH approved AS (UPDATE payment_requests SET status='approved' WHERE id=%s AND status='pending' RETURNING uid,days,plan,price), grant_vip AS (INSERT INTO members(id,expiry) SELECT uid,%s+days*86400::bigint FROM approved ON CONFLICT(id) DO UPDATE SET expiry=GREATEST(members.expiry,%s)+(EXCLUDED.expiry-%s) RETURNING id,expiry) SELECT g.id,g.expiry,a.days,a.plan,a.price FROM grant_vip g JOIN approved a ON a.uid=g.id",(int(rid),now,now,now))
        else:
            rows=sql("UPDATE payment_requests SET status='rejected' WHERE id=%s AND status='pending' RETURNING uid",(int(rid),))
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
            await q.message.reply_text("No trending files yet.",reply_markup=home(c.bot.username))
        else:
            await q.message.reply_text("Trending files • last 7 days",reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(n[:65]+f" ({count})",callback_data=f"movie:{i}")] for i,n,count in rows]+[[InlineKeyboardButton("Home",callback_data="home")]]))
    elif d=="requestmovie":
        await member_plus.route(u,c,db_query,admin_ids(),"mp:requestnew")
    elif d.startswith("browser:"):
        parts=d.split(":")
        if len(parts)==3 and parts[1] in ("watch","download") and parts[2].isascii() and parts[2].isdecimal() and len(parts[2])<=18 and int(parts[2])>0:
            await browser_request(u,c,int(parts[2]),parts[1])
    elif d.startswith("audioinfo:"):
        value=d.split(":",1)[1]
        if value.isascii() and value.isdecimal() and 0<int(value)<=9223372036854775807:
            await audio_info_request(u,c,int(value))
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
    keys=await browser_buttons(c,uid,movie_id,name,fid,kind,size,protected,enabled,minutes)
    if not keys and media_stream.video_candidate(name,kind):
        # Always render recognizable video actions. Protected media gets locked
        # callback controls (never URLs); browser_request rechecks current settings.
        keys=[[InlineKeyboardButton("🔒 Streaming" if protected else "▶️ Streaming",callback_data=f"browser:watch:{movie_id}"),
               InlineKeyboardButton("🔒 Download" if protected else "⬇️ Download",callback_data=f"browser:download:{movie_id}")]]
    if media_stream.video_candidate(name,kind):
        keys.append([InlineKeyboardButton("🎧 Audio Info" if is_premium else "🔒 Audio Info • VIP",callback_data=f"audioinfo:{movie_id}",style="primary")])
    keys.append(vip_features.delivery_keys(movie_id))
    keys.append(member_plus.file_buttons(movie_id,name))
    if media_stream.video_candidate(name,kind):
        trailer=extras.trailer_url(name)
        if trailer:
            keys.append([InlineKeyboardButton("🎞️ Find official trailer",url=trailer)])
    keys.append([InlineKeyboardButton("💎 Premium",callback_data="plans"),
                 InlineKeyboardButton("💬 Support",callback_data="support")])
    return keys


async def browser_request(u,c,movie_id,action):
    if u.effective_chat.type!="private" or not u.effective_user:
        return
    uid=u.effective_user.id
    m=u.effective_message
    if not await subscription_ok(u,c,movie_id):
        return
    if not await asyncio.to_thread(active,uid) and (await asyncio.to_thread(verification_settings))[0] and not await asyncio.to_thread(verified,uid):
        await verification_link(u,c,movie_id)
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


async def audio_info_request(u,c,movie_id):
    if not u.effective_user or u.effective_chat.type!="private":
        return
    uid=u.effective_user.id
    m=u.effective_message
    if not await asyncio.to_thread(active,uid):
        await m.reply_text("💎 Audio Info is available only to active Premium members.",reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("💎 Get VIP",callback_data="plans")]]))
        return
    if not await subscription_ok(u,c,movie_id):
        return
    rows=await db_query("SELECT name,file_id,kind,file_size,unique_file_id FROM catalogue WHERE id=%s",(movie_id,))
    if not rows or not rows[0][1] or not media_stream.video_candidate(rows[0][0],rows[0][2]):
        await m.reply_text("Audio Info unavailable for this file.")
        return
    row=rows[0]
    name,fid,kind=row[:3]
    delivered=matching_delivery(u,row)
    if delivered is None:
        await m.reply_text("Request this file again and tap Audio Info below its delivery.")
        return
    # Successful delivery is the most reliable source for large file sizes.
    size=getattr(delivered,"file_size",None)
    if not isinstance(size,int) or size<=0:
        size=await recover_callback_size(u,movie_id,row)
    if not size:
        await m.reply_text(audio_info.fallback_info(name,"File size unavailable. Request a new delivery."),protect_content=True)
        return
    service=c.bot_data.get("audio_info_service")
    if not service or not service.available:
        reason="Actual metadata service unavailable."
        if is_admin(uid):
            reason+=" "+unavailable_media_message(uid,"Audio Info",require_web=False)
        await m.reply_text(audio_info.fallback_info(name,reason),protect_content=True)
        return
    cached=service.cached(fid,size)
    if cached is not None:
        await m.reply_text(audio_info.format_info(cached),protect_content=True)
        return
    if service.busy:
        await m.reply_text(audio_info.fallback_info(name,"Another audio check is running. Try again shortly."),protect_content=True)
        return
    service.busy=True
    try:
        progress=await m.reply_text(audio_info.filename_info(name)+"\n\n⏳ Checking actual audio and subtitle tracks (up to 30 seconds)…",protect_content=True)
        c.application.create_task(audio_info_worker(u,c,movie_id,(name,fid,kind,size),service,delivered,progress),update=u)
    except BaseException:
        service.busy=False
        raise


async def audio_info_result(m,progress,text):
    # Replace the progress message so the final result is easy to find.
    # If the message was removed or cannot be edited, send a separate result.
    if progress is not None:
        try:
            await progress.edit_text(text)
            return
        except Exception:
            logging.debug("Audio Info status edit unavailable")
    await m.reply_text(text,protect_content=True)


async def audio_info_worker(u,c,movie_id,media,service,delivered,progress=None):
    uid=u.effective_user.id
    m=u.effective_message
    name,fid,kind,size=media
    try:
        try:
            info=await service.inspect(name,fid,kind,size,fresh_id=getattr(delivered,"file_id",None),
                delivery_ref=(uid,getattr(m,"message_id",None),getattr(delivered,"file_unique_id",None)))
            result=audio_info.format_info(info)
        except Exception as exc:
            error_kind=type(exc.__cause__ or exc).__name__
            logging.warning("Audio metadata inspection unavailable (%s)",error_kind,extra={"safe_error_kind":error_kind})
            result=audio_info.fallback_info(name)
            if is_admin(uid):
                result+="\nDiagnostic: "+error_kind
        # Recheck access after reading, including on the fallback path.
        gate=await db_query("SELECT EXISTS(SELECT 1 FROM members WHERE id=%s AND expiry>%s),EXISTS(SELECT 1 FROM banned_users WHERE uid=%s),maintenance FROM bot_preferences WHERE id=1",(uid,int(time.time()),uid))
        current=await db_query("SELECT file_id FROM catalogue WHERE id=%s",(movie_id,))
        if (not gate or not gate[0][0] or (not is_admin(uid) and (gate[0][1] or gate[0][2])) or not current or current[0][0]!=fid):
            await audio_info_result(m,progress,"Audio Info cancelled: access changed.")
            return
        if not await subscription_ok(u,c,movie_id):
            await audio_info_result(m,progress,"Audio Info cancelled: complete the membership check and try again.")
            return
        await audio_info_result(m,progress,result)
    except asyncio.CancelledError:
        raise
    except Exception:
        logging.warning("Audio Info response unavailable")
        await audio_info_result(m,progress,"Audio Info could not be completed. Please try again.")
    finally:
        service.busy=False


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
    is_premium=await asyncio.to_thread(active,uid)
    if not is_premium and (await asyncio.to_thread(verification_settings))[0] and not (await asyncio.to_thread(verified, uid)):
        if batch_key:
            await verification_link(u,c,movie_id,batch_key=batch_key)
        else:
            await verification_link(u,c,movie_id)
        return
    if fid:
        send={"video":u.effective_message.reply_video,"document":u.effective_message.reply_document,"photo":u.effective_message.reply_photo}.get(kind)
        if send:
            async with file_delivery_notice(u.effective_message,uid):
                enabled,minutes=(await db_query("SELECT enabled,minutes FROM delete_settings WHERE id=1"))[0]
                caption="📂 JK • FILE DELIVERY\n\n"+extras.utf16_limit(n or "Untitled",650)+"\n\n"+("💎 Premium Access" if is_premium else "📁 Catalogue File")
                if enabled and not is_premium:
                    caption+=f"\n⚠️ This message will be deleted after {minutes} minutes."
                protected=(await db_query("SELECT protect FROM search_preferences WHERE id=1"))[0][0]
                keys=await file_action_keys(c,uid,movie_id,n,fid,kind,file_size,protected,enabled,minutes,is_premium)
                if not is_premium and media_stream.video_candidate(n,kind):
                    caption+=("\n🔒 Browser access disabled by file protection." if protected else "\n🔗 Copy browser links before chat auto-delete. Permanent sharing is controlled by the admin.")
                caption=extras.add_caption(caption,c)
                sent=await send(fid,caption=caption,protect_content=protected,reply_markup=InlineKeyboardMarkup(keys),**media_spoilers.send_kwargs(c,kind))
            if not batch_key:
                vip_reactions.for_update(u,c,"delivery",db_query,is_premium,confirmation=sent)
            if media_stream.video_candidate(n,kind) and not media_stream.eligible(n,kind,file_size):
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
            try: await vip_features.record_delivery(db_query,uid,movie_id)
            except Exception: logging.warning("File history unavailable")
            if not is_admin(uid):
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
    # Unconfigured groups (including groups that already had the bot) are ON.
    # An explicit OFF setting is persistent across updates and re-joins.
    rows=sql("SELECT COALESCE((SELECT enabled FROM filter_groups WHERE id=%s),TRUE) "
             "AND NOT EXISTS(SELECT 1 FROM index_channels WHERE id=%s)",(chat_id,chat_id))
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
        text=("👑 <b>𝐉𝐊 • 𝐕𝐈𝐏 𝐖𝐄𝐋𝐂𝐎𝐌𝐄</b>\n\n"
              "✨ Jai Shree Krishna, "+", ".join(names[i:i+10])+"!\n"
              f"🎉 Welcome to <b>{group_title}</b>.\n\n"
              "🎬 Send a movie or series name to search.\n"
              "💎 Open the bot for VIP and more features.")
        try:
            await c.bot.send_message(chat.id,text,parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("💎 OPEN JK VIP BOT",url=f"https://t.me/{c.bot.username}?start=start",style="success")]]))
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
    except Exception:
        logging.warning("Group join notice could not be deleted")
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
        await c.bot.send_message(chat_id,"✅ Auto-filter ON • Type a title directly to search. "
            "Open matching results to receive files privately. No enable command needed.\n"
            "If plain text is not detected, a group admin can make the bot admin, or the bot owner can disable Group Privacy in BotFather. "
            "Group admins can use /groupfilteroff to stop filtering.")
    except Exception:
        logging.warning("Group auto-filter welcome could not be delivered")


async def group_settings(u,c):
    m=u.effective_message
    chat=u.effective_chat
    uid=getattr(u.effective_user,"id",None)
    if chat.type not in ("group","supergroup"):
        if is_admin(uid):
            await m.reply_text("Use this command in your group. New groups are already enabled automatically.")
        raise ApplicationHandlerStop
    if not uid or getattr(m,"sender_chat",None):
        raise ApplicationHandlerStop
    # A group member can search but only that group's administrator can
    # change its settings. This command never grants global bot admin rights.
    try:
        member=await c.bot.get_chat_member(chat.id,uid)
    except Exception:
        await m.reply_text("Could not verify group administrator permissions.")
        raise ApplicationHandlerStop
    if member.status not in ("administrator","creator"):
        await m.reply_text("Only this group's administrators can change its filter setting.")
        raise ApplicationHandlerStop
    if chat.id in CLEANUP_EXCLUDED or await db_query("SELECT 1 FROM index_channels WHERE id=%s",(chat.id,)):
        await m.reply_text("Filtering cannot be enabled in a database, log or storage chat.")
        raise ApplicationHandlerStop
    enabled=m.text.split()[0].split("@")[0].lower()=="/groupfilteron"
    await db_query("INSERT INTO filter_groups(id,enabled,delete_members) VALUES (%s,%s,FALSE) "
                   "ON CONFLICT(id) DO UPDATE SET enabled=EXCLUDED.enabled",(chat.id,enabled))
    if not enabled:
        await db_query("DELETE FROM pending_deletes WHERE chat=%s",(chat.id,))
    await m.reply_text("✅ Group auto-filter ON. Send a title directly." if enabled else "Group auto-filter and scheduled group cleanup OFF.")
    raise ApplicationHandlerStop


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
    # Fuzzy lookup is opt-in per group; require a short title-like query and
    # high-confidence unambiguous matches, then keep unmatched chatter silent.
    smart=group_guard.smart_enabled(c,u.effective_chat.id) and 4<=len(name)<=50 and len(name.split())<=4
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
    await u.effective_message.reply_text(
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
    await u.effective_message.reply_text(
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
    keys.append([InlineKeyboardButton("💬 Contact Support",callback_data="support")])
    await u.effective_message.reply_text(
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
    await u.effective_message.reply_text(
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
        await u.effective_message.reply_text(
            "🧾 𝐉𝐊 • 𝐏𝐀𝐘𝐌𝐄𝐍𝐓 𝐑𝐄𝐕𝐈𝐄𝐖\n━━━━━━━━━━━━━━━━\n"
            "✅ Already paid?\n"
            "🔢 Send your actual 12-digit UTR if you already selected a plan.\n"
            "💬 For an older receipt without a selected plan, contact Payment Support.\n"
            "🕒 VIP activates after admin approval.",
            reply_markup=InlineKeyboardMarkup(keys))
        return
    keys=[[InlineKeyboardButton(f"{days} days • ₹{price}",callback_data=f"utrplan:{plan}")] for plan,price,days in sql("SELECT name,price,days FROM plans ORDER BY days")]
    keys.append([InlineKeyboardButton("⭐ Buy Premium with Stars",callback_data="plans")])
    await u.effective_message.reply_text("🧾 𝐉𝐊 • 𝐏𝐑𝐄𝐕𝐈𝐎𝐔𝐒 𝐏𝐀𝐘𝐌𝐄𝐍𝐓\n━━━━━━━━━━━━━━━━\n💳 Already paid via BharatPe?\n1. Select your previously paid plan.\n2. Send the actual 12-digit UTR.\n3. Wait for admin approval.\n\nThis menu reviews existing payments, not a new purchase.",reply_markup=InlineKeyboardMarkup(keys))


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
    await u.effective_message.reply_text(
        "💬 SUPPORT • NEW TICKET\n\nType your question below. It will be sent privately to the bot administrator. "
        "You will receive a ticket number after successful delivery. The admin can reply here.\n\n"
        "📝 Example: Hello Admin, mera verification link open nahi ho raha hai. Please help.\n"
        "Follow-up mein purana ticket number likhein.\n\nDo not send passwords, OTPs or card details.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✖ Cancel",callback_data="supportcancel")]]))


async def support_cancel(u,c):
    if not support_private(u):
        return
    reset_support(c)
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
    await u.effective_message.reply_text(
        f"💎 {tool} is available only to active Premium members.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("💎 Buy Premium",callback_data="plans")]]))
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
    await u.effective_message.reply_text(
        f"✍️ STYLISH FONT GENERATOR\n\nSend your name or text (up to {MAX_FONT_TEXT} characters).\nFor example: Jaynath VIP\nUse /fontcancel to go back.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Cancel",callback_data="fontcancel")]]))


async def font_cancel(u,c):
    if u.effective_chat.type!="private":
        return
    c.user_data.pop("font_until",None)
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
    await u.effective_message.reply_text(
        "🔊 TEXT TO VOICE\n\nChoose your voice language.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🇮🇳 Hindi",callback_data="voicelang:hi"),InlineKeyboardButton("🇬🇧 English",callback_data="voicelang:en")],
            [InlineKeyboardButton("Cancel",callback_data="voicecancel")]]))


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
    await u.effective_message.reply_text(
        f"🔊 {VOICE_LANGUAGES[language]} voice\n\nSend your text (up to {MAX_VOICE_TEXT} characters).\nExample: {'नमस्ते दोस्तों' if language=='hi' else 'Welcome to VIP Cinema'}.\nUse /voicecancel to close.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Cancel",callback_data="voicecancel")]]))


async def voice_cancel(u,c):
    if u.effective_chat.type!="private":
        return
    c.user_data.pop("voice_until",None)
    c.user_data.pop("voice_lang",None)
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
    old=sql("SELECT channel,next_id,last_id FROM index_checkpoint WHERE id=1 AND next_id<=last_id")
    warning="\nThis will replace the unfinished checkpoint, not any saved files." if old else ""
    mode="MTProto • fast scan (100 messages per batch)" if transport=="mtproto" else "Bot API • no API_ID/API_HASH required. Temporary silent forwards appear in your private admin chat and are deleted after reading. Slower than MTProto."
    await m.reply_text(
        f"Index this channel?\n\nChannel: {chat.title or chat.id}\nLast message ID: {last}\n"
        f"Skip: {first-1}\nMessages to check: {last-first+1}{warning}\nMode: {mode}\n\nConfirm you have permission to distribute these files.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ YES",callback_data=f"ixconfirm:{nonce}")],
                                          [InlineKeyboardButton("❌ CLOSE",callback_data=f"ixclose:{nonce}")]]))


async def index_command(u,c):
    reset_support(c)
    m=u.effective_message
    if not is_admin(u.effective_user.id) or m.chat.type!="private":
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
    if c.bot_data.get("index_running"):
        return False
    transport=transport or preferred_index_transport()
    job=secrets.token_hex(8)
    # Save the checkpoint before scheduling the background job.
    if register:
        sql(database_channels.REGISTER_SQL,(int(channel),title or channel))
    sql("INSERT INTO index_checkpoint(id,channel,next_id,last_id,resume_enabled,paused,job_key,transport) "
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
    if c.bot_data.get("index_running"):
        await m.reply_text("Index already running.")
        return
    rows=sql("SELECT channel,next_id,last_id,job_key,paused,transport FROM index_checkpoint WHERE id=1 AND next_id<=last_id")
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
        sql("UPDATE index_checkpoint SET resume_enabled=FALSE,paused=%s WHERE id=1 AND job_key=%s",(action=="pause",job))
        await q.message.reply_text(("Pausing" if action=="pause" else "Cancelling")+" indexing after the current batch.")
    elif action=="cancel":
        rows=sql("UPDATE index_checkpoint SET resume_enabled=FALSE,paused=FALSE WHERE id=1 AND job_key=%s AND paused RETURNING id",(job,))
        if rows:
            await q.edit_message_reply_markup(reply_markup=None)
            await q.message.reply_text("Index cancelled. Already saved files were kept.")


async def range_worker(c,first,last,channel,job,progress_message=None,transport=None):
    from history_index import history_worker
    recipient=getattr(progress_message,"chat_id",None)
    await history_worker(c,first,last,sql,channel,LOG_CHANNEL,INDEX_ACCESS,recipient if is_admin(recipient) else ADMIN,send_log,job,progress_message,transport)


async def database_page(m,c,page=0):
    rows,total,auto,files,page,pages=await database_channels.page(db_query,page)
    lines=["🗄️ DATABASE MANAGEMENT",f"Active channels: {total} | Catalogue files: {files}",
           "Auto Index: "+("ON" if auto else "OFF"),"",
           "Channel counts include tracked files; older untracked entries remain searchable."]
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
            rows=await database_channels.remove(db_query,cid)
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
    keys.append([InlineKeyboardButton("Auto Delete: "+("ON" if delete else "OFF")+" | Group Search: "+("10m" if group_delete else "OFF"),callback_data="adm:delete")])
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
    await m.reply_text(f"⚙️ ADMIN CONTROL PANEL\nUsers: {users[0]}\nNew users (24h): {users[1]}\nActive VIP: {members}\nCatalogue: {files}\nUse /commands for advanced controls. /logs for errors. /speed for response checks.",reply_markup=InlineKeyboardMarkup(keys))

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
                await m.reply_text(f"New private chat messages and other scheduled replies expire after {minutes} minutes when Auto Delete is ON. Group search and result pairs expire after 10 minutes.")
            else:
                sql("WITH switched AS (UPDATE delete_settings SET enabled=%s,group_search_enabled=%s WHERE id=1 RETURNING enabled) DELETE FROM pending_deletes WHERE EXISTS (SELECT 1 FROM switched WHERE NOT enabled)",(cmd=="/deleteon",cmd=="/deleteon"))
                await m.reply_text("Auto-delete ON. Group search and result pairs expire after 10 minutes." if cmd=="/deleteon" else "Auto-delete OFF. Pending chat deletions cancelled.")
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
                sql("UPDATE index_checkpoint SET resume_enabled=FALSE,paused=FALSE WHERE id=1")
                await m.reply_text("Index cancellation requested. Already saved files are kept.")
            elif cmd=="/indexpause":
                if not c.bot_data.get("index_running"):
                    await m.reply_text("No active index.")
                    return
                c.bot_data["index_stop"]=True
                sql("UPDATE index_checkpoint SET resume_enabled=FALSE,paused=TRUE WHERE id=1")
                await m.reply_text("Index will pause after the current batch.")
            return
        if cmd=="/logtest":
            await send_log(c,"Log channel test")
            await m.reply_text("Test attempted. Check your log channel.")
            return
        if cmd=="/indexstatus":
            count=sql("SELECT COUNT(*) FROM catalogue WHERE unique_file_id IS NOT NULL")[0][0]
            checkpoint=sql("SELECT channel,next_id,last_id,paused,resume_enabled,transport FROM index_checkpoint WHERE id=1")
            state=("none" if not checkpoint else f"Channel {checkpoint[0][0]}: {checkpoint[0][1]} / {checkpoint[0][2]} (paused={checkpoint[0][3]}, auto_resume={checkpoint[0][4]}, mode={checkpoint[0][5]})")
            configured=index_credentials_ready()
            await m.reply_text(f"Index channel configured: {bool(INDEX_CHANNEL)}\nMTProto credentials configured: {configured}\nNew index mode: {preferred_index_transport()}\nIndexed files: {count}\nCheckpoint: {state}\nRunning: {bool(c.bot_data.get('index_running'))}\nDefault access: {INDEX_ACCESS}")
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
            n,d,v=map(str.strip," ".join(a).split("|",2))
            if not n or v not in ("free","vip"):
                raise ValueError()
            i=sql("INSERT INTO catalogue(name,description,file_id,kind,access) VALUES (%s,%s,'','text',%s) RETURNING id",(n,d,v))[0][0]
            await m.reply_text(f"Movie added: {i}")
        elif cmd=="/deletemovie":
            sql("DELETE FROM catalogue WHERE id=%s",(int(a[0]),))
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
    status,media,kind=classify_message(m)
    if status!="supported":
        return []
    filename=media.file_name or ""
    caption=(m.caption or "").strip()
    name=filename or (caption.splitlines()[0] if caption else "")
    if not name or not media.file_unique_id or not media.file_id:
        return []
    return sql(
        "WITH allowed AS ("+database_channels.ACTIVE_SQL+"), "
        "inserted AS (INSERT INTO catalogue(name,description,file_id,kind,access,unique_file_id,file_size) "
        "SELECT %s,%s,%s,%s,%s,%s,%s FROM allowed ON CONFLICT(unique_file_id) DO NOTHING RETURNING id), "
        "tracked AS (INSERT INTO catalogue_channel_files(channel_id,unique_file_id) SELECT %s,%s FROM allowed "
        "ON CONFLICT DO NOTHING), repaired AS (UPDATE catalogue SET file_size=%s WHERE unique_file_id=%s "
        "AND file_size IS NULL AND EXISTS(SELECT 1 FROM allowed)) SELECT id FROM inserted",
        (m.chat_id,name,caption,media.file_id,kind,INDEX_ACCESS,media.file_unique_id,media.file_size,
         m.chat_id,media.file_unique_id,media.file_size,media.file_unique_id))


async def channel_index(u,c):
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
        if rows:
            try: await vip_features.record_release(db_query,rows[0][0])
            except Exception: logging.warning("Release alert event unavailable")
        await send_log(c, f"Indexed file ID: {rows[0][0]}" if rows else "Duplicate or unnamed file skipped")
    except Exception:
        await send_log(c,"Channel indexing error")
        raise

async def upload(u,c):
    m=u.effective_message
    caption=(getattr(m,"caption",None) or "").strip()
    if caption=="/verifyvideo":
        if is_admin(u.effective_user.id) and m.chat.type=="private":
            if getattr(m,"video",None):
                await db_query("INSERT INTO verification_tutorial(id,file_id) VALUES (1,%s) ON CONFLICT(id) DO UPDATE SET file_id=EXCLUDED.file_id",(m.video.file_id,))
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
    rows=sql("INSERT INTO catalogue(name,description,file_id,kind,access,file_size,unique_file_id) VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(unique_file_id) DO NOTHING RETURNING id",(n,d,fid,kind,a,media.file_size,media.file_unique_id))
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
        except Exception:
            logging.warning("Auto delete worker error")
        await asyncio.sleep(10)

def backup_payload():
    import json,gzip
    tables=("support_rate","users","members","plans","catalogue","stars_orders","sponsor_ads","studio_orders","payment_requests","fsub_channels","fsub_settings","fsub_env_state","delete_settings","pending_deletes","verification_settings","verified_users","filter_groups","search_preferences","selected_payment_plan","index_checkpoint","index_channels","database_channel_settings","catalogue_channel_files","vip_reminders","bot_preferences","banned_users","movie_requests","movie_popularity","ai_photo_usage","stream_settings","clone_assignments")+vip_features.BACKUP_TABLES+movie_posts.BACKUP_TABLES+extras.BACKUP_TABLES+operations.BACKUP_TABLES+member_plus.BACKUP_TABLES+group_guard.BACKUP_TABLES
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
            await db_query("DELETE FROM group_welcome_claims WHERE joined<%s",(now-86400,))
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

async def backup_command(u,c):
    if u.effective_user.id!=ADMIN or u.effective_chat.type!="private":
        return
    try:
        await backup_data(c.bot)
    except Exception:
        await u.effective_message.reply_text("Backup failed. Check deployment logs.")

async def shutdown_delete(app):
    audio_stream=app.bot_data.pop("audio_mt_service",None)
    if audio_stream:
        await audio_stream.close()
    for key in ("maintenance_task","auto_resume_task","resume_task","schedule_task","fsub_task"):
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
    from types import SimpleNamespace
    ctx=SimpleNamespace(bot=app.bot,bot_data=app.bot_data)
    while True:
        try:
            rows=await db_query("SELECT channel,transport,job_key FROM index_checkpoint WHERE id=1 AND resume_enabled AND NOT paused AND next_id<=last_id")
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
                claimed=await db_query(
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
    if media_stream.mtproto_configured():
        stream=app.bot_data.get("media_service")
        if stream is None:
            stream=media_stream.StreamService(app.bot,db_query,admin_ids())
            app.bot_data["audio_mt_service"]=stream
        app.bot_data["audio_info_service"]=audio_info.AudioInfoService(stream)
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
    m=u.effective_message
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
    m=u.effective_message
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
    DB_POOL=ConnectionPool(os.environ["DATABASE_URL"],kwargs={"sslmode":"require","prepare_threshold":None,"connect_timeout":10},min_size=2,max_size=6,timeout=15,max_idle=120,max_lifetime=900,open=True)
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
    use_stream=media_stream.configured() or group_clone.configured(media_stream.browser_base())
    builder=Application.builder().bot(chat_cleanup.make_bot(token,db_query,CLEANUP_EXCLUDED,ADMIN)).concurrent_updates(UserUpdateProcessor()).post_init(startup).post_stop(shutdown_delete)
    app=(builder.updater(None) if use_stream else builder).build()
    app.add_handler(MessageHandler(filters.UpdateType.MESSAGE & (filters.ChatType.PRIVATE | filters.ChatType.GROUPS),chat_cleanup.incoming_handler(db_query,CLEANUP_EXCLUDED)),group=-5)
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.COMMAND,support_reset_on_command),group=-4)
    app.add_handler(MessageHandler(filters.ChatType.GROUPS & (filters.UpdateType.MESSAGE | filters.UpdateType.EDITED_MESSAGE) & ~filters.StatusUpdate.ALL,group_guard_message),group=-4)
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.User(admin_ids()) & ~filters.COMMAND & ~filters.SUCCESSFUL_PAYMENT,index_wizard_input),group=-3)
    app.add_handler(CommandHandler(["groupfilteron","groupfilteroff"],group_settings),group=-2)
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
    app.add_handler(CommandHandler("speed",speed_command))
    app.add_handler(CommandHandler(["trial","refer","status"],extra_command))
    app.add_handler(CommandHandler(["continue","recommend","leaderboard","feedback","tickets","announcements","analytics","duplicates","dbhealth","ticketsadmin","schedules","schedule","schedulecancel","custombroadcast","makecoupon","comingadd","comingremove"],ops_command))
    app.add_handler(CommandHandler("backup",backup_command))
    app.add_handler(CommandHandler("start",start))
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

