"""Small, permission-scoped member and owner tools for the authorized catalogue."""
import asyncio
import logging
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from telegram import InlineKeyboardButton as B, InlineKeyboardMarkup as M
from extras import utf16_limit

IST = ZoneInfo("Asia/Kolkata")
BACKUP_TABLES = ("ops_settings", "ops_day_counts", "ops_ratings", "ops_tickets", "ops_announcements", "ops_schedules")
SCHEMA = (
    "CREATE TABLE IF NOT EXISTS ops_settings (id INT PRIMARY KEY, welcome_notice BOOLEAN NOT NULL DEFAULT TRUE, health_alerts BOOLEAN NOT NULL DEFAULT TRUE)",
    "INSERT INTO ops_settings(id) VALUES (1) ON CONFLICT DO NOTHING",
    "CREATE TABLE IF NOT EXISTS ops_day_counts (day BIGINT PRIMARY KEY, deliveries BIGINT NOT NULL DEFAULT 0)",
    "CREATE TABLE IF NOT EXISTS ops_ratings (uid BIGINT PRIMARY KEY, rating INT NOT NULL CHECK(rating BETWEEN 1 AND 5), updated BIGINT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS ops_tickets (id BIGSERIAL PRIMARY KEY, uid BIGINT NOT NULL, status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','open','replied','closed','failed')), created BIGINT NOT NULL, updated BIGINT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS ops_tickets_uid ON ops_tickets(uid,created DESC)",
    "CREATE INDEX IF NOT EXISTS ops_tickets_status ON ops_tickets(status,updated DESC)",
    "CREATE TABLE IF NOT EXISTS ops_announcements (uid BIGINT PRIMARY KEY, enabled BOOLEAN NOT NULL DEFAULT TRUE, changed BIGINT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS ops_schedules (id BIGSERIAL PRIMARY KEY, body TEXT NOT NULL, due BIGINT NOT NULL, created BIGINT NOT NULL, status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','scheduled','running','done','cancelled')), cursor_uid BIGINT NOT NULL DEFAULT 0, attempted BIGINT NOT NULL DEFAULT 0, sent BIGINT NOT NULL DEFAULT 0)",
    "CREATE INDEX IF NOT EXISTS ops_schedules_due ON ops_schedules(status,due)",
    "ALTER TABLE ops_schedules ADD COLUMN IF NOT EXISTS media_kind TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE ops_schedules ADD COLUMN IF NOT EXISTS media_file_id TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE ops_schedules ADD COLUMN IF NOT EXISTS button_label TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE ops_schedules ADD COLUMN IF NOT EXISTS button_url TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE ops_schedules ADD COLUMN IF NOT EXISTS immediate BOOLEAN NOT NULL DEFAULT FALSE",
)

def setup(sql):
    for statement in SCHEMA:
        sql(statement)


async def load_settings(db, data):
    rows = await db("SELECT welcome_notice,health_alerts FROM ops_settings WHERE id=1")
    vals = rows[0] if rows else (True,True)
    data["ops_settings"] = dict(zip(("welcome_notice","health_alerts"),vals))
    return data["ops_settings"]


def private(u):
    return bool(getattr(u,"effective_user",None) and getattr(u,"effective_chat",None)
                and u.effective_chat.type=="private")


def valid_id(value):
    return bool(value.isascii() and value.isdecimal() and len(value)<=19 and 0<int(value)<=9223372036854775807)


def menu(lang="en"):
    from locale_ui import translated as tr
    return [
        [B(tr(lang,"⏯ Last File","⏯ पिछली फ़ाइल"),callback_data="ops:last"), B(tr(lang,"⭐ Recommended","⭐ सुझाव"),callback_data="ops:recommend")],
        [B(tr(lang,"🏆 Referral Rank","🏆 रेफ़रल रैंक"),callback_data="ops:leaderboard"), B(tr(lang,"⭐ Feedback","⭐ फ़ीडबैक"),callback_data="ops:feedback")],
        [B(tr(lang,"🎫 My Tickets","🎫 मेरे टिकट"),callback_data="ops:tickets"), B(tr(lang,"📢 Announcements","📢 घोषणाएँ"),callback_data="ops:announcements")],
    ]


