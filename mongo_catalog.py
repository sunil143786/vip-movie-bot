"""Mongo-only new catalogue records. PostgreSQL remains the access authority.

No connection is opened at import, and no credentials are logged. Mongo IDs
reserve the top part of the existing 18-digit Telegram file-link namespace.
"""
import hashlib
import os
import re
from threading import Lock

from search_filters import FILTERS, PAGE_SIZE, build_where, pattern_for, lookup_spelling

ID_MIN = 900_000_000_000_000_000
ID_RANGE = 100_000_000_000_000_000
FIELDS = ("name", "description", "file_id", "kind", "access", "unique_file_id",
          "file_size", "thumbnail_file_id")
_client = None
_collection = None
_lock = Lock()


class MongoUnavailable(RuntimeError):
    pass


def configured():
    return bool(os.getenv("MONGODB_URI", "").strip())


def is_mongo_id(value):
    return isinstance(value, int) and ID_MIN <= value < ID_MIN + ID_RANGE


def file_id(unique):
    # Stable links across restarts; collisions are rejected by the upsert filter.
    return ID_MIN + int.from_bytes(hashlib.sha256(unique.encode()).digest()[:16], "big") % ID_RANGE


def collection():
    global _client, _collection
    with _lock:
        if _collection is not None:
            return _collection
        try:
            from pymongo import MongoClient
            uri = os.environ["MONGODB_URI"].strip()
            db = os.getenv("MONGODB_DB_NAME", "jk_movies").strip()
            owner = os.environ["BOT_TOKEN"].split(":", 1)[0]
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,50}", db) or not owner.isascii() or not owner.isdecimal():
                raise ValueError("Invalid database configuration")
            if not uri.startswith(("mongodb://", "mongodb+srv://")):
                raise ValueError("Invalid URI")
            # Single small Koyeb process (512 MiB, three search slots plus indexing).
            # Keep one lazy client; at most eight pool sockets per server, no idle minimum.
            client = MongoClient(uri, tls=True, tlsAllowInvalidCertificates=False,
                                 tlsAllowInvalidHostnames=False, maxPoolSize=8,
                                 minPoolSize=0, serverSelectionTimeoutMS=5000,
                                 connectTimeoutMS=5000, socketTimeoutMS=15000,
                                 waitQueueTimeoutMS=5000)
            _client = client
            # Keep each Telegram bot's file IDs isolated even on a shared cluster.
            _collection = client[db]["catalogue_" + owner]
            return _collection
        except Exception as exc:
            raise MongoUnavailable("MongoDB configuration or connection unavailable") from None


def count():
    try:
        return collection().count_documents({}, maxTimeMS=5000)
    except Exception:
        raise MongoUnavailable("MongoDB count unavailable") from None


def write_batch(sql, values, channel=None):
    """Do not write to Neon. Check its known unique IDs once per batch.

    Upserts are idempotent; replay after a lost acknowledgement is safe. A
    failed legacy duplicate check aborts, rather than silently reindexing.
    Returns the IDs inserted by this call only.
    """
    if not values:
        return []
    records = {}
    for value in values:
        row = dict(zip(FIELDS, value, strict=True))
        unique = row["unique_file_id"]
        if not isinstance(unique, str) or not unique or not row["file_id"] or not row["name"]:
            raise ValueError("Missing file metadata")
        row["name"] = str(row["name"])[:500]
        row["description"] = str(row["description"] or "")[:4096]
        row["search_text"] = row["name"] + " " + row["description"]
        row["_id"] = file_id(unique)
        if channel is not None:
            row["source_channel"] = int(channel)
        records.setdefault(unique, row)
    # A read, not a write, against the old indexed data.
    old = {row[0] for row in sql("SELECT unique_file_id FROM catalogue WHERE unique_file_id=ANY(%s)", (list(records),))}
    candidates = [row for uid, row in records.items() if uid not in old]
    if not candidates:
        return []
    try:
        from pymongo import UpdateOne
        ops = [UpdateOne({"_id": r["_id"], "unique_file_id": r["unique_file_id"]},
                         {"$setOnInsert": r}, upsert=True) for r in candidates]
        result = collection().bulk_write(ops, ordered=False)
        return [int(value) for value in result.upserted_ids.values()]
    except Exception:
        # Never expose a URI, raw driver details, filename or credentials.
        # An ID collision causes a duplicate key error rather than overwriting data.
        raise MongoUnavailable("MongoDB batch save failed; checkpoint retained") from None


