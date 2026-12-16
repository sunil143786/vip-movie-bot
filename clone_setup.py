"""Admin-only standalone deployment template; no token collection or bot hosting."""
import os
import re
import secrets
import time
from urllib.parse import urlencode, urlparse

REPOSITORY = "github.com/sunil143786/vip-movie-bot"


class CloneConfigError(RuntimeError):
    """Safe configuration error (never embed tokens or connection strings)."""


def clone_mode():
    return os.getenv("CLONE_MODE", "").strip().lower() in ("1", "true", "yes", "on")


def positive_id(value):
    value = str(value)
    return bool(re.fullmatch(r"[1-9][0-9]{0,18}", value)) and int(value) <= 9223372036854775807


def admin_ids(primary):
    """Delegation is opt-in on a separate clone, never on the original bot."""
    if not clone_mode():
        return (primary,)
    member = os.getenv("CLONE_ADMIN_ID", "").strip()
    if not member:
        return (primary,)
    if not positive_id(member):
        raise CloneConfigError("CLONE_ADMIN_ID must be a positive numeric Telegram user ID.")
    return tuple(dict.fromkeys((primary, int(member))))


def deploy_url(primary=None, member=None, app_name=None):
    # Only non-sensitive configuration is encoded in this private owner link.
    params = {
        "type": "git", "repository": REPOSITORY, "branch": "main",
        "builder": "dockerfile", "name": "vip-movie-clone",
        "service_type": "web", "ports": "8000;http;/",
        "env[CLONE_MODE]": "1", "env[PORT]": "8000",
        "env[WEBHOOK_URL]": "https://{{ KOYEB_PUBLIC_DOMAIN }}",
    }
    if primary is not None or member is not None:
        if not positive_id(primary) or not positive_id(member) or int(primary) == int(member):
            raise CloneConfigError("Choose a different valid member ID.")
        if not app_name or not re.fullmatch(r"vip-clone-[0-9a-f]{12}", app_name):
            raise CloneConfigError("Invalid clone app name.")
        params.update({"name": app_name, "env[ADMIN_ID]": str(primary), "env[CLONE_ADMIN_ID]": str(member)})
    return "https://app.koyeb.com/deploy?" + urlencode(params)


def setup(sql):
    sql("CREATE TABLE IF NOT EXISTS clone_assignments (id BIGSERIAL PRIMARY KEY, member_id BIGINT NOT NULL, app_name TEXT UNIQUE NOT NULL, created BIGINT NOT NULL, bot_username TEXT UNIQUE, shared_at BIGINT)")
    sql("CREATE INDEX IF NOT EXISTS clone_assignments_member ON clone_assignments(member_id,id DESC)")


async def prepare_assignment(db, member):
    app_name = "vip-clone-" + secrets.token_hex(6)
    rows = await db("INSERT INTO clone_assignments(member_id,app_name,created) VALUES (%s,%s,%s) RETURNING id", (member, app_name, int(time.time())))
    return rows[0][0], app_name


def bot_username(raw):
    name = str(raw).removeprefix("@").lower()
    if re.fullmatch(r"[a-z][a-z0-9_]{4,31}", name) and name.endswith("bot"):
        return name
    return None



