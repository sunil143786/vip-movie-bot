"""Persistent, opt-out native Telegram media spoilers for catalogue delivery."""
SUPPORTED_KINDS = frozenset(("photo", "video"))


def setup(sql):
    sql("CREATE TABLE IF NOT EXISTS media_spoiler_settings (id INTEGER PRIMARY KEY, enabled BOOLEAN NOT NULL DEFAULT TRUE)")
    sql("INSERT INTO media_spoiler_settings (id,enabled) VALUES (1,TRUE) ON CONFLICT DO NOTHING")


def enabled(data):
    return (data or {}).get("media_spoilers_enabled", True)


async def load_settings(db, data):
    rows = await db("SELECT enabled FROM media_spoiler_settings WHERE id=1")
    data["media_spoilers_enabled"] = bool(rows[0][0]) if rows else True
    return data["media_spoilers_enabled"]


async def toggle(db, data):
    rows = await db("UPDATE media_spoiler_settings SET enabled=NOT enabled WHERE id=1 RETURNING enabled")
    data["media_spoilers_enabled"] = bool(rows[0][0])
    return data["media_spoilers_enabled"]


def send_kwargs(c, kind):
    """Only sendPhoto/sendVideo accept has_spoiler; never pass it to documents."""
    if kind not in SUPPORTED_KINDS:
        return {}
    return {"has_spoiler": enabled(getattr(c, "bot_data", None))}
