"""Optional VIP extras. No new environment variables or payment credentials."""
import time
from collections import OrderedDict, deque
from urllib.parse import urlencode

from telegram import InlineKeyboardButton as B, InlineKeyboardMarkup as M

TRIAL_MINUTES = 5
REFERRALS_PER_REWARD = 3
REWARD_DAYS = 1
MIN_REFERRAL_AGE = 600
CAPTION_LIMIT = 240
STARTED = time.monotonic()
BACKUP_TABLES = ("extra_settings", "vip_trial_claims", "vip_referrals", "vip_referral_progress")

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS extra_settings (id INTEGER PRIMARY KEY, antispam BOOLEAN NOT NULL DEFAULT TRUE, trial BOOLEAN NOT NULL DEFAULT TRUE, referral BOOLEAN NOT NULL DEFAULT TRUE, caption TEXT NOT NULL DEFAULT '')",
    "INSERT INTO extra_settings(id) VALUES (1) ON CONFLICT DO NOTHING",
    "CREATE TABLE IF NOT EXISTS vip_trial_claims (uid BIGINT PRIMARY KEY, claimed_at BIGINT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS vip_referrals (invitee BIGINT PRIMARY KEY, referrer BIGINT NOT NULL, created BIGINT NOT NULL, qualified_at BIGINT, CHECK(invitee<>referrer))",
    "CREATE INDEX IF NOT EXISTS vip_referral_referrer ON vip_referrals(referrer)",
    "CREATE TABLE IF NOT EXISTS vip_referral_progress (uid BIGINT PRIMARY KEY, qualified BIGINT NOT NULL DEFAULT 0)",
)


def setup(sql):
    for query in SCHEMA:
        sql(query)


async def load_settings(db, data):
    rows = await db("SELECT antispam,trial,referral,caption FROM extra_settings WHERE id=1")
    values = rows[0] if rows else (True, True, True, "")
    settings = dict(zip(("antispam", "trial", "referral", "caption"), values))
    data["extra_settings"] = settings
    return settings


def menu(lang="en"):
    from locale_ui import translated as tr
    return [[B(tr(lang,"🎁 Free Trial","🎁 मुफ़्त ट्रायल"), callback_data="extra:trial"),
             B(tr(lang,"🤝 Refer & Earn","🤝 रेफ़र करें"), callback_data="extra:refer")],
            [B(tr(lang,"📡 Bot Status","📡 बॉट स्थिति"), callback_data="extra:status")]]


class SpamLimiter:
    """Bounded in-memory, per-user sliding window. Never a permanent ban."""
    def __init__(self, limit=12, window=10, cooldown=8, max_users=10000):
        self.limit, self.window, self.cooldown, self.max_users = limit, window, cooldown, max_users
        self.entries = OrderedDict()

    def check(self, uid, now=None):
        """Return (allowed, warn_once). Called synchronously on the event loop."""
        now = time.monotonic() if now is None else now
        times, blocked_until = self.entries.pop(uid, (deque(), 0))
        if now < blocked_until:
            result = False, False
        else:
            while times and now - times[0] >= self.window:
                times.popleft()
            if len(times) >= self.limit:
                times.clear()
                blocked_until = now + self.cooldown
                result = False, True
            else:
                times.append(now)
                result = True, False
        self.entries[uid] = times, blocked_until
        while len(self.entries) > self.max_users:
            self.entries.popitem(last=False)
        return result


def spam_check(c, uid):
    data = getattr(c, "bot_data", None)
    if data is None or not data.get("extra_settings", {}).get("antispam", True):
        return True, False
    limiter = data.get("extra_spam")
    if limiter is None:
        limiter = data["extra_spam"] = SpamLimiter()
    return limiter.check(uid)


def referrer_id(arg, uid):
    if not isinstance(arg, str) or not arg.startswith("ref_"):
        return None
    value = arg[4:]
    if not value.isascii() or not value.isdecimal() or len(value) > 19:
        return None
    ref = int(value)
    return ref if 0 < ref <= 9223372036854775807 and ref != uid else None


async def register_referral(db, uid, ref, now=None):
    """Record attribution only during first registration, in the same transaction."""
    now = int(time.time()) if now is None else now
    return await db(
        "WITH new_user AS (INSERT INTO users(id,joined_at) VALUES (%s,%s) ON CONFLICT DO NOTHING RETURNING id), "
        "attribution AS (INSERT INTO vip_referrals(invitee,referrer,created) "
        "SELECT id,%s,%s FROM new_user WHERE id<>%s "
        "AND EXISTS(SELECT 1 FROM users WHERE id=%s) "
        "AND NOT EXISTS(SELECT 1 FROM banned_users WHERE uid=%s) "
        "AND EXISTS(SELECT 1 FROM extra_settings WHERE id=1 AND referral) "
        "ON CONFLICT(invitee) DO NOTHING RETURNING invitee) SELECT id FROM new_user",
        (uid, now, ref, now, ref, ref, ref))


