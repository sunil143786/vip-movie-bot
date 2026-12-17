"""Best-effort Telegram reactions, independent of search and payment delivery."""
import asyncio
import logging
import random
import time

# All are standard Telegram reactions; paid and arbitrary custom emoji are excluded.
PALETTES = {
    "welcome": (("❤️", "⚡"), ("🤩", "❤️‍🔥", "⚡")),
    "search": (("👀",), ("👀", "🤩")),
    "found": (("👍", "🔥"), ("🔥", "🏆", "🤩")),
    "missing": (("😢",), ("💔", "😢")),
    "delivery": (("👍",), ("❤️‍🔥", "🏆")),
    "premium": (("🎉",), ("🎉", "🏆")),
    "payment": (("🎉",), ("🏆", "🎉")),
    "trial": (("🎉",), ("🎉", "🤩")),
    "coupon": (("❤️",), ("🏆", "❤️‍🔥")),
    "request": (("👀",), ("🫡", "👀")),
    "feedback": (("❤️",), ("🥰", "❤️‍🔥")),
    "invalid": (("👎",), ("💔",)),
}
MAX_PENDING = 24
TIMEOUT = 3


def setup(sql):
    sql("CREATE TABLE IF NOT EXISTS reaction_settings (id INTEGER PRIMARY KEY, enabled BOOLEAN NOT NULL DEFAULT TRUE)")
    sql("INSERT INTO reaction_settings (id,enabled) VALUES (1,TRUE) ON CONFLICT DO NOTHING")


async def load_settings(db, data):
    rows = await db("SELECT enabled FROM reaction_settings WHERE id=1")
    data["vip_reactions_enabled"] = bool(rows[0][0]) if rows else True
    return data["vip_reactions_enabled"]


def enabled(data):
    return data.get("vip_reactions_enabled", True)


async def toggle(db, data):
    rows = await db("UPDATE reaction_settings SET enabled=NOT enabled WHERE id=1 RETURNING enabled")
    data["vip_reactions_enabled"] = bool(rows[0][0])
    return data["vip_reactions_enabled"]


async def _send(bot, db, data, chat_id, message_id, uid, event, premium):
    try:
        if not enabled(data):
            return
        if premium is None:
            rows = await db("SELECT EXISTS(SELECT 1 FROM members WHERE id=%s AND expiry>%s)", (uid, int(time.time())))
            premium = bool(rows and rows[0][0])
        if not enabled(data):
            return
        emoji = random.choice(PALETTES[event][bool(premium)])
        await bot.set_message_reaction(chat_id=chat_id, message_id=message_id,
                                       reaction=[emoji], is_big=bool(premium))
    except Exception:
        # Chat administrators can disable or restrict emoji; a reaction is optional.
        logging.debug("VIP reaction unavailable")


async def _bounded_send(*args):
    try:
        await asyncio.wait_for(_send(*args), timeout=TIMEOUT)
    except asyncio.TimeoutError:
        logging.debug("VIP reaction timed out")


def schedule(c, message, event, uid, db, premium=None):
    """Schedule at most one independent, bounded background reaction per event."""
    data = getattr(c, "bot_data", None)
    app = getattr(c, "application", None)
    bot = getattr(c, "bot", None)
    chat = getattr(message, "chat", None)
    message_id = getattr(message, "message_id", None)
    chat_id = getattr(chat, "id", None)
    if (data is None or app is None or bot is None or not enabled(data)
            or event not in PALETTES or not isinstance(uid, int)
            or getattr(chat, "type", None) not in ("private", "group", "supergroup")
            or not isinstance(chat_id, int) or not isinstance(message_id, int)
            or message_id <= 0):
        return False
    pending = data.setdefault("vip_reaction_pending", set())
    key = (chat_id, message_id)
    if len(pending) >= MAX_PENDING or key in pending:
        return False
    pending.add(key)

    async def run():
        try:
            await _bounded_send(bot, db, data, chat_id, message_id, uid, event, premium)
        finally:
            pending.discard(key)

    coro = run()
    try:
        app.create_task(coro)
    except Exception:
        coro.close()
        pending.discard(key)
        return False
    return True


def for_update(u, c, event, db, premium=None, confirmation=None):
    user = getattr(u, "effective_user", None)
    if user is None or getattr(user, "is_bot", False):
        return False
    # For button actions or non-reactable service messages, use the confirmation
    # when supplied, not an unrelated earlier message in the chat.
    message = confirmation if confirmation is not None else getattr(u, "message", None)
    return schedule(c, message, event, getattr(user, "id", None), db, premium)