async def notify_registration(c,admin,uid):
    """At most one private notification per minute, no user names or IDs."""
    data=getattr(c,"bot_data",None)
    if data is None or uid==admin or not data.get("ops_settings",{}).get("welcome_notice",True):
        return
    now=time.monotonic()
    previous=data.get("ops_last_welcome")
    if previous is not None and now-previous<60:
        return
    data["ops_last_welcome"]=now
    try:
        await c.bot.send_message(admin,"👋 A new member has started the bot. Welcome notifications are limited to one per minute.")
    except Exception:
        logging.warning("Welcome notification unavailable")


async def last_file(m,db,uid):
    rows=await db("SELECT c.id,c.name FROM vip_history h JOIN catalogue c ON c.id=h.movie_id "
                  "WHERE h.uid=%s AND h.seen_at>%s AND COALESCE((SELECT history FROM vip_user_settings WHERE uid=%s),TRUE) "
                  "ORDER BY h.seen_at DESC,c.id DESC LIMIT 1",(uid,int(time.time())-30*86400,uid))
    if not rows:
        await m.reply_text("⏯ No recent file in your private history. If history is off, it is not tracked.")
        return
    mid,name=rows[0]
    await m.reply_text("⏯ CONTINUE • LAST FILE\n\n"+(name or "File")[:250]+
                       "\nReopen your last delivered file. Playback position is not tracked.",
                       reply_markup=M([[B("📂 Reopen File",callback_data=f"movie:{mid}")]]))