# HTML is used solely to make the Telegram guide readable and its example
# values easy to copy. Never interpolate the running bot's private configuration.
SETUP_TEXT = (
    "🤖 <b>VIP CLONE BOT • SETUP GUIDE</b>\n"
    "Apna alag Telegram bot banayein. Member ko admin banana hai? Neeche <b>Assign Clone • Example</b> dabayein.\n"
    "━━━━━━━━━━━━━━━━━━\n\n"
    "🪄 <b>STEP 1 • NEW BOT</b>\n"
    "BotFather kholein → /newbot bhejein.\n"
    "Name: <code>VIP Cinema Clone</code>\n"
    "Username: <code>your_unique_clone_bot</code>\n"
    "Naya token safe rakhein. Do not send its token here.\n\n"
    "🗄 <b>STEP 2 • NEW DATABASE</b>\n"
    "Neon / PostgreSQL mein fresh, empty database banayein. "
    "Purane bot ka database ya connection string use na karein.\n\n"
    "🚀 <b>STEP 3 • KOYEB DEPLOY</b>\n"
    "Neeche Deploy Clone button dabayein.\n"
    "App name: <code>vip-cinema-clone</code> (example)\n"
    "Branch: <code>main</code>\n"
    "Builder: <code>Dockerfile</code>\n"
    "HTTP port: <code>8000</code>\n"
    "Apne liye suitable hosting plan select karein.\n\n"
    "🔐 <b>STEP 4 • REQUIRED VARIABLES</b>\n"
    "Koyeb → Environment Variables / Secrets\n"
    "<i>Sample values sirf samajhne ke liye hain. Apni asli values private settings mein daalein.</i>\n\n"
    "• <b>BOT_TOKEN</b>\n"
    "  Value: <code>YOUR_NEW_BOT_TOKEN</code>\n"
    "  Naya BotFather token.\n\n"
    "• <b>ADMIN_ID</b>\n"
    "  Example: <code>123456789</code>\n"
    "  Apni numeric Telegram ID ke liye /myid bhejein.\n\n"
    "• <b>CLONE_ADMIN_ID</b> (optional)\n"
    "  Example: <code>987654321</code>\n"
    "  Member ki numeric ID. Assigned clone link mein dono admin IDs prefilled hongi.\n\n"
    "• <b>DATABASE_URL</b>\n"
    "  Value: <code>YOUR_NEW_DATABASE_URL</code>\n"
    "  Fresh Neon database ki connection string.\n\n"
    "• <b>WEBHOOK_SECRET</b>\n"
    "  Value: <code>YOUR_NEW_RANDOM_SECRET</code>\n"
    "  Nayi random private key banayein. Python / Termux example:\n"
    "  <code>python -c &quot;import secrets; print(secrets.token_urlsafe(32))&quot;</code>\n"
    "  Output ko sirf Koyeb secret mein paste karein.\n\n"
    "• <b>WEBHOOK_URL</b>\n"
    "  Example: <code>https://your-new-service.koyeb.app</code>\n"
    "  Naye app ka public HTTPS domain. Prefilled domain check karein; "
    "dashboard ya deploy URL nahi.\n\n"
    "• <b>CLONE_MODE</b> = <code>1</code> (prefilled)\n"
    "• <b>PORT</b> = <code>8000</code> (prefilled)\n\n"
    "🧩 <b>STEP 5 • OPTIONAL FEATURES</b>\n"
    "Neeche Optional Variables button se indexing, Force Subscribe, verification "
    "aur AI Photo ke examples dekhein.\n\n"
    "✅ <b>STEP 6 • FINAL CHECK</b>\n"
    "Deploy karein → Healthy status check karein → naye bot mein /start bhejein.\n"
    "Apne authorized channel mein naye bot ko admin banayein, phir /index use karein.\n\n"
    "━━━━━━━━━━━━━━━━━━\n"
    "🔒 <b>Original Bot Safe</b>\n"
    "Clone ke users, files, VIP, payments aur settings alag rahenge. "
    "Naya token, database aur domain zaroori hain. Secrets ko chat, screenshot, "
    "GitHub ya deploy link mein share na karein."
)

