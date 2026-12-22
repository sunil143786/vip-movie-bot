"""Owner-confirmed redeploy of the current Koyeb service; no arbitrary targets."""
import os
import secrets
import time
import uuid

import httpx

PREFIX = "kdeploy:"
PENDING = "_koyeb_deploy_pending"
COOLDOWN = "_koyeb_deploy_cooldown"
CONFIRM_SECONDS = 60
COOLDOWN_SECONDS = 300
API_BASE = "https://app.koyeb.com/v1/services/"


def owner_private(update, primary_owner, clone_mode):
    user = update.effective_user
    chat = update.effective_chat
    return bool(not clone_mode and user and chat and user.id == primary_owner
                and chat.type == "private" and chat.id == user.id)


def config():
    """Secrets are never returned in Telegram messages or written to logs."""
    token = os.getenv("KOYEB_API_TOKEN", "").strip()
    service = os.getenv("KOYEB_SERVICE_ID", "").strip()
    if not token or not token.isascii() or any(ord(ch) < 33 or ord(ch) > 126 for ch in token):
        return None
    try:
        service = str(uuid.UUID(service))
    except (ValueError, AttributeError):
        return None
    return token, service


def remaining(bot_data, now=None):
    now = time.monotonic() if now is None else now
    return max(0, int(bot_data.get(COOLDOWN, 0) - now + 0.999))


def issue(user_data, now=None):
    now = time.monotonic() if now is None else now
    nonce = secrets.token_urlsafe(12)
    user_data[PENDING] = (nonce, now + CONFIRM_SECONDS)
    return nonce


def consume(user_data, data, now=None):
    """Consume a valid decision exactly once, including cancellations."""
    now = time.monotonic() if now is None else now
    fields = data.split(":")
    if len(fields) != 3 or fields[0] != PREFIX[:-1] or fields[1] not in ("go", "cancel"):
        return None
    pending = user_data.get(PENDING)
    if not pending:
        return None
    nonce, deadline = pending
    if now >= deadline:
        user_data.pop(PENDING, None)
        return None
    if not secrets.compare_digest(fields[2].encode(), nonce.encode()):
        return None
    user_data.pop(PENDING, None)
    return fields[1]


def reserve(bot_data, now=None):
    """Before any await: reject duplicate requests and throttle uncertain outcomes."""
    now = time.monotonic() if now is None else now
    if now < bot_data.get(COOLDOWN, 0):
        return False
    bot_data[COOLDOWN] = now + COOLDOWN_SECONDS
    return True


async def trigger(credentials, *, transport=None):
    token, service = credentials
    # Validate target even if supplied by a caller instead of config().
    service = str(uuid.UUID(service))
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(12.0, connect=5.0), follow_redirects=False,
            trust_env=False, transport=transport
        ) as client:
            response = await client.post(
                API_BASE + service + "/redeploy",
                headers={"Authorization": "Bearer " + token},
                json={"skip_build": False},
            )
    except httpx.HTTPError:
        # The request may have been accepted despite a network error. Do not retry.
        return "uncertain", None
    if 200 <= response.status_code < 300:
        return "accepted", response.status_code
    if response.status_code >= 500:
        return "uncertain", response.status_code
    return "rejected", response.status_code
