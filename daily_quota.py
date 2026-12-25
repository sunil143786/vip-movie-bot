"""Daily free-user media delivery allowance, atomically enforced in PostgreSQL."""
import time

LIMIT=15
# India Standard Time is UTC+05:30 year-round.
def day(now=None):
    return (int(time.time() if now is None else now)+19800)//86400

def setup(sql):
    sql("CREATE TABLE IF NOT EXISTS daily_file_quota (uid BIGINT NOT NULL, day BIGINT NOT NULL, used INTEGER NOT NULL CHECK(used BETWEEN 0 AND 15), PRIMARY KEY(uid,day))")
    sql("CREATE INDEX IF NOT EXISTS daily_file_quota_day ON daily_file_quota(day)")

async def reserve(db,uid,today):
    # Single statement protects across concurrent requests and instances.
    rows=await db("INSERT INTO daily_file_quota(uid,day,used) VALUES (%s,%s,1) "
                  "ON CONFLICT(uid,day) DO UPDATE SET used=daily_file_quota.used+1 "
                  "WHERE daily_file_quota.used<%s RETURNING used",(uid,today,LIMIT))
    return rows[0][0] if rows else None

async def refund(db,uid,today):
    await db("UPDATE daily_file_quota SET used=GREATEST(used-1,0) WHERE uid=%s AND day=%s",(uid,today))

async def remaining(db,uid):
    rows=await db("SELECT used FROM daily_file_quota WHERE uid=%s AND day=%s",(uid,day()))
    return max(0,LIMIT-(rows[0][0] if rows else 0))

def definite_rejection(err):
    # A transport failure might have delivered the file; do not refund it.
    try:
        from telegram.error import BadRequest, Forbidden, RetryAfter
    except ImportError:
        return False
    return isinstance(err,(BadRequest,Forbidden,RetryAfter))
