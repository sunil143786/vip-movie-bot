"""Persistent, opt-in group and private-chat message cleanup."""
import logging
import time
from contextlib import contextmanager
from contextvars import ContextVar

# Scope the exception to the current welcome send, not other requests.
_KEEP_WELCOME = ContextVar("keep_welcome", default=False)


@contextmanager
def keep_welcome():
    token = _KEEP_WELCOME.set(True)
    try:
        yield
    finally:
        _KEEP_WELCOME.reset(token)

QUEUE_SQL = (
    "INSERT INTO pending_deletes(chat,message,due) "
    "SELECT %s,%s,%s+minutes*60 FROM delete_settings WHERE id=1 AND enabled "
    "AND (%s OR (COALESCE((SELECT enabled FROM filter_groups WHERE id=%s),TRUE) "
    "AND NOT EXISTS (SELECT 1 FROM index_channels WHERE id=%s))) "
    "ON CONFLICT DO NOTHING"
)
# Search-specific cleanup is fixed, including a restart-safe sticker fallback.
GROUP_SEARCH_SECONDS = 600
GROUP_SEARCH_SQL = (
    "INSERT INTO pending_deletes(chat,message,due,group_search) "
    "SELECT %s,m.id,m.due,TRUE FROM unnest(%s::bigint[],%s::bigint[]) AS m(id,due) "
    "WHERE NOT EXISTS (SELECT 1 FROM index_channels WHERE id=%s) "
    "ON CONFLICT(chat,message) DO UPDATE SET due=CASE WHEN pending_deletes.group_search "
    "THEN LEAST(pending_deletes.due,EXCLUDED.due) ELSE EXCLUDED.due END,group_search=TRUE "
    "RETURNING message"
)
# Private input and legacy explicitly opted-in groups keep their prior cleanup
# policy; automatically enabled groups schedule only actual matches and bot replies.
MEMBER_QUEUE_SQL = QUEUE_SQL.replace(
    "COALESCE((SELECT enabled FROM filter_groups WHERE id=%s),TRUE)",
    "EXISTS (SELECT 1 FROM filter_groups WHERE id=%s AND enabled AND delete_members)"
)
# Limit inbound cleanup to member content (not service/payment messages).
CONTENT_FIELDS = (
    "text", "photo", "video", "document", "audio", "voice", "animation",
    "video_note", "sticker", "contact", "location", "venue", "poll", "dice",
    "game", "paid_media", "story",
)


def excluded_chats(*values):
    ids = set()
    for value in values:
        try:
            ids.add(int(value))
        except (ValueError, TypeError):
            pass
    return frozenset(ids)


async def queue_message(db, message, excluded=frozenset(), member_content=False):
    chat = getattr(message, "chat", None)
    chat_id = getattr(chat, "id", None)
    chat_type = getattr(chat, "type", None)
    msg_id = getattr(message, "message_id", None)
    if chat_type not in ("private", "group", "supergroup"):
        return
    if not isinstance(chat_id, int) or chat_id in excluded or not isinstance(msg_id, int) or msg_id <= 0:
        return
    try:
        await db(MEMBER_QUEUE_SQL if member_content else QUEUE_SQL, (chat_id, msg_id, int(time.time()), chat_type == "private", chat_id, chat_id))
    except Exception:
        # A cleanup database error must never cause a successful send to be retried.
        logging.warning("Chat auto-delete scheduling failed")


async def queue_group_search(db, query, result, excluded=frozenset()):
    """Queue only a sent group result and its actual, human search message."""
    chat = getattr(query, "chat", None)
    chat_id = getattr(chat, "id", None)
    if getattr(chat, "type", None) not in ("group", "supergroup"):
        return
    if not isinstance(chat_id, int) or chat_id in excluded:
        return
    result_chat = getattr(getattr(result, "chat", None), "id", None)
    result_id = getattr(result, "message_id", None)
    if result_chat != chat_id or not isinstance(result_id, int) or result_id <= 0:
        return
    ids = [result_id]
    author = getattr(query, "from_user", None)
    query_id = getattr(query, "message_id", None)
    if (author is not None and not getattr(author, "is_bot", False)
            and not getattr(query, "sender_chat", None)
            and not getattr(query, "is_automatic_forward", False)
            and isinstance(query_id, int) and query_id > 0 and query_id != result_id):
        ids.append(query_id)
    now = int(time.time())
    try:
        queued = await db(GROUP_SEARCH_SQL, (chat_id, ids, [now + GROUP_SEARCH_SECONDS] + [now] * (len(ids)-1), chat_id))
    except Exception:
        logging.exception("Group search auto-delete scheduling failed")
        queued = []
    # Delete the actual request immediately after delivering the result.
    # The durable due-now row is a retry if this Telegram call fails.
    if len(ids) > 1 and any(row[0] == query_id for row in (queued or [])):
        try:
            await query.delete(connect_timeout=2, read_timeout=3, write_timeout=3, pool_timeout=0.2)
        except Exception:
            logging.warning("Immediate search request delete failed; queued for retry")
        else:
            await forget_search_cleanup(db, chat_id, query_id)


async def forget_search_cleanup(db, chat_id, message_id):
    try:
        await db("DELETE FROM pending_deletes WHERE chat=%s AND message=%s AND group_search", (chat_id, message_id))
    except Exception:
        logging.debug("Search cleanup record retirement failed")


