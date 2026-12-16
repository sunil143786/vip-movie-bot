"""Optional Biisal-compatible AUTH_CHANNEL configuration for Force Subscribe.

Environment configuration manages one chat. Existing manually configured chats
remain intact; explicit /fsuboff is retained until the environment changes.
"""
import hashlib
import os
import re
from urllib.parse import urlparse


class FsubConfigError(ValueError):
    pass


def channel_id(value):
    raw=str(value).strip()
    if not re.fullmatch(r"-[0-9]{1,19}",raw):
        raise FsubConfigError("Use a negative Telegram channel/group ID (e.g. -1001234567890).")
    cid=int(raw)
    if not -(2**63)<=cid<0:
        raise FsubConfigError("Invalid Telegram chat ID.")
    return cid


def join_link(value):
    link=value.strip()
    try:
        parsed=urlparse(link)
    except ValueError as exc:
        raise FsubConfigError("Use a valid https://t.me/ join link.") from exc
    if (parsed.scheme!="https" or parsed.netloc.lower()!="t.me" or parsed.params
            or parsed.query or parsed.fragment or not re.fullmatch(
            r"/(?:\+[A-Za-z0-9_-]+|joinchat/[A-Za-z0-9_-]+|[A-Za-z][A-Za-z0-9_]{3,31})/?",parsed.path)):
        raise FsubConfigError("Use a Telegram https://t.me/username or private invite link.")
    return link


def environment(environ=None):
    env=os.environ if environ is None else environ
    raw_id=env.get("AUTH_CHANNEL","").strip()
    raw_link=env.get("AUTH_CHANNEL_LINK","").strip()
    if not raw_id:
        if raw_link:
            raise FsubConfigError("Set AUTH_CHANNEL to the chat ID along with AUTH_CHANNEL_LINK.")
        return None
    cid=channel_id(raw_id)
    link=join_link(raw_link) if raw_link else None
    signature=hashlib.sha256(f"{cid}\n{link or ''}".encode()).hexdigest()
    return cid,link,signature


async def resolve(bot,cid,link=None,cached=None):
    """Validate the bot's chat permissions, then select a genuine join URL."""
    try:
        chat=await bot.get_chat(cid)
        member=await bot.get_chat_member(cid,bot.id)
    except Exception:
        raise FsubConfigError("Cannot access the chat. Check AUTH_CHANNEL and make the bot an admin.") from None
    if chat.type not in ("channel","supergroup","group") or member.status not in ("administrator","creator"):
        raise FsubConfigError("Make this bot an administrator in the channel or group.")
    if link:
        # Private invite hashes cannot be looked up by the Bot API. An admin
        # supplies the correct private invite for the verified numeric chat ID.
        path=urlparse(link).path.strip("/")
        if not path.startswith(("+","joinchat/")):
            names={name.lower() for name in (getattr(chat,"username",None),*(getattr(chat,"active_usernames",None) or ())) if isinstance(name,str)}
            if path.lower() not in names:
                try:
                    public=await bot.get_chat("@"+path)
                    if public.id!=cid:
                        raise ValueError()
                except Exception:
                    raise FsubConfigError("The public invite link and channel ID do not match.") from None
        return link
    username=getattr(chat,"username",None)
    if username:
        return join_link("https://t.me/"+username)
    if cached:
        return join_link(cached)
    # Do not export/replace the existing primary link. Generate a new,
    # additional direct-join link only when one is needed.
    try:
        invite=await bot.create_chat_invite_link(cid,name="Force Subscribe",creates_join_request=False)
        return join_link(invite.invite_link)
    except Exception:
        raise FsubConfigError("Allow the bot to invite users, or set AUTH_CHANNEL_LINK to a valid invite.") from None


async def sync_environment(bot,query,environ=None):
    """Atomically replace only the environment-owned chat, never other chats."""
    conf=environment(environ)
    if conf is None:
        await query(
            "WITH removed AS (DELETE FROM fsub_channels WHERE env_managed RETURNING id), "
            "cleared AS (DELETE FROM fsub_requests WHERE channel IN (SELECT id FROM removed)), "
            "reset AS (DELETE FROM fsub_env_state WHERE id=1) "
            "UPDATE fsub_settings SET enabled=FALSE WHERE id=1 AND NOT EXISTS "
            "(SELECT 1 FROM fsub_channels WHERE NOT env_managed)")
        return "No AUTH_CHANNEL configured. Existing manual chat settings retained."
    cid,explicit,signature=conf
    rows=await query("SELECT e.signature,c.link FROM fsub_env_state e JOIN fsub_channels c ON c.id=%s AND c.env_managed WHERE e.id=1",(cid,))
    unchanged=bool(rows and rows[0][0]==signature)
    cached=rows[0][1] if unchanged and not explicit else None
    link=await resolve(bot,cid,explicit,cached)
    await query(
        "WITH removed AS (DELETE FROM fsub_channels WHERE env_managed AND id<>%s RETURNING id), "
        "cleared AS (DELETE FROM fsub_requests WHERE channel IN (SELECT id FROM removed)), "
        "saved AS (INSERT INTO fsub_channels(id,link,env_managed) VALUES (%s,%s,TRUE) "
        "ON CONFLICT(id) DO UPDATE SET link=EXCLUDED.link,env_managed=TRUE RETURNING id), "
        "recorded AS (INSERT INTO fsub_env_state(id,signature) VALUES (1,%s) "
        "ON CONFLICT(id) DO UPDATE SET signature=EXCLUDED.signature) "
        "UPDATE fsub_settings SET enabled=CASE WHEN %s THEN TRUE ELSE enabled END WHERE id=1",
        (cid,cid,link,signature,not unchanged))
    return f"AUTH_CHANNEL {cid} configured successfully."
