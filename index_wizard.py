"""Parse channel references and classify media for the authorized-channel indexer."""
import re
from urllib.parse import urlparse

MAX_MESSAGE_ID = 2_147_483_647
WIZARD_TTL = 600


def message_id(value):
    text = str(value)
    if not text.isascii() or not text.isdecimal() or len(text) > 10:
        raise ValueError("Invalid message ID")
    number = int(text)
    if not 1 <= number <= MAX_MESSAGE_ID:
        raise ValueError("Invalid message ID")
    return number


def parse_channel_link(value):
    parsed = urlparse(value.strip())
    if (parsed.scheme != "https" or parsed.netloc.lower() not in ("t.me", "telegram.me")
            or parsed.fragment or parsed.username or parsed.password):
        raise ValueError("Use a Telegram channel message link")
    parts = parsed.path.strip("/").split("/")
    if len(parts) == 3 and parts[0] == "c" and re.fullmatch(r"[1-9][0-9]{0,15}", parts[1]):
        return int("-100" + parts[1]), message_id(parts[2])
    if len(parts) == 3 and parts[0] == "s":
        parts = parts[1:]
    if len(parts) == 2 and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,31}", parts[0]):
        return "@" + parts[0], message_id(parts[1])
    raise ValueError("Use a channel post link, not a channel or invite link")


def parse_reference(message):
    origin = getattr(message, "forward_origin", None)
    chat = getattr(origin, "chat", None)
    if chat is not None and getattr(chat, "type", None) == "channel":
        return int(chat.id), message_id(origin.message_id)
    value = getattr(message, "text", None)
    if value:
        return parse_channel_link(value)
    raise ValueError("Forward a channel post or send its link")


def first_after_skip(value, last):
    if not isinstance(value, str):
        value = str(value)
    value = value.strip()
    if not value.isascii() or not value.isdecimal() or len(value) > 10:
        raise ValueError("Skip must be a whole number")
    skip = int(value)
    if not 0 <= skip < last:
        raise ValueError("Skip must be less than last message ID")
    return skip + 1


def classify_message(message):
    """Return (status, media, kind); only MP4/MKV channel files are indexed."""
    if message is None or getattr(message, "empty", False):
        return "missing", None, None
    if getattr(message, "has_protected_content", False):
        return "unsupported", None, None
    video = getattr(message, "video", None)
    document = getattr(message, "document", None)
    media = video or document
    if media is None:
        other = getattr(message, "media", None) or any(getattr(message, k, None) for k in ("audio", "photo", "animation", "voice", "sticker", "video_note"))
        return ("unsupported" if other else "nonmedia"), None, None
    mime = (getattr(media, "mime_type", None) or "").casefold()
    name = (getattr(media, "file_name", None) or "").casefold()
    if mime not in ("video/mp4", "video/x-matroska") and not name.endswith((".mp4", ".mkv")):
        return "unsupported", None, None
    return "supported", media, "video" if video else "document"
