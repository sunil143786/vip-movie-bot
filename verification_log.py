"""Website-only live verification counters; never sends Telegram messages."""
def setup(sql):
    sql("CREATE TABLE IF NOT EXISTS web_verification_summary (id INT PRIMARY KEY CHECK(id=1), day BIGINT NOT NULL, day_count BIGINT NOT NULL, total BIGINT NOT NULL, last_name TEXT NOT NULL, last_member_id TEXT NOT NULL, last_at BIGINT NOT NULL, last_expiry BIGINT NOT NULL)")

# Called only after a website verification token is consumed, in the same transaction.
COUNT_CTE=(
    "counted AS (INSERT INTO web_verification_summary(id,day,day_count,total,last_name,last_member_id,last_at,last_expiry) "
    "SELECT 1,%s,1,1,%s,%s,%s,v.expiry FROM verified v WHERE TRUE "
    "ON CONFLICT(id) DO UPDATE SET total=web_verification_summary.total+1,"
    "day_count=CASE WHEN EXCLUDED.day>web_verification_summary.day THEN 1 WHEN EXCLUDED.day=web_verification_summary.day THEN web_verification_summary.day_count+1 ELSE web_verification_summary.day_count END,"
    "day=GREATEST(web_verification_summary.day,EXCLUDED.day),last_name=EXCLUDED.last_name,"
    "last_member_id=EXCLUDED.last_member_id,last_at=EXCLUDED.last_at,last_expiry=EXCLUDED.last_expiry RETURNING id)"
)

def clean(value,limit=100):
    return " ".join(str(value or "").split())[:limit] or "Member"

def count_args(name,member_id,now):
    return ((now+19800)//86400,clean(name),clean(member_id,40),now)

async def summary(db,now):
    rows=await db("SELECT day,day_count,total,last_name,last_member_id,last_at,last_expiry FROM web_verification_summary WHERE id=1")
    if not rows:return {"today":0,"total":0,"latest":None}
    day,today,total,name,member_id,at,expiry=rows[0]
    return {"today":int(today) if day==(now+19800)//86400 else 0,"total":int(total),
            "latest":{"username":name,"id":member_id,"verified_at":int(at),"expiry":int(expiry)}}