async def recommendations(m,db,uid):
    now=int(time.time())
    rows=await db(
        "WITH popular AS (SELECT movie_id,count(*) AS score FROM movie_popularity WHERE day>=%s GROUP BY movie_id), "
        "recent AS (SELECT movie_id FROM vip_history WHERE uid=%s AND seen_at>%s "
        "AND COALESCE((SELECT history FROM vip_user_settings WHERE uid=%s),TRUE)), "
        "saved AS (SELECT movie_id FROM vip_watchlist WHERE uid=%s) "
        "SELECT c.id,c.name FROM catalogue c LEFT JOIN popular p ON p.movie_id=c.id "
        "WHERE c.file_id IS NOT NULL AND c.file_id<>'' AND c.kind IN ('video','document') "
        "AND NOT EXISTS(SELECT 1 FROM recent r WHERE r.movie_id=c.id) "
        "ORDER BY EXISTS(SELECT 1 FROM saved s WHERE s.movie_id=c.id) DESC,COALESCE(p.score,0) DESC,c.id DESC LIMIT 8",
        (now//86400-6,uid,now-30*86400,uid,uid))
    if not rows:
        await m.reply_text("No recommendations yet. Search the catalogue.")
        return
    await m.reply_text("⭐ RECOMMENDED FOR YOU\nSaved titles first, then popular catalogue files not in your enabled recent history. Access rules still apply.",
                       reply_markup=M([[B((name or "File")[:65],callback_data=f"movie:{mid}")] for mid,name in rows]))


async def leaderboard(m,db,uid):
    rows=await db("SELECT qualified FROM vip_referral_progress WHERE qualified>0 ORDER BY qualified DESC LIMIT 10")
    own=await db("SELECT qualified,1+(SELECT COUNT(*) FROM vip_referral_progress WHERE qualified>p.qualified) "
                 "FROM vip_referral_progress p WHERE uid=%s",(uid,))
    scores="\n".join(f"{1+sum(1 for earlier in rows[:i] if earlier[0]>r[0])}. Anonymous member • {r[0]} qualifying referrals" for i,r in enumerate(rows)) or "No qualifying referrals yet."
    mine=f"Your rank: {own[0][1]} • {own[0][0]}" if own else "Your rank: not yet ranked"
    await m.reply_text("🏆 REFERRAL LEADERBOARD\n\n"+scores+"\n\n"+mine+
                       "\nOnly scores are shown, not member identities.",
                       reply_markup=M([[B("🤝 Refer & Earn",callback_data="extra:refer")]]))


async def feedback_page(m,db,uid):
    rows=await db("SELECT rating FROM ops_ratings WHERE uid=%s",(uid,))
    previous=f"Your current rating: {rows[0][0]}/5. You can update it." if rows else "Choose a rating from 1 to 5."
    await m.reply_text("⭐ RATE THE BOT\n"+previous+"\nFor a written issue, use private Support.",
        reply_markup=M([[B(f"{i} ⭐",callback_data=f"ops:rate:{i}") for i in range(1,6)],
                       [B("📝 Written feedback / Support",callback_data="support")]]))


async def rate(m,db,uid,value):
    if value not in "12345" or len(value)!=1:
        return
    await db("INSERT INTO ops_ratings(uid,rating,updated) VALUES (%s,%s,%s) "
             "ON CONFLICT(uid) DO UPDATE SET rating=EXCLUDED.rating,updated=EXCLUDED.updated",
             (uid,int(value),int(time.time())))
    await m.reply_text(f"✅ Thank you! Your rating is {value}/5.")


async def create_ticket(db,uid):
    now=int(time.time())
    rows=await db("INSERT INTO ops_tickets(uid,created,updated) VALUES (%s,%s,%s) RETURNING id",(uid,now,now))
    return rows[0][0]


async def ticket_state(db,tid,previous,new):
    return await db("UPDATE ops_tickets SET status=%s,updated=%s WHERE id=%s AND status=ANY(%s) RETURNING id",
                    (new,int(time.time()),tid,list(previous)))


async def ticket_target(db,tid):
    rows=await db("SELECT uid FROM ops_tickets WHERE id=%s AND status IN ('pending','open','replied')",(tid,))
    return rows[0][0] if rows else None


async def tickets_page(m,db,uid=None):
    if uid is None:
        rows=await db("SELECT id,status,updated FROM ops_tickets WHERE status IN ('open','replied') ORDER BY updated DESC LIMIT 15")
        title="🎫 SUPPORT INBOX • OPEN / REPLIED"
        keys=[[B(f"#{tid} • {status.title()} • Reply",callback_data=f"adm:ops_ticketreply:{tid}"),
               B("Close",callback_data=f"adm:ops_ticketclose:{tid}")] for tid,status,_ in rows]
    else:
        rows=await db("SELECT id,status,updated FROM ops_tickets WHERE uid=%s AND status<>'pending' ORDER BY updated DESC LIMIT 15",(uid,))
        title="🎫 MY SUPPORT TICKETS"
        keys=[[B("➕ Create New Ticket",callback_data="support")],
              [B("🔄 Refresh",callback_data="ops:tickets"),B("🔙 Back",callback_data="advanced")]]
    lines="\n".join(f"#{tid} • {status.title()}" for tid,status,_ in rows) or "No tickets yet."
    guide=""
    if uid is not None:
        guide=(
            "\n\n📖 TICKET KAISE BANAYE? / HOW TO USE\n"
            "1. Create New Ticket button dabayein.\n"
            "2. Apni problem ek text message mein likh kar bhejein.\n"
            "3. Message admin ko privately milega. Send hone par ticket number milega.\n"
            "4. Admin ka jawab isi bot chat mein aayega. Refresh se status dekhein.\n\n"
            "📝 EXAMPLE MESSAGE\n"
            "Hello Admin, mera verification link open nahi ho raha hai. Please meri help karein.\n\n"
            "📌 TICKET STATUS\n"
            "Open — admin ka reply pending hai.\n"
            "Replied — admin ne isi chat mein reply bheja hai.\n"
            "Closed — ticket admin ne band kar diya hai.\n"
            "Failed — message admin tak nahi pahucha; kuch der baad naya ticket banayein.\n\n"
            "Follow-up ke liye New Ticket mein purana ticket number likhein. "
            "OTP, password ya card details kabhi na bhejein."
        )
    await m.reply_text(title+"\n\n"+lines+guide+"\n\nMessage text is relayed privately; only ticket status metadata is stored.",
                       reply_markup=M(keys) if keys else None)


async def record_delivery(db,uid,mid,day):
    # The same round trip preserves existing per-user/day popularity and increments a true delivery counter.
    await db("WITH popularity AS (INSERT INTO movie_popularity VALUES (%s,%s,%s) ON CONFLICT DO NOTHING) "
             "INSERT INTO ops_day_counts(day,deliveries) VALUES (%s,1) "
             "ON CONFLICT(day) DO UPDATE SET deliveries=ops_day_counts.deliveries+1",(mid,uid,day,day))


async def analytics(m,db):
    now=int(time.time())
    day=now//86400
    rows=await db("SELECT (SELECT count(*) FROM users),(SELECT count(*) FROM users WHERE joined_at>=%s),"
                  "(SELECT count(*) FROM members WHERE expiry>%s),(SELECT count(*) FROM catalogue),"
                  "(SELECT COALESCE(sum(searches),0) FROM vip_search_counts WHERE day>=%s),"
                  "(SELECT COALESCE(sum(deliveries),0) FROM ops_day_counts WHERE day>=%s),"
                  "(SELECT count(DISTINCT uid) FROM movie_popularity WHERE day>=%s),"
                  "(SELECT count(*) FROM ops_tickets WHERE status='open'),"
                  "(SELECT count(*) FROM ops_ratings),(SELECT COALESCE(round(avg(rating),2),0) FROM ops_ratings)",
                  ((day-6)*86400,now,day-6,day-6,day-6))
    users,new,vip,files,searches,deliveries,receivers,tickets,ratings,avg=rows[0]
    daily=await db("SELECT d.day,COALESCE(s.searches,0),COALESCE(f.deliveries,0) FROM generate_series(%s::bigint,%s::bigint) d(day) "
                   "LEFT JOIN vip_search_counts s ON s.day=d.day LEFT JOIN ops_day_counts f ON f.day=d.day ORDER BY d.day DESC",(day-6,day))
    report="\n".join(f"{datetime.fromtimestamp(d*86400,ZoneInfo('UTC')):%d %b}: {s} searches • {f} delivered" for d,s,f in daily)
    await m.reply_text(f"📊 ADVANCED ANALYTICS\nUsers: {users:,} • New (7 days): {new:,}\nActive VIP: {vip:,} • Files: {files:,}\n"
                       f"Searches (7 days): {searches:,}\nSuccessful member file sends (since this update): {deliveries:,}\n"
                       f"Unique file recipients (7 days): {receivers:,}\nOpen tickets: {tickets}\nRatings: {ratings} • Average: {avg}/5\n\nDaily (UTC):\n{report}\n\nFile sends are not measured browser downloads or playback.",
                       reply_markup=M([[B("🔄 Refresh",callback_data="adm:ops_analytics")]]))


async def duplicates(m,db):
    rows=await db("SELECT min(id),max(id),count(*),min(name) FROM catalogue WHERE file_id IS NOT NULL AND file_id<>'' "
                  "GROUP BY file_id HAVING count(*)>1 ORDER BY count(*) DESC,min(id) LIMIT 12")
    possible=await db("SELECT min(id),max(id),count(*),min(name) FROM catalogue WHERE file_size>0 AND name IS NOT NULL "
                      "GROUP BY lower(trim(name)),file_size HAVING count(*)>1 AND count(DISTINCT file_id)>1 "
                      "ORDER BY count(*) DESC,min(id) LIMIT 12")
    def lines(values):
        return "\n".join(f"• IDs {a} … {b} ({n} records): {utf16_limit(title or 'Untitled',70)}" for a,b,n,title in values) or "None found."
    await m.reply_text("🔍 DUPLICATE FILE MANAGER • REPORT ONLY\n"
                       "Exact repeated Telegram file IDs (up to 12 groups):\n"+lines(rows)+
                       "\n\nPossible matches by filename and size (not proof of identical media):\n"+lines(possible)+
                       "\n\nNo records deleted. Review the actual records and use /deletemovie ID only if appropriate.",
                       reply_markup=M([[B("🔄 Scan again",callback_data="adm:ops_duplicates")]]))


async def probe_health(db,include_size=False):
    start=time.monotonic()
    try:
        rows=await db("SELECT 1")
        if not rows or rows[0][0]!=1:
            raise RuntimeError("Invalid probe")
        ms=round((time.monotonic()-start)*1000)
    except Exception:
        return False,None,None
    size=None
    if include_size:
        try:
            rows=await db("SELECT pg_database_size(current_database())")
            size=rows[0][0] if rows else None
        except Exception:
            pass
    return True,ms,size


async def dbhealth(m,db,c):
    ok,ms,size=await probe_health(db,True)
    stored=c.bot_data.get("ops_health",{})
    text="🟢 Database responding" if ok else "🔴 Database probe failed"
    storage=f"{size/1024**2:.1f} MiB (logical database size, not hosting limit)" if isinstance(size,(int,float)) else "Unavailable"
    await m.reply_text("🩺 DATABASE HEALTH\n\n"+text+f"\nProbe: {str(ms)+' ms' if ok else 'unavailable'}\nDatabase size: {storage}\n"
                       f"Background alerts: {'ON' if c.bot_data.get('ops_settings',{}).get('health_alerts',True) else 'OFF'}\n"
                       f"Consecutive periodic failures: {stored.get('failures',0)}",
                       reply_markup=M([[B("🔄 Recheck",callback_data="adm:ops_dbhealth")]]))


async def monitor_health(app,db,admin):
    ok,_,_=await probe_health(db)
    data=app.bot_data.setdefault("ops_health",{"failures":0,"alerted":False})
    enabled=app.bot_data.get("ops_settings",{}).get("health_alerts",True)
    if ok:
        data["failures"]=0
        if data["alerted"] and enabled:
            try:
                await app.bot.send_message(admin,"🟢 Database health check recovered.")
            except Exception:
                logging.warning("Database recovery notification unavailable")
        data["alerted"]=False
    else:
        data["failures"]+=1
        if enabled and data["failures"]>=2 and not data["alerted"]:
            data["alerted"]=True
            try:
                await app.bot.send_message(admin,"🔴 Two consecutive database health probes failed. Check hosting and database logs.")
            except Exception:
                logging.warning("Database failure notification unavailable")


async def admin_page(m,db,c):
    settings=await load_settings(db,c.bot_data)
    await m.reply_text("🛠 BOT MANAGEMENT\nAnalytics, safe duplicate reports, health alerts, welcome and private tickets.",
        reply_markup=M([
            [B("📊 Analytics",callback_data="adm:ops_analytics"),B("🔍 Duplicates",callback_data="adm:ops_duplicates")],
            [B("🩺 Database Health",callback_data="adm:ops_dbhealth"),B("🎫 Tickets",callback_data="adm:ops_inbox")],
            [B("👋 Welcome notice: "+("ON" if settings["welcome_notice"] else "OFF"),callback_data="adm:ops_welcome_notice")],
            [B("🩺 Health alerts: "+("ON" if settings["health_alerts"] else "OFF"),callback_data="adm:ops_health_alerts")],
            [B("✍ Set welcome text",callback_data="adm:ops_welcome_text"),B("📅 Scheduled posts",callback_data="adm:ops_schedules")],
            [B("📣 Custom Broadcast",callback_data="adm:ops_custom_help")],
            [B("Back",callback_data="adm:refresh")]
        ]))


async def announcements(m,db,uid,toggle=False):
    if toggle:
        await db("INSERT INTO ops_announcements(uid,enabled,changed) VALUES (%s,TRUE,%s) "
                 "ON CONFLICT(uid) DO UPDATE SET enabled=NOT ops_announcements.enabled,changed=EXCLUDED.changed",
                 (uid,int(time.time())))
    rows=await db("SELECT enabled FROM ops_announcements WHERE uid=%s",(uid,))
    enabled=bool(rows and rows[0][0])
    await m.reply_text("📢 SCHEDULED ANNOUNCEMENTS\nOptional owner announcements. Opt in or out at any time.",
                       reply_markup=M([[B("ON • Unsubscribe" if enabled else "OFF • Subscribe",callback_data="ops:ann_toggle")]]))


def parse_schedule(args,now=None):
    now=int(time.time()) if now is None else now
    if len(args)<3:
        raise ValueError()
    due=int(datetime.strptime(args[0]+" "+args[1],"%Y-%m-%d %H:%M").replace(tzinfo=IST).timestamp())
    body=" ".join(args[2:]).strip()
    if not now+60<=due<=now+30*86400 or not 1<=len(body)<=1200:
        raise ValueError()
    return due,body


async def schedule_draft(m,db,args):
    try:
        due,body=parse_schedule(args)
    except ValueError:
        await m.reply_text("Use /schedule YYYY-MM-DD HH:MM MESSAGE (India time), from 1 minute to 30 days ahead. Max 1200 characters.")
        return
    rows=await db("INSERT INTO ops_schedules(body,due,created) VALUES (%s,%s,%s) RETURNING id",(body,due,int(time.time())))
    job=rows[0][0]
    await m.reply_text(f"📅 Draft #{job}\n{datetime.fromtimestamp(due,IST):%d %b %Y %H:%M} IST\nOnly members who opt into Announcements will receive this.\n\n{body}",
                       reply_markup=M([[B("✅ Confirm",callback_data=f"adm:ops_scheduleconfirm:{job}"),
                                        B("Cancel",callback_data=f"adm:ops_schedulecancel:{job}")]]))


def custom_payload(reply,args):
    """Only owner-supplied unprotected text, photos or videos and optional HTTPS button."""
    from urllib.parse import urlparse
    if reply is None or getattr(reply,"has_protected_content",False) or getattr(reply,"forward_origin",None):
        raise ValueError("Reply to your own unprotected text, photo or video.")
    photo=getattr(reply,"photo",None)
    video=getattr(reply,"video",None)
    if photo:
        kind,fid="photo",photo[-1].file_id
    elif video:
        kind,fid="video",video.file_id
    else:
        kind,fid="",""
    body=(getattr(reply,"caption",None) or "") if kind else (getattr(reply,"text",None) or "")
    if not kind and not body.strip():
        raise ValueError("Reply to a text, photo or video message.")
    maxlen=950 if kind else 1200
    if utf16_limit(body,maxlen)!=body:
        raise ValueError(f"Message or caption is too long (maximum {maxlen} UTF-16 units).")
    label=url=""
    if args:
        parts=" ".join(args).split("|")
        if len(parts)!=2:
            raise ValueError("Optional button format: LABEL | https://example.com")
        label,url=map(str.strip,parts)
        try:
            parsed=urlparse(url)
            good=parsed.scheme=="https" and bool(parsed.hostname) and not parsed.username and not parsed.password and not any(x.isspace() or ord(x)<32 for x in url)
        except ValueError:
            good=False
        if not good or not 1<=len(label)<=40 or len(url)>500 or any(ord(x)<32 for x in label):
            raise ValueError("Use a short button label and valid HTTPS URL.")
    return body,kind,fid,label,url


def custom_keys(label,url):
    rows=[]
    if label and url: rows.append([B(label,url=url)])
    rows.append([B("Announcement settings",callback_data="ops:announcements")])
    return M(rows)


async def custom_draft(m,db,args,now=None):
    now=int(time.time()) if now is None else now
    try:
        body,kind,fid,label,url=custom_payload(getattr(m,"reply_to_message",None),args)
    except ValueError as exc:
        await m.reply_text("Reply to your own message with /custombroadcast [BUTTON LABEL | HTTPS_URL]. Only opted-in members receive it.\n"+str(exc))
        return
    rows=await db("INSERT INTO ops_schedules(body,due,created,media_kind,media_file_id,button_label,button_url,immediate) VALUES (%s,%s,%s,%s,%s,%s,%s,TRUE) RETURNING id",(body,now+600,now,kind,fid,label,url))
    jid=rows[0][0]
    preview="📣 CUSTOM BROADCAST DRAFT #"+str(jid)+"\n"+(kind.title() if kind else "Text")+" • Only opted-in members. Confirmation expires in 10 minutes.\n\n"+body
    if label: preview+="\n\nButton: "+label+" → "+url
    await m.reply_text(preview,reply_markup=M([[B("✅ Confirm broadcast",callback_data=f"adm:ops_scheduleconfirm:{jid}"),B("Cancel",callback_data=f"adm:ops_schedulecancel:{jid}")]]))


async def schedule_action(m,db,job,confirm):
    if confirm:
        now=int(time.time())
        rows=await db("UPDATE ops_schedules SET status='scheduled',due=CASE WHEN immediate THEN %s ELSE due END WHERE id=%s AND status='draft' AND due>%s RETURNING id",(now,job,now))
    else:
        rows=await db("UPDATE ops_schedules SET status='cancelled' WHERE id=%s AND status IN ('draft','scheduled','running') RETURNING id",(job,))
    await m.reply_text(("✅ Scheduled." if confirm else "Cancelled. An already claimed in-flight batch may still finish.") if rows else "Schedule unavailable or already processed.")


async def schedules(m,db):
    rows=await db("SELECT id,due,status,sent,attempted FROM ops_schedules ORDER BY created DESC LIMIT 12")
    lines="\n".join(f"#{i} • {datetime.fromtimestamp(d,IST):%d %b %H:%M} IST • {s} • {sent}/{attempted} sent" for i,d,s,sent,attempted in rows) or "No scheduled announcements."
    keys=[[B(f"Cancel #{i}",callback_data=f"adm:ops_schedulecancel:{i}")] for i,_,s,_,_ in rows if s in ("draft","scheduled","running")]
    await m.reply_text("📅 SCHEDULED ANNOUNCEMENTS\n\n"+lines+"\n\nCreate: /schedule YYYY-MM-DD HH:MM MESSAGE\nOnly opted-in members; times are IST.",
                       reply_markup=M(keys) if keys else None)


async def schedule_once(bot,db,now=None):
    now=int(time.time()) if now is None else now
    jobs=await db("SELECT id,body,cursor_uid,created,media_kind,media_file_id,button_label,button_url FROM ops_schedules WHERE status IN ('scheduled','running') AND due<=%s AND NOT EXISTS(SELECT 1 FROM bot_preferences WHERE id=1 AND maintenance) ORDER BY due,id LIMIT 1",(now,))
    if not jobs:
        return
    jid,body,cursor,_created,kind,fid,label,url=jobs[0]
    targets=await db("SELECT a.uid FROM ops_announcements a JOIN users u ON u.id=a.uid "
                     "WHERE a.enabled AND a.uid>%s AND a.changed<=%s AND NOT EXISTS(SELECT 1 FROM banned_users b WHERE b.uid=a.uid) "
                     "ORDER BY a.uid LIMIT 20",(cursor,now))
    if not targets:
        await db("UPDATE ops_schedules SET status='done' WHERE id=%s AND cursor_uid=%s AND status IN ('scheduled','running')",(jid,cursor))
        return
    # Claim before delivery. A restart cannot resend an already claimed batch.
    claim=await db("UPDATE ops_schedules SET status='running',cursor_uid=%s,attempted=attempted+%s "
                   "WHERE id=%s AND cursor_uid=%s AND status IN ('scheduled','running') RETURNING id",
                   (targets[-1][0],len(targets),jid,cursor))
    if not claim:
        return
    sent=0
    for (uid,) in targets:
        try:
            eligible=await db("SELECT 1 FROM ops_announcements a JOIN ops_schedules s ON s.id=%s WHERE a.uid=%s AND a.enabled "
                              "AND s.status='running' AND NOT EXISTS(SELECT 1 FROM banned_users WHERE uid=%s) AND NOT EXISTS(SELECT 1 FROM bot_preferences WHERE id=1 AND maintenance)",(jid,uid,uid))
            if not eligible:
                continue
            keys=custom_keys(label,url)
            caption="📢 ANNOUNCEMENT\n\n"+body
            if kind=="photo" and fid:
                await bot.send_photo(uid,photo=fid,caption=caption,reply_markup=keys)
            elif kind=="video" and fid:
                await bot.send_video(uid,video=fid,caption=caption,reply_markup=keys)
            elif not kind:
                await bot.send_message(uid,caption,reply_markup=keys)
            else:
                continue
            sent+=1
        except Exception:
            logging.warning("Scheduled announcement delivery unavailable")
        await asyncio.sleep(0.1)
    await db("UPDATE ops_schedules SET sent=sent+%s WHERE id=%s",(sent,jid))


async def schedule_worker(app,db):
    while True:
        try:
            await schedule_once(app.bot,db)
        except Exception:
            logging.warning("Scheduled announcement worker unavailable")
        await asyncio.sleep(30)