ASSIGN_EXAMPLE = (
    "🤝 <b>CLONE BOT • MEMBER KO KAISE DEIN?</b>\n"
    "━━━━━━━━━━━━━━━━━━\n"
    "<i>Poora example: IDs aur bot username sirf sample hain. Apni asli values use karein.</i>\n\n"
    "1️⃣ <b>MEMBER KI ID LEIN</b>\n"
    "Member main bot mein /start aur /myid bheje.\n"
    "Example member ID: <code>123456789</code>\n\n"
    "2️⃣ <b>CLONE ASSIGN KAREIN</b>\n"
    "Aap apne main bot mein ye command bhejein:\n"
    "<code>/clone 123456789</code>\n"
    "Bot assignment aur Deploy Assigned Clone button dega.\n\n"
    "3️⃣ <b>NAYA BOT DEPLOY KAREIN</b>\n"
    "BotFather mein /newbot → naya username banayein.\n"
    "Example: <code>@MyNewCloneBot</code>\n"
    "Fresh Neon database banayein. Deploy Assigned Clone button dabayein. "
    "Naye Koyeb app mein naya BOT_TOKEN, DATABASE_URL aur WEBHOOK_SECRET "
    "private settings mein daalein. WEBHOOK_URL ko naye domain se check karein.\n"
    "ADMIN_ID = aapki ID (prefilled)\n"
    "CLONE_ADMIN_ID = member ki ID (prefilled)\n"
    "CLONE_MODE = 1 (prefilled)\n"
    "Deploy karke Healthy hone ka wait karein. Dono naye bot mein /start aur /admin test karein.\n\n"
    "4️⃣ <b>MEMBER KO BOT BHEJEIN</b>\n"
    "Main bot mein command bhejein:\n"
    "<code>/giveclone 123456789 @MyNewCloneBot</code>\n"
    "Actual member ID aur deployed bot username check karein. "
    "Send Clone Link confirm karein.\n\n"
    "5️⃣ <b>MEMBER KYA KAREGA?</b>\n"
    "Member ko Open Your Clone button milega. Naye bot mein /start → /admin. "
    "Aap bhi uske admin rahenge. Member apne clone ko manage kar sakta hai, main bot ko nahi.\n\n"
    "🔒 Clone banana aur backup primary owner ke liye hain. "
    "Main bot mein naye variables nahi chahiye. "
    "Har clone ka token, database aur hosting alag chahiye; automatic deployment nahi hota. "
    "Token ya database key kisi ko share na karein."
)

OPTIONAL_TEXT = (
    "🧩 <b>CLONE BOT • OPTIONAL VARIABLES</b>\n"
    "━━━━━━━━━━━━━━━━━━\n"
    "<i>Sirf jis feature ki zaroorat ho, uski asli value private Koyeb settings mein add karein. "
    "Niche ke IDs, URLs aur names sirf examples hain.</i>\n\n"
    "📂 <b>INDEXING • STREAM • QUALITY</b>\n"
    "• <b>API_ID</b>\n  Example: <code>123456</code>\n"
    "• <b>API_HASH</b>\n  Value: <code>YOUR_API_HASH</code>\n"
    "  Dono my.telegram.org se lein. MTProto index, streaming aur preview ke liye.\n"
    "• <b>INDEX_CHANNEL_ID</b>\n  Example: <code>-1001234567890</code>\n"
    "  Apne authorized file channel ki ID. Naye bot ko admin banayein.\n\n"
    "📢 <b>FORCE SUBSCRIBE</b>\n"
    "• <b>AUTH_CHANNEL</b>\n  Example: <code>-1001234567891</code>\n"
    "• <b>AUTH_CHANNEL_LINK</b>\n  Example: <code>https://t.me/your_channel</code>\n"
    "  Usi channel ka asli join link daalein. Bot admin hona chahiye.\n\n"
    "🔐 <b>FREE VERIFICATION</b>\n"
    "• <b>SOFTURL_API</b>\n  Value: <code>YOUR_SOFTURL_API_KEY</code>\n"
    "• <b>VERIFY_HOURS</b>\n  Example: <code>12</code>\n"
    "  Setup ke baad /admin se Verification ON karein.\n\n"
    "📝 <b>LOGS &amp; PAYMENTS</b>\n"
    "• <b>LOG_CHANNEL_ID</b>\n  Example: <code>-1001234567892</code>\n"
    "  Private log channel mein bot ko post karne ki permission dein. "
    "Previous BharatPe receipt review ke liye bhi chahiye. New VIP purchases Telegram Stars se hote hain.\n\n"
    "🎨 <b>EXTRA TOOLS</b>\n"
    "• <b>OPENAI_API_KEY</b>\n  Value: <code>YOUR_OPENAI_API_KEY</code>\n"
    "  AI Photo edits ke liye.\n"
    "• <b>OMDB_API_KEY</b>\n  Value: <code>YOUR_OMDB_API_KEY</code>\n"
    "  Optional movie details / poster metadata.\n"
    "• <b>WELCOME_PHOTO_ID</b>\n  Value: <code>NEW_BOT_PHOTO_FILE_ID</code>\n"
    "  Naye bot ko photo bhejein, caption: <code>/welcomephoto</code>. "
    "Wahi bot jo file ID de, use rakhein.\n"
    "• <b>AUTO_BACKUP</b>\n  Example: <code>on</code>\n"
    "  Daily private backup (default off).\n\n"
    "━━━━━━━━━━━━━━━━━━\n"
    "✅ Free Trial, Refer &amp; Earn, reports, favourite list aur chat Auto Delete ke "
    "liye koi extra variable nahi chahiye."
)