async def qualify_referral(db, uid, now=None):
    """Only call after successful authorized file delivery. Atomic once-only credit.
    Concurrent invitees for one referrer serialize on the progress row.
    """
    now = int(time.time()) if now is None else now
    reward = REWARD_DAYS * 86400
    return await db(
        "WITH qualified AS (UPDATE vip_referrals r SET qualified_at=%s "
        "WHERE r.invitee=%s AND r.qualified_at IS NULL AND r.created<=%s "
        "AND EXISTS(SELECT 1 FROM extra_settings WHERE id=1 AND referral) "
        "AND NOT EXISTS(SELECT 1 FROM banned_users WHERE uid IN (r.referrer,r.invitee)) "
        "RETURNING r.referrer), "
        "credit AS (INSERT INTO vip_referral_progress(uid,qualified) SELECT referrer,1 FROM qualified "
        "ON CONFLICT(uid) DO UPDATE SET qualified=vip_referral_progress.qualified+1 RETURNING uid,qualified), "
        "reward AS (INSERT INTO members(id,expiry) SELECT uid,%s FROM credit WHERE mod(qualified,%s)=0 "
        "ON CONFLICT(id) DO UPDATE SET expiry=GREATEST(members.expiry,%s)+%s RETURNING id,expiry) "
        "SELECT id,expiry FROM reward",
        (now, uid, now-MIN_REFERRAL_AGE, now+reward, REFERRALS_PER_REWARD, now, reward))


async def claim_trial(db, uid, now=None):
    now = int(time.time()) if now is None else now
    duration = TRIAL_MINUTES * 60
    return await db(
        "WITH claim AS (INSERT INTO vip_trial_claims(uid,claimed_at) SELECT %s,%s "
        "WHERE EXISTS(SELECT 1 FROM users WHERE id=%s) "
        "AND EXISTS(SELECT 1 FROM extra_settings WHERE id=1 AND trial) "
        "AND NOT EXISTS(SELECT 1 FROM banned_users WHERE uid=%s) "
        "AND NOT EXISTS(SELECT 1 FROM members WHERE id=%s AND expiry>%s) "
        "ON CONFLICT(uid) DO NOTHING RETURNING uid), "
        "grant_vip AS (INSERT INTO members(id,expiry) SELECT uid,%s FROM claim "
        "ON CONFLICT(id) DO UPDATE SET expiry=GREATEST(members.expiry,%s)+%s RETURNING id,expiry) "
        "SELECT expiry FROM grant_vip",
        (uid, now, uid, uid, uid, now, now+duration, now, duration))


async def trial_page(m, db, uid):
    now = int(time.time())
    enabled, claimed, active, registered = (await db(
        "SELECT trial,EXISTS(SELECT 1 FROM vip_trial_claims WHERE uid=%s),"
        "EXISTS(SELECT 1 FROM members WHERE id=%s AND expiry>%s),EXISTS(SELECT 1 FROM users WHERE id=%s) FROM extra_settings WHERE id=1",
        (uid, uid, now, uid)))[0]
    if not registered:
        message = "Please open /start first."
    elif not enabled:
        message = "Free trial is currently unavailable."
    elif claimed:
        message = "You have already claimed your one-time free trial."
    elif active:
        message = "Your VIP is already active. You can claim your unused trial when it expires."
    else:
        await m.reply_text(
            f"🎁 FREE VIP TRIAL\n\nEnjoy {TRIAL_MINUTES} minutes of Premium once per Telegram account. "
            "No payment or auto-renewal. Required channel membership still applies.",
            reply_markup=M([[B("✅ Activate Free Trial",callback_data="extra:claim")],
                            [B("💎 Premium",callback_data="plans")]]))
        return
    await m.reply_text(message, reply_markup=M([[B("💎 Premium",callback_data="plans")]]))


async def referral_page(m, db, uid, username):
    enabled, pending, qualified, total = (await db(
        "SELECT referral,(SELECT count(*) FROM vip_referrals WHERE referrer=%s AND qualified_at IS NULL),"
        "COALESCE((SELECT qualified FROM vip_referral_progress WHERE uid=%s),0),"
        "(SELECT count(*) FROM vip_referrals WHERE referrer=%s) FROM extra_settings WHERE id=1",
        (uid, uid, uid)))[0]
    if not enabled:
        await m.reply_text("Refer & Earn is currently unavailable.")
        return
    link = f"https://t.me/{username}?start=ref_{uid}"
    progress = qualified % REFERRALS_PER_REWARD
    share = "https://t.me/share/url?" + urlencode({"url":link, "text":"Join this bot using my invite link."})
    await m.reply_text(
        f"🤝 REFER & EARN\n\n{REFERRALS_PER_REWARD} genuine referrals = {REWARD_DAYS} day VIP. Rewards are VIP time, not cash.\n"
        f"Invited: {total} | Qualified: {qualified} | Pending: {pending}\n"
        f"Next reward: {progress}/{REFERRALS_PER_REWARD}\nVIP days earned: {(qualified//REFERRALS_PER_REWARD)*REWARD_DAYS}\n\n"
        "Only new users who join using your link and receive a file through normal access at least "
        f"{MIN_REFERRAL_AGE//60} minutes after joining count. Self and duplicate referrals do not count.\n\n{link}",
        reply_markup=M([[B("📤 Share Invite Link",url=share)],[B("🔄 Refresh",callback_data="extra:refer")]]))


