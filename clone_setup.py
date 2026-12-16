"""Admin-only standalone deployment template; no token collection or bot hosting."""
import os
import re
from urllib.parse import urlencode, urlparse

REPOSITORY = "github.com/sunil143786/vip-movie-bot"


class CloneConfigError(RuntimeError):
    """Safe configuration error (never embed tokens or connection strings)."""


def clone_mode():
    return os.getenv("CLONE_MODE", "").strip().lower() in ("1", "true", "yes", "on")


def deploy_url():
    # Only non-sensitive static configuration is encoded in this link.
    return "https://app.koyeb.com/deploy?" + urlencode({
        "type": "git", "repository": REPOSITORY, "branch": "main",
        "builder": "dockerfile", "name": "vip-movie-clone",
        "service_type": "web", "ports": "8000;http;/",
        "env[CLONE_MODE]": "1", "env[PORT]": "8000",
        "env[WEBHOOK_URL]": "https://{{ KOYEB_PUBLIC_DOMAIN }}",
    })


SETUP_TEXT = (
    "🤖 CLONE BOT • SEPARATE DEPLOYMENT\n\n"
    "1. Create a NEW bot using BotFather (/newbot). Do not send its token here.\n"
    "2. Create a fresh, separate PostgreSQL/Neon database. Do not copy this bot's DATABASE_URL.\n"
    "3. Tap Deploy Clone and choose a new Koyeb app name. Select a suitable instance/plan.\n"
    "4. In the new app's private Environment Variables, set BOT_TOKEN, ADMIN_ID, "
    "DATABASE_URL and a new random WEBHOOK_SECRET. CLONE_MODE=1 and the new Koyeb domain are prefilled.\n"
    "5. Optional: set API_ID/API_HASH, INDEX_CHANNEL_ID, AUTH_CHANNEL, AUTH_CHANNEL_LINK, "
    "LOG_CHANNEL_ID, SOFTURL_API and OPENAI_API_KEY for the clone. Give the new bot permission "
    "in its authorized channels. Re-upload any welcome photo or receipt QR to the new bot separately.\n"
    "6. Deploy, open the new bot and index your own or licensed files.\n\n"
    "Same features • separate files, users, premium, payments and settings. "
    "Do not reuse the original bot token, webhook, or database. Never put keys in a deploy URL or chat."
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