def token_bot_id(token):
    # The numeric identifier remains stable when a BotFather token is rotated.
    match = re.fullmatch(r"([1-9][0-9]{0,18}):[A-Za-z0-9_-]+", token or "")
    if not match or int(match.group(1)) > 9223372036854775807:
        raise CloneConfigError("BOT_TOKEN must be a valid BotFather token.")
    return int(match.group(1))


def claim_database(connection, bot_id, is_clone):
    """Run before any app schema changes, inside a single DB transaction.

    Existing original deployments can claim their legacy database once. A clone
    cannot claim an unregistered existing app database. After claiming, a different
    bot ID is always rejected, including when CLONE_MODE was omitted.
    """
    with connection.cursor() as cur:
        # Advisory transaction lock serializes concurrent attempts within the DB.
        cur.execute("SELECT pg_advisory_xact_lock(%s)", (1543293871,))
        cur.execute("CREATE TABLE IF NOT EXISTS bot_instance_owner ("
                    "id INTEGER PRIMARY KEY CHECK (id=1), bot_id BIGINT NOT NULL)")
        cur.execute("SELECT bot_id FROM bot_instance_owner WHERE id=1")
        existing = cur.fetchone()
        if existing:
            if existing[0] != bot_id:
                raise CloneConfigError("DATABASE_URL belongs to another bot. Use a separate database; no bot data was changed.")
            return
        if is_clone:
            cur.execute("SELECT (to_regclass('catalogue') IS NOT NULL OR "
                        "to_regclass('users') IS NOT NULL OR to_regclass('members') IS NOT NULL OR "
                        "to_regclass('bot_preferences') IS NOT NULL OR to_regclass('payment_requests') IS NOT NULL)")
            if cur.fetchone()[0]:
                raise CloneConfigError("Clone requires a fresh empty database, not the original bot database or its copy.")
        cur.execute("INSERT INTO bot_instance_owner(id,bot_id) VALUES (1,%s)", (bot_id,))


def clone_webhook_url(base, public_domain, webhook_secret):
    if not base or not webhook_secret or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", webhook_secret):
        raise CloneConfigError("Set the clone's HTTPS WEBHOOK_URL and a new valid WEBHOOK_SECRET.")
    if public_domain:
        expected = "https://" + public_domain.strip().removeprefix("https://").rstrip("/")
        if base != expected:
            raise CloneConfigError("WEBHOOK_URL does not match this Koyeb app. Use the new app's HTTPS domain.")
    parsed = urlparse(base)
    if parsed.scheme != "https" or not parsed.hostname:
        raise CloneConfigError("Use the clone's own HTTPS public domain.")
    return base.rstrip("/") + "/telegram"


async def check_webhook(bot, expected):
    """Never replace the webhook of an already-running different deployment."""
    try:
        info = await bot.get_webhook_info()
    except Exception:
        raise CloneConfigError("Cannot verify the new BOT_TOKEN with Telegram. Check token and network.") from None
    if info.url and info.url.rstrip("/") != expected.rstrip("/"):
        raise CloneConfigError("This BOT_TOKEN already has another webhook. Create a new bot token; existing webhook was not changed.")


async def verify_clone_token(token, expected):
    from telegram import Bot
    try:
        async with Bot(token) as bot:
            await check_webhook(bot, expected)
    except CloneConfigError:
        raise
    except Exception:
        raise CloneConfigError("Cannot verify the new BOT_TOKEN with Telegram. Check token and network.") from None
