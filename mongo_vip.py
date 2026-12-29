"""Durable, idempotent VIP projection to the owner's configured MongoDB.

The PostgreSQL members row remains authoritative for access and financial
transactions until a separately tested cutover. Never grant access from this
possibly delayed projection. Only Telegram UID, expiry and revocation state
are replicated (no receipt/payment secrets).
"""
import asyncio
import logging
import os

import mongo_catalog

BATCH_SIZE = 100
IDLE_SECONDS = 60
MAX_RETRY_SECONDS = 300

# Create the trigger and seed in the same PostgreSQL transaction. All the
# existing grant, renewal, coupon, gift, refund/revoke and website SQL paths
# continue to commit atomically with the outbox, without rewriting payments.
SETUP_SQL = """
CREATE TABLE IF NOT EXISTS mongo_vip_outbox (
    uid BIGINT PRIMARY KEY,
    expiry BIGINT NOT NULL,
    revoked BOOLEAN NOT NULL,
    revision BIGINT NOT NULL DEFAULT 1,
    synced_revision BIGINT NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS mongo_vip_pending_idx ON mongo_vip_outbox(uid)
    WHERE synced_revision < revision;

CREATE OR REPLACE FUNCTION jk_enqueue_mongo_vip()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        INSERT INTO mongo_vip_outbox(uid, expiry, revoked)
        VALUES (OLD.id, 0, TRUE)
        ON CONFLICT(uid) DO UPDATE SET expiry=0, revoked=TRUE,
            revision=mongo_vip_outbox.revision+1;
        RETURN OLD;
    END IF;

    IF TG_OP = 'UPDATE' THEN
        IF OLD.id = NEW.id AND OLD.expiry IS NOT DISTINCT FROM NEW.expiry THEN
            RETURN NEW;
        END IF;
        IF OLD.id IS DISTINCT FROM NEW.id THEN
            INSERT INTO mongo_vip_outbox(uid, expiry, revoked)
            VALUES (OLD.id, 0, TRUE)
            ON CONFLICT(uid) DO UPDATE SET expiry=0, revoked=TRUE,
                revision=mongo_vip_outbox.revision+1;
        END IF;
    END IF;

    INSERT INTO mongo_vip_outbox(uid, expiry, revoked)
    VALUES (NEW.id, COALESCE(NEW.expiry,0), FALSE)
    ON CONFLICT(uid) DO UPDATE SET expiry=EXCLUDED.expiry,
        revoked=FALSE, revision=mongo_vip_outbox.revision+1;
    RETURN NEW;
END;
$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgname='jk_mongo_vip_members_sync'
          AND tgrelid='members'::regclass AND NOT tgisinternal
    ) THEN
        CREATE TRIGGER jk_mongo_vip_members_sync
        AFTER INSERT OR UPDATE OR DELETE ON members
        FOR EACH ROW EXECUTE FUNCTION jk_enqueue_mongo_vip();
    END IF;
END;
$$;

-- Existing VIP expiry is preserved verbatim. Existing revision/tombstone
-- rows are never replaced by this seed during subsequent deploys.
INSERT INTO mongo_vip_outbox(uid, expiry, revoked)
SELECT id, COALESCE(expiry,0), FALSE FROM members
ON CONFLICT(uid) DO NOTHING;
"""

PENDING_SQL = (
    "SELECT uid,expiry,revoked,revision FROM mongo_vip_outbox "
    "WHERE synced_revision<revision ORDER BY uid LIMIT %s"
)
ACK_SQL = (
    "UPDATE mongo_vip_outbox o SET synced_revision=GREATEST(o.synced_revision,a.rev) "
    "FROM unnest(%s::bigint[],%s::bigint[]) AS a(uid,rev) "
    "WHERE o.uid=a.uid AND a.rev<=o.revision"
)


def setup(sql):
    sql(SETUP_SQL)


def collection():
    # Reuse the same TLS client and bot-specific database namespace.
    base = mongo_catalog.collection()
    owner = os.environ["BOT_TOKEN"].split(":", 1)[0]
    return base.database["vip_" + owner]


def update_document(expiry, revoked, revision):
    # A delayed retry or overlapping deployment must never resurrect an
    # older expiry after a renewal/revocation or apply a grant twice.
    newer = {"$lt": [{"$ifNull": ["$revision", 0]}, revision]}
    return [{"$set": {
        "expiry": {"$cond": [newer, expiry, "$expiry"]},
        "revoked": {"$cond": [newer, revoked, "$revoked"]},
        "revision": {"$cond": [newer, revision, "$revision"]},
    }}]


def write_rows(rows):
    if not rows:
        return
    try:
        from pymongo import UpdateOne
        operations = [
            UpdateOne({"_id": int(uid)}, update_document(int(expiry), bool(revoked), int(revision)), upsert=True)
            for uid, expiry, revoked, revision in rows
        ]
        result = collection().bulk_write(operations, ordered=False)
        if not result.acknowledged:
            raise RuntimeError("unacknowledged")
    except Exception:
        raise mongo_catalog.MongoUnavailable("MongoDB VIP synchronization unavailable") from None


async def sync_once(db, writer=write_rows):
    rows = await db(PENDING_SQL, (BATCH_SIZE,))
    if not rows:
        return 0
    # Mongo failure must leave all revisions pending for retry. A failed
    # acknowledgement in SQL is also safe: Mongo update is idempotent.
    await asyncio.to_thread(writer, rows)
    await db(ACK_SQL, ([r[0] for r in rows], [r[3] for r in rows]))
    return len(rows)


async def worker(app, db):
    delay = IDLE_SECONDS
    while True:
        try:
            copied = await sync_once(db)
            app.bot_data["_mongo_vip_sync_state"] = "Synced" if copied < BATCH_SIZE else "Syncing"
            delay = IDLE_SECONDS
            await asyncio.sleep(1 if copied == BATCH_SIZE else IDLE_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception:
            if app.bot_data.get("_mongo_vip_sync_state") != "Waiting to retry":
                logging.warning("MongoDB VIP synchronization waiting; payment records retained")
            app.bot_data["_mongo_vip_sync_state"] = "Waiting to retry"
            await asyncio.sleep(delay)
            delay = min(MAX_RETRY_SECONDS, delay * 2)


def active_count(now):
    try:
        return collection().count_documents({"revoked": False, "expiry": {"$gt": int(now)}}, maxTimeMS=5000)
    except Exception:
        raise mongo_catalog.MongoUnavailable("MongoDB VIP count unavailable") from None