def lookup(value):
    if not is_mongo_id(value):
        return None
    try:
        return collection().find_one({"_id": value}, max_time_ms=5000)
    except Exception:
        raise MongoUnavailable("MongoDB file lookup unavailable") from None


def remove(value):
    if not is_mongo_id(value):
        return False
    try:
        return bool(collection().delete_one({"_id": value}).deleted_count)
    except Exception:
        raise MongoUnavailable("MongoDB delete unavailable") from None


def mongo_filter(mode, name, selections, strict=False):
    # Equivalent literal and filter matching to the old SQL catalogue.
    if mode not in ("all", "free", "vip"):
        raise ValueError("Invalid mode")
    clauses = []
    if mode != "all":
        clauses.append({"access": mode})
    for term in re.findall(r"[^\W_]+", name.casefold())[:12]:
        if len(term) >= 3 and len(set(term)) == 1 and term.isalpha():
            clauses.append({"name": {"$regex": r"(^|[^[:alnum:]])" + re.escape(term) + r"([^[:alnum:]]|$)", "$options": "i"}})
        else:
            literal = {"$regex": re.escape(term), "$options": "i"}
            clauses.append({"$or": [{"name": literal}, {"description": literal}]})
    for kind, (field, _, _) in FILTERS.items():
        val = selections.get(field, "all")
        if val != "all":
            clauses.append({"search_text": {"$regex": pattern_for(kind, val), "$options": "i"}})
    if strict:
        clauses.extend([{"file_id": {"$nin": [None, ""]}}, {"kind": {"$in": ["video", "document"]}}])
    return {"$and": clauses} if clauses else {}


def _count_matches(query):
    try:
        return collection().count_documents(query, maxTimeMS=5000)
    except Exception:
        raise MongoUnavailable("MongoDB search count unavailable") from None


def _page(query, offset, limit):
    if limit <= 0:
        return []
    try:
        cursor = collection().find(query, {"name": 1, "file_size": 1}).sort("_id", -1).skip(offset).limit(limit).max_time_ms(5000)
        return [(r["_id"], r.get("name"), r.get("file_size")) for r in cursor]
    except Exception:
        raise MongoUnavailable("MongoDB search unavailable") from None


def hybrid_search(sql, mode, name, page, selections, strict=False, suggest=True):
    """Mongo pages first, then existing Neon pages, with exact combined count."""
    def criteria(query_name):
        where, args = build_where(mode, query_name, selections)
        if strict:
            where += " AND file_id IS NOT NULL AND file_id<>'' AND kind IN ('video','document')"
        mongo = mongo_filter(mode, query_name, selections, strict)
        mongo_total = _count_matches(mongo)
        neon_total = sql("SELECT COUNT(*) FROM catalogue WHERE " + where, args)[0][0]
        return mongo, mongo_total, where, args, neon_total

    mongo, mongo_total, where, args, neon_total = criteria(name)
    corrected, suggestions = "", []
    total = mongo_total + neon_total
    terms = re.findall(r"[^\W_]+", name.casefold())[:12]
    # Preserve old spelling correction, without claiming Mongo fuzzy matching.
    if suggest and not strict and not total and all(v == "all" for v in selections.values()) and terms and len("".join(terms)) >= 3:
        fixed, suggestions = lookup_spelling(sql, mode, terms, group=suggest=="group")
        if fixed:
            alternate = criteria(fixed)
            if alternate[1] + alternate[4]:
                corrected = fixed
                mongo, mongo_total, where, args, neon_total = alternate
                total = mongo_total + neon_total
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    offset = page * PAGE_SIZE
    take_mongo = max(0, min(PAGE_SIZE, mongo_total - offset))
    rows = _page(mongo, offset, take_mongo)
    neon_take = PAGE_SIZE - take_mongo
    neon_offset = max(0, offset - mongo_total)
    if neon_take and neon_offset < neon_total:
        rows += sql("SELECT id,name,file_size FROM catalogue WHERE " + where + " ORDER BY id DESC LIMIT %s OFFSET %s",
                    args + [neon_take, neon_offset])
    return total, pages, page, rows, corrected, suggestions