async def queue_search_sticker(db, message, excluded=frozenset(), seconds=20):
    """Keep the sticker cleanup independent of ordinary auto-delete settings."""
    chat = getattr(message, "chat", None)
    chat_id = getattr(chat, "id", None)
    message_id = getattr(message, "message_id", None)
    if getattr(chat, "type", None) not in ("private", "group", "supergroup"):
        return
    if not isinstance(chat_id, int) or chat_id in excluded or not isinstance(message_id, int) or message_id <= 0:
        return
    try:
        await db(GROUP_SEARCH_SQL, (chat_id, [message_id], [int(time.time()) + seconds], chat_id))
    except Exception:
        logging.warning("Search sticker fallback scheduling failed")


async def queue_group_welcome(db, message, excluded=frozenset()):
    """Set a fixed 120-second expiry for a new member's welcome only."""
    chat=getattr(message,"chat",None)
    chat_id=getattr(chat,"id",None)
    message_id=getattr(message,"message_id",None)
    if getattr(chat,"type",None) not in ("group","supergroup"):
        return
    if not isinstance(chat_id,int) or chat_id in excluded or not isinstance(message_id,int) or message_id<=0:
        return
    try:
        await db(
            "INSERT INTO pending_deletes(chat,message,due,welcome) "
            "SELECT %s,%s,%s,TRUE WHERE NOT EXISTS(SELECT 1 FROM index_channels WHERE id=%s) "
            "ON CONFLICT(chat,message) DO UPDATE SET due=EXCLUDED.due,welcome=TRUE,group_search=FALSE",
            (chat_id,message_id,int(time.time())+120,chat_id))
    except Exception:
        logging.warning("Group welcome auto-delete scheduling failed")


def incoming_handler(db, excluded=frozenset()):
    async def incoming(u, c):
        m = getattr(u, "message", None)
        author = getattr(m, "from_user", None)
        if m is None or author is None or getattr(author, "is_bot", False):
            return
        if getattr(m, "sender_chat", None) or getattr(m, "is_automatic_forward", False):
            return
        if getattr(m, "successful_payment", None) or getattr(m, "refunded_payment", None):
            return
        # Telegram does not allow deleting private dice within 24 hours.
        if getattr(m, "dice", None) and getattr(m.chat, "type", None) == "private":
            return
        if not any(getattr(m, field, None) for field in CONTENT_FIELDS):
            return
        await queue_message(db, m, excluded, member_content=True)
    return incoming


def make_bot(token, db, excluded=frozenset(), admin_id=None, base_class=None):
    if base_class is None:
        from telegram.ext import ExtBot
        base_class = ExtBot

    class CleanupBot(base_class):
        __slots__ = ()

    def wrap(method):
        async def send(self, *args, **kwargs):
            message = await getattr(super(CleanupBot, self), method)(*args, **kwargs)
            if method == "send_document" and getattr(getattr(message, "chat", None), "id", None) == admin_id:
                filename = kwargs.get("filename")
                if isinstance(filename, str) and filename.startswith("vip-backup-"):
                    return message
            if (_KEEP_WELCOME.get() and method in ("send_message","send_photo")
                    and getattr(getattr(message,"chat",None),"type",None)=="private"):
                return message
            await queue_message(db, message, excluded)
            return message
        return send

    for method in ("send_message", "send_photo", "send_video", "send_document",
                   "send_voice", "send_audio", "send_animation", "send_sticker", "send_video_note"):
        setattr(CleanupBot, method, wrap(method))
    # Payment invoices and index transport forwarding intentionally stay untouched.
    return CleanupBot(token=token)


async def drain_due(db, bot, excluded, permanent_errors):
    """Consume a bounded batch, grouping Telegram deletions by chat."""
    rows = await db(
        "SELECT p.chat,p.message,(p.welcome OR p.group_search OR (EXISTS(SELECT 1 FROM delete_settings WHERE id=1 "
        "AND enabled) "
        "AND (p.chat>0 OR COALESCE((SELECT enabled FROM filter_groups WHERE id=p.chat),TRUE)))) "
        "AND (p.chat>0 OR NOT EXISTS(SELECT 1 FROM index_channels WHERE id=p.chat)) "
        "FROM pending_deletes p WHERE p.due<=%s ORDER BY p.due LIMIT 100",
        (int(time.time()),),
    )
    groups, done = {}, []
    for chat, message, allowed in rows:
        if chat in excluded or not allowed:
            done.append((chat, message))
        else:
            groups.setdefault(chat, []).append(message)
    for chat, ids in groups.items():
        try:
            await bot.delete_messages(chat_id=chat, message_ids=ids)
            done.extend((chat, msg) for msg in ids)
        except permanent_errors:
            # One non-deletable message must not block the others in this chat.
            for msg in ids:
                try:
                    await bot.delete_message(chat_id=chat, message_id=msg)
                except permanent_errors as exc:
                    logging.warning("Auto-delete rejected (%s); check Delete Messages permission in group %s", type(exc).__name__, chat)
                except Exception:
                    continue
                done.append((chat, msg))
        except Exception:
            # Leave transient failures in PostgreSQL for the next poll.
            continue
    if done:
        chats, ids = zip(*done)
        await db(
            "DELETE FROM pending_deletes p USING unnest(%s::bigint[],%s::bigint[]) AS d(chat,message) "
            "WHERE p.chat=d.chat AND p.message=d.message",
            (list(chats), list(ids)),
        )