def utf16_limit(value, limit):
    return value.encode("utf-16-le")[:max(0,limit)*2].decode("utf-16-le", errors="ignore")


def add_caption(base, c):
    custom = getattr(c, "bot_data", {}).get("extra_settings", {}).get("caption", "")
    # Rebrand only the configured caption, never actual catalogue filenames.
    import re
    custom = re.sub(r"\bVJ\b","JK",custom,flags=re.IGNORECASE)
    # Existing access and deletion/protection notices are never displaced.
    if not custom:
        return base
    available = 1024 - len(base.encode("utf-16-le"))//2 - 2
    return base + "\n\n" + utf16_limit(custom, available) if available > 0 else base


def trailer_url(name):
    from vip_features import clean_title
    title, year = clean_title(name or "")
    if not title:
        return None
    return "https://www.youtube.com/results?" + urlencode({"search_query": " ".join(x for x in (title,year,"official trailer") if x)})


async def status_page(m, c, db):
    data = c.bot_data
    start = time.monotonic()
    cached = data.get("extra_status")
    if not cached or start - cached[0] >= 20:
        try:
            rows = await db("SELECT count(*) FROM catalogue")
            files = rows[0][0]
            ms = (time.monotonic()-start)*1000
            details = f"Catalogue files: {files:,}\nDatabase catalogue response: {ms:.0f} ms"
        except Exception:
            details = "Catalogue database: temporarily unavailable"
        data["extra_status"] = (start, details)
    else:
        details = cached[1]
    duration = max(0, int(time.monotonic()-STARTED))
    days, rest = divmod(duration,86400)
    hours, rest = divmod(rest,3600)
    minutes, _ = divmod(rest,60)
    from datetime import datetime
    from zoneinfo import ZoneInfo
    checked=datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%d %b • %H:%M:%S IST")
    index="Running" if data.get("index_running") else "Idle"
    await m.reply_text(f"📡 LIVE BOT STATUS\n\n🟢 Bot: responding\nUptime: {days}d {hours}h {minutes}m\n{details}\nIndex: {index}\nChecked: {checked}\nDatabase probe cached up to 20 seconds.",
                       reply_markup=M([[B("🔄 Refresh",callback_data="extra:status")]]))


async def admin_page(m, db, c):
    settings = await load_settings(db,c.bot_data)
    keys = [[B(label+": "+("ON" if settings[key] else "OFF"),callback_data="adm:extra_"+key)]
            for key,label in (("antispam","🛡 Anti Spam"),("trial","🎁 Free Trial"),("referral","🤝 Refer & Earn"))]
    import vip_reactions
    import media_spoilers
    keys.append([B("✨ Media Spoiler: "+("ON" if media_spoilers.enabled(c.bot_data) else "OFF"),callback_data="adm:spoilertoggle")])
    keys.append([B("✨ VIP Emoji Reactions: "+("ON" if vip_reactions.enabled(c.bot_data) else "OFF"),callback_data="adm:reacttoggle")])
    keys += [[B("✍️ Set Custom Caption",callback_data="adm:extra_caption"),
              B("🗑 Reset Caption",callback_data="adm:extra_reset")],
             [B("📡 Bot Status",callback_data="extra:status"), B("Back",callback_data="adm:refresh")]]
    caption = settings["caption"] or "(default only)"
    await m.reply_text(f"⚙️ EXTRA FEATURES\nFree trial: {TRIAL_MINUTES} minutes once\nReferral reward: {REFERRALS_PER_REWARD} = {REWARD_DAYS}d VIP\nCustom caption: {caption}",
                       reply_markup=M(keys))


async def admin_action(m, db, c, action):
    if action in ("antispam","trial","referral"):
        await db("UPDATE extra_settings SET "+action+"=NOT "+action+" WHERE id=1")
        if action=="antispam":
            c.bot_data.pop("extra_spam",None)
    elif action=="reset":
        await db("UPDATE extra_settings SET caption='' WHERE id=1")
    elif action=="caption":
        from vip_features import set_state
        if c.user_data.get("index_wizard"):
            await m.reply_text("Finish or cancel the active index request first.")
            return
        set_state(c,"custom_caption")
        await m.reply_text(f"Send your custom file caption (max {CAPTION_LIMIT} characters).\nExample: Thanks for using VIP Cinema!\n It is added below the standard file details and notices. /admin cancels.")
        return
    await admin_page(m,db,c)


async def save_caption(m, db, c, value):
    if not value or len(value)>CAPTION_LIMIT:
        await m.reply_text(f"Caption must have 1–{CAPTION_LIMIT} characters. Example: Thanks for using VIP Cinema! Open Admin → Extra Features to try again.")
        return
    await db("UPDATE extra_settings SET caption=%s WHERE id=1",(value,))
    await admin_page(m,db,c)
