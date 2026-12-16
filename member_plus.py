"""Private member requests, episode subscriptions, file reports and favourites."""
import logging
import re
import time

from telegram import InlineKeyboardButton as B, InlineKeyboardMarkup as M
import vip_features as vf

BACKUP_TABLES = ("member_request_status", "member_series", "member_episode_notices",
                 "member_notice_cursor", "member_file_reports", "member_actors", "member_cast")
SCHEMA = (
    "CREATE TABLE IF NOT EXISTS member_request_status (request_id BIGINT PRIMARY KEY REFERENCES movie_requests(id) ON DELETE CASCADE, movie_id BIGINT REFERENCES catalogue(id) ON DELETE SET NULL, state TEXT NOT NULL CHECK(state IN ('matched','cancelled')), notified BOOLEAN NOT NULL DEFAULT FALSE, changed BIGINT NOT NULL)",
    "ALTER TABLE movie_requests ADD COLUMN IF NOT EXISTS alert_checked BIGINT NOT NULL DEFAULT 0",
    "CREATE INDEX IF NOT EXISTS member_request_pending ON movie_requests(alert_checked,created)",
    "CREATE TABLE IF NOT EXISTS member_series (id BIGSERIAL PRIMARY KEY, uid BIGINT NOT NULL, series_key TEXT NOT NULL, label TEXT NOT NULL, started BIGINT NOT NULL, season INT NOT NULL DEFAULT 0, episode INT NOT NULL DEFAULT 0, UNIQUE(uid,series_key))",
    "CREATE INDEX IF NOT EXISTS member_series_key ON member_series(series_key)",
    "CREATE TABLE IF NOT EXISTS member_episode_notices (follow_id BIGINT NOT NULL REFERENCES member_series(id) ON DELETE CASCADE, season INT NOT NULL, episode INT NOT NULL, movie_id BIGINT REFERENCES catalogue(id) ON DELETE SET NULL, created BIGINT NOT NULL, notified BOOLEAN NOT NULL DEFAULT FALSE, PRIMARY KEY(follow_id,season,episode))",
    "CREATE TABLE IF NOT EXISTS member_notice_cursor (id INT PRIMARY KEY, event_id BIGINT NOT NULL)",
    "INSERT INTO member_notice_cursor(id,event_id) SELECT 1,COALESCE(MAX(id),0) FROM vip_release_events ON CONFLICT DO NOTHING",
    "CREATE TABLE IF NOT EXISTS member_file_reports (id BIGSERIAL PRIMARY KEY, uid BIGINT NOT NULL, movie_id BIGINT REFERENCES catalogue(id) ON DELETE SET NULL, title TEXT NOT NULL, reason TEXT NOT NULL, created BIGINT NOT NULL, closed BOOLEAN NOT NULL DEFAULT FALSE, UNIQUE(uid,movie_id))",
    "CREATE INDEX IF NOT EXISTS member_file_reports_uid ON member_file_reports(uid,created DESC)",
    "CREATE INDEX IF NOT EXISTS member_file_reports_open ON member_file_reports(closed,created DESC)",
    "CREATE TABLE IF NOT EXISTS member_actors (id BIGSERIAL PRIMARY KEY, uid BIGINT NOT NULL, actor_key TEXT NOT NULL, label TEXT NOT NULL, UNIQUE(uid,actor_key))",
    "CREATE TABLE IF NOT EXISTS member_cast (movie_id BIGINT NOT NULL REFERENCES catalogue(id) ON DELETE CASCADE, actor_key TEXT NOT NULL, label TEXT NOT NULL, PRIMARY KEY(movie_id,actor_key))",
    "CREATE INDEX IF NOT EXISTS member_cast_actor ON member_cast(actor_key)",
)
REASONS = {"wrong": "Wrong movie / episode", "audio": "Audio / language problem",
           "quality": "Poor video quality", "broken": "File not working", "other": "Other issue"}
# Underscores are filename delimiters, not title letters.
EPISODE = re.compile(r"(?<![^\W_])(?:s(?:eason)?[ ._-]*([0-9]{1,2})[ ._-]*e(?:p(?:isode)?)?[ ._-]*([0-9]{1,3})|([0-9]{1,2})x([0-9]{1,3}))(?![0-9])", re.I)
ASCII_ID = re.compile(r"[1-9][0-9]{0,18}", re.ASCII)


def setup(sql):
    for statement in SCHEMA:
        sql(statement)


def normalize(value):
    return " ".join(re.findall(r"[^\W_]+", str(value).lower()))


def clean_label(value, limit=100):
    value = " ".join(str(value).split()).strip()
    return value if 2 <= len(value) <= limit and normalize(value) else None


def episode_info(name):
    name = str(name or "").strip()
    # Drop common leading bracketed catalogue labels, not title-internal words.
    name = re.sub(r"^(?:\[[^\]]{1,120}\]\s*|@[^\s.]+\s+|➤\s*)+", "", name)
    match = EPISODE.search(name)
    if not match:
        return None
    # A range or multi-episode pack is not a reliable single episode.
    if re.match(r"[ ._-]*(?:e(?:p(?:isode)?)?[ ._-]*[0-9]|[-–][ ._-]*[0-9]{1,3}(?![0-9]))", name[match.end():], re.I):
        return None
    label = re.sub(r"[._]+", " ", name[:match.start()]).strip(" ._-")
    label = clean_label(label)
    season, ep = map(int, match.groups()[:2] if match.group(1) else match.groups()[2:])
    if not label or season < 1 or ep < 1:
        return None
    return normalize(label), label, season, ep


def valid_id(value):
    return bool(ASCII_ID.fullmatch(str(value)) and int(value) <= 9223372036854775807)


def menu(lang="en"):
    t=lambda en,hi:vf.tr(lang,en,hi)
    return [[B(t("📮 My Requests","📮 मेरे अनुरोध"),callback_data="mp:requests"),
             B(t("🔔 Episode Alerts","🔔 एपिसोड सूचना"),callback_data="mp:episodes")],
            [B(t("⭐ Favourite Actors","⭐ पसंदीदा कलाकार"),callback_data="mp:actors"),
             B(t("🚩 My File Reports","🚩 मेरी फ़ाइल शिकायतें"),callback_data="mp:reports")]]


def file_buttons(mid,name):
    keys = [B("🚩 Report File",callback_data=f"mp:report:{mid}")]
    if episode_info(name):
        keys.append(B("🔔 Follow Series",callback_data=f"mp:followfile:{mid}"))
    return keys


async def requests_page(m,db,uid):
    rows=await db("SELECT r.id,r.title,s.state,s.movie_id FROM movie_requests r LEFT JOIN member_request_status s ON s.request_id=r.id WHERE r.uid=%s ORDER BY r.created DESC LIMIT 15",(uid,))
    lines=["📮 MY REQUESTS", "We send one private alert if a matching catalogue file becomes available. Check title/year before opening."]
    keys=[]
    for rid,title,state,mid in rows:
        lines.append(f"#{rid} • {title[:130]} — {state or 'Waiting'}")
        if state=="matched" and mid:
            keys.append([B(f"📂 Open match #{rid}",callback_data=f"movie:{mid}")])
        elif not state:
            keys.append([B(f"Cancel #{rid}",callback_data=f"mp:cancelreq:{rid}")])
    if not rows: lines.append("No requests yet.")
    keys.extend([[B("➕ Request a title",callback_data="mp:requestnew")],[B("Back",callback_data="advanced")]])
    await m.reply_text("\n\n".join(lines),reply_markup=M(keys))


async def cancel_request(m,db,uid,rid):
    await db("INSERT INTO member_request_status(request_id,state,changed,notified) SELECT id,'cancelled',%s,TRUE FROM movie_requests WHERE id=%s AND uid=%s ON CONFLICT DO NOTHING",(int(time.time()),rid,uid))
    await requests_page(m,db,uid)


async def episodes_page(m,db,uid):
    rows=await db("SELECT id,label FROM member_series WHERE uid=%s ORDER BY id DESC LIMIT 30",(uid,))
    keys=[[B("✖ Unfollow "+label[:45],callback_data=f"mp:unfollow:{fid}")] for fid,label in rows]
    recent=await db("SELECT f.label,n.season,n.episode,n.movie_id FROM member_episode_notices n JOIN member_series f ON f.id=n.follow_id JOIN catalogue c ON c.id=n.movie_id WHERE f.uid=%s ORDER BY n.created DESC,n.season DESC,n.episode DESC LIMIT 5",(uid,))
    if recent:
        keys.extend([[B(f"📂 {label[:32]} S{season:02d}E{ep:02d}",callback_data=f"movie:{mid}")] for label,season,ep,mid in recent])
    keys.extend([[B("➕ Follow a series",callback_data="mp:follownew")],[B("Back",callback_data="advanced")]])
    text="🔔 EPISODE ALERTS\nFollow a series to receive a private alert for newly uploaded numbered episodes. Duplicate quality versions are skipped. Tap Unfollow to stop. Historical imports and unnumbered packs are excluded."
    if recent:
        text+="\n\nRecent matching episodes are saved below even after chat auto-delete."
    if not rows:
        text+="\n\nNo series followed yet."
    await m.reply_text(text,reply_markup=M(keys))



async def follow(m,db,uid,title,season=0,ep=0):
    title=clean_label(title)
    if not title:
        await m.reply_text("Enter a series title, e.g. Example Series. Use its exact catalogue name.")
        return
    rows=await db("INSERT INTO member_series(uid,series_key,label,started,season,episode) SELECT %s,%s,%s,%s,%s,%s WHERE (SELECT count(*) FROM member_series WHERE uid=%s)<30 ON CONFLICT(uid,series_key) DO NOTHING RETURNING id",(uid,normalize(title),title,int(time.time()),season,ep,uid))
    await m.reply_text("🔔 Series followed. Future numbered episodes will trigger alerts." if rows else "Already followed, or your 30-series limit is reached.",reply_markup=M([[B("My Episode Alerts",callback_data="mp:episodes")]]))


async def actors_page(m,db,uid):
    rows=await db("SELECT id,label FROM member_actors WHERE uid=%s ORDER BY id DESC LIMIT 20",(uid,))
    keys=[[B(label[:50],callback_data=f"mp:actorfind:{aid}"),B("✖",callback_data=f"mp:actorremove:{aid}")] for aid,label in rows]
    keys.extend([[B("➕ Add Favourite Actor",callback_data="mp:actornew")],[B("❤️ Saved Movies",callback_data="vf:watchlist")],[B("Back",callback_data="advanced")]])
    await m.reply_text("⭐ FAVOURITE ACTORS\nSave an actor, then tap the name to find catalogue items tagged with that actor or mentioning the exact name in their descriptions. Results depend on available catalogue metadata.\n\n"+("Your actors:" if rows else "No favourite actors yet."),reply_markup=M(keys))


async def add_actor(m,db,uid,value):
    label=clean_label(value,80)
    if not label:
        await m.reply_text("Enter an actor's name, e.g. Example Actor.")
        return
    rows=await db("INSERT INTO member_actors(uid,actor_key,label) SELECT %s,%s,%s WHERE (SELECT count(*) FROM member_actors WHERE uid=%s)<20 ON CONFLICT(uid,actor_key) DO NOTHING RETURNING id",(uid,normalize(label),label,uid))
    await m.reply_text("⭐ Favourite actor saved." if rows else "Already saved, or your 20-actor limit is reached.")
    await actors_page(m,db,uid)


async def actor_results(m,db,uid,aid,owner=False):
    if not owner and not (await db("SELECT private_enabled FROM search_preferences WHERE id=1"))[0][0]:
        await m.reply_text("Private searching is disabled.")
        return
    rows=await db("SELECT actor_key,label FROM member_actors WHERE id=%s AND uid=%s",(aid,uid))
    if not rows: return
    key,label=rows[0]
    rows=await db("SELECT c.id,c.name,EXISTS(SELECT 1 FROM member_cast a WHERE a.movie_id=c.id AND a.actor_key=%s) AS tagged FROM catalogue c WHERE (EXISTS(SELECT 1 FROM member_cast a WHERE a.movie_id=c.id AND a.actor_key=%s) OR strpos(' '||trim(regexp_replace(lower(COALESCE(c.description,'')),'[^[:alnum:]]+',' ','g'))||' ',' '||%s||' ')>0) AND c.file_id IS NOT NULL AND c.file_id<>'' ORDER BY tagged DESC,c.id DESC LIMIT 20",(key,key,key))
    keys=[[B(("⭐ " if tagged else "🔎 ")+(name or "File")[:48],callback_data=f"movie:{mid}")] for mid,name,tagged in rows]
    keys.append([B("Back",callback_data="mp:actors")])
    await m.reply_text(f"⭐ {label}\n"+("⭐ = admin cast tag; 🔎 = description name match (not verified cast)." if rows else "No matching cast tags or descriptions yet. More results will appear as metadata is added."),reply_markup=M(keys))


async def reports_page(m,db,uid=None):
    if uid is None:
        rows=await db("SELECT id,movie_id,title,reason,closed FROM member_file_reports WHERE NOT closed ORDER BY created DESC LIMIT 15")
    else:
        rows=await db("SELECT id,movie_id,title,reason,closed FROM member_file_reports WHERE uid=%s ORDER BY created DESC LIMIT 15",(uid,))
    lines=["🚩 FILE REPORTS" if uid is None else "🚩 MY FILE REPORTS"]
    keys=[]
    for rid,mid,title,reason,closed in rows:
        lines.append(f"#{rid} • File ID: {mid or 'removed'}\n{title[:115]}\n{REASONS.get(reason,reason)} • {'Closed' if closed else 'Open'}")
        if uid is None and not closed:
            keys.append([B(f"Close #{rid}",callback_data=f"mp:closereport:{rid}")])
    if not rows: lines.append("No reports yet.")
    if uid is not None: lines.append("Report a problem from the Report File button on a delivered file.")
    keys.append([B("Back",callback_data="adm:refresh" if uid is None else "advanced")])
    await m.reply_text("\n\n".join(lines),reply_markup=M(keys))


async def report_begin(u,c,db,mid):
    uid=u.effective_user.id; m=u.effective_message
    row=await db("SELECT name,file_id,unique_file_id,kind FROM catalogue WHERE id=%s",(mid,))
    if not row:
        await m.reply_text("File no longer available.")
        return
    name,fid,unique,kind=row[0]
    media=getattr(m,kind,None) if kind in ("video","document","photo") else None
    if isinstance(media,(list,tuple)): media=media[-1] if media else None
    actual=media and (getattr(media,"file_id",None)==fid or (unique and getattr(media,"file_unique_id",None)==unique))
    if not actual and not await db("SELECT 1 FROM vip_history WHERE uid=%s AND movie_id=%s",(uid,mid)):
        await m.reply_text("Open the delivered file to report it.")
        return
    c.user_data["member_report"]=(mid,time.time()+600)
    await m.reply_text("🚩 REPORT FILE\n"+str(name or "File")[:150]+"\nSelect the problem:",reply_markup=M([[B(text,callback_data=f"mp:reason:{mid}:{key}")] for key,text in REASONS.items()]+[[B("Cancel",callback_data="mp:reports")]]))


async def report_reason(u,c,db,admin,mid,reason):
    m=u.effective_message; uid=u.effective_user.id
    pending=c.user_data.pop("member_report",None)
    if not pending or pending[0]!=mid or pending[1]<=time.time() or reason not in REASONS:
        await m.reply_text("Report expired. Tap Report File again.")
        return
    rows=await db("INSERT INTO member_file_reports(uid,movie_id,title,reason,created) SELECT %s,id,COALESCE(name,'File'),%s,%s FROM catalogue WHERE id=%s AND (SELECT count(*) FROM member_file_reports WHERE uid=%s AND created>%s)<5 ON CONFLICT(uid,movie_id) DO NOTHING RETURNING id,title",(uid,reason,int(time.time()),mid,uid,int(time.time())-86400))
    if not rows:
        await m.reply_text("Already reported, file unavailable, or daily limit (5) reached.")
        return
    rid,title=rows[0]
    try:
        await c.bot.send_message(admin,f"🚩 FILE REPORT #{rid}\nFile ID: {mid}\n{title[:300]}\nReason: {REASONS[reason]}",protect_content=True,reply_markup=M([[B("Open reports",callback_data="mp:adminreports"),B(f"Close #{rid}",callback_data=f"mp:closereport:{rid}")]]))
    except Exception:
        logging.warning("File report notification unavailable")
    await m.reply_text(f"✅ Report #{rid} saved for admin review.",reply_markup=M([[B("My Reports",callback_data="mp:reports")]]))


async def process_events(db,now):
    # Consume live release events only; keep a durable cursor across restarts.
    rows=await db("SELECT e.id,e.movie_id,c.name,e.created FROM vip_release_events e JOIN catalogue c ON c.id=e.movie_id WHERE e.id>(SELECT event_id FROM member_notice_cursor WHERE id=1) ORDER BY e.id LIMIT 30")
    for eid,mid,name,created in rows:
        norm=normalize(name)
        if norm:
            # A contiguous whole-word match, not arbitrary fuzzy search. Short ambiguous
            # titles need admin confirmation; label the automatic notification a possible match.
            await db("INSERT INTO member_request_status(request_id,movie_id,state,changed) SELECT r.id,%s,'matched',%s FROM movie_requests r WHERE r.created<=%s AND r.created>=%s AND length(trim(regexp_replace(lower(r.title),'[^[:alnum:]]+',' ','g')))>=5 AND strpos(' '||%s||' ',' '||trim(regexp_replace(lower(r.title),'[^[:alnum:]]+',' ','g'))||' ')>0 AND NOT EXISTS(SELECT 1 FROM member_request_status s WHERE s.request_id=r.id) ON CONFLICT DO NOTHING",(mid,now,created,now-90*86400,norm))
        info=episode_info(name)
        if info:
            key,_,season,ep=info
            await db("INSERT INTO member_episode_notices(follow_id,season,episode,movie_id,created) SELECT id,%s,%s,%s,%s FROM member_series WHERE series_key=%s AND started<=%s AND (season,episode)<(%s,%s) ON CONFLICT DO NOTHING",(season,ep,mid,now,key,created,season,ep))
        await db("UPDATE member_notice_cursor SET event_id=GREATEST(event_id,%s) WHERE id=1",(eid,))


async def scan_pending_requests(db,now):
    # A bounded fallback finds matches added by the historical indexer too.
    # Rotate through requests, checking each at most once per 30 minutes.
    pending=await db("SELECT r.id,r.title FROM movie_requests r WHERE r.created>=%s AND r.alert_checked<=%s AND NOT EXISTS(SELECT 1 FROM member_request_status s WHERE s.request_id=r.id) ORDER BY r.alert_checked,r.id LIMIT 8",(now-90*86400,now-1800))
    for rid,title in pending:
        key=normalize(title)
        if len(key)>=5:
            # Pre-filter by a title word, then require the normalized whole phrase.
            word=max(key.split(),key=len)
            rows=await db("SELECT id FROM catalogue WHERE file_id IS NOT NULL AND file_id<>'' AND kind IN ('video','document') AND name ILIKE %s AND strpos(' '||trim(regexp_replace(lower(name),'[^[:alnum:]]+',' ','g'))||' ',' '||%s||' ')>0 ORDER BY id DESC LIMIT 1",("%"+word+"%",key))
            if rows:
                await db("INSERT INTO member_request_status(request_id,movie_id,state,changed) SELECT id,%s,'matched',%s FROM movie_requests WHERE id=%s ON CONFLICT DO NOTHING",(rows[0][0],now,rid))
        await db("UPDATE movie_requests SET alert_checked=%s WHERE id=%s",(now,rid))


async def send_notices(bot,db,now):
    # Claim before delivery: no duplicate bursts on restart or blocked recipients.
    requests=await db("SELECT s.request_id,r.uid,r.title,s.movie_id FROM member_request_status s JOIN movie_requests r ON r.id=s.request_id JOIN catalogue c ON c.id=s.movie_id JOIN bot_preferences p ON p.id=1 WHERE s.state='matched' AND NOT s.notified AND NOT p.maintenance AND NOT EXISTS(SELECT 1 FROM banned_users b WHERE b.uid=r.uid) ORDER BY s.changed LIMIT 20")
    for rid,uid,title,mid in requests:
        claimed=await db("UPDATE member_request_status SET notified=TRUE WHERE request_id=%s AND NOT notified AND state='matched' RETURNING request_id",(rid,))
        if not claimed: continue
        try:
            await bot.send_message(uid,f"📮 REQUEST UPDATE\nA possible catalogue match for your request #{rid}: {title[:150]}. Check the title/year and access requirements.",reply_markup=M([[B("📂 Check File",callback_data=f"movie:{mid}")],[B("My Requests",callback_data="mp:requests")]]))
        except Exception: logging.warning("Request notice could not be delivered")
    episodes=await db("SELECT n.follow_id,f.uid,f.label,n.season,n.episode,n.movie_id FROM member_episode_notices n JOIN member_series f ON f.id=n.follow_id JOIN catalogue c ON c.id=n.movie_id JOIN bot_preferences p ON p.id=1 WHERE NOT n.notified AND NOT p.maintenance AND NOT EXISTS(SELECT 1 FROM banned_users b WHERE b.uid=f.uid) ORDER BY n.created LIMIT 20")
    for fid,uid,label,season,ep,mid in episodes:
        claimed=await db("UPDATE member_episode_notices SET notified=TRUE WHERE follow_id=%s AND season=%s AND episode=%s AND NOT notified RETURNING follow_id",(fid,season,ep))
        if not claimed: continue
        try:
            await bot.send_message(uid,f"🔔 NEW EPISODE ALERT\n{label[:100]} • Season {season:02d}, Episode {ep:02d}\nA matching numbered file has been added to the catalogue.",reply_markup=M([[B("📂 Check Episode",callback_data=f"movie:{mid}")],[B("Manage Alerts",callback_data="mp:episodes")]]))
        except Exception: logging.warning("Episode notice could not be delivered")


async def worker_once(bot,db,now=None):
    now=int(time.time()) if now is None else now
    await process_events(db,now)
    await scan_pending_requests(db,now)
    await send_notices(bot,db,now)


async def owner_command(u,c,db,admin,cmd):
    if not vf.private(u) or u.effective_user.id not in ((admin,) if isinstance(admin,int) else admin): return
    m=u.effective_message; args=c.args or []
    if cmd=="filereports":
        await reports_page(m,db)
    elif cmd=="requestdone":
        if len(args)!=2 or not all(valid_id(x) for x in args):
            await m.reply_text("Use /requestdone REQUEST_ID FILE_ID\nExample: /requestdone 12 42 (replace both IDs).")
            return
        rid,mid=map(int,args)
        rows=await db("INSERT INTO member_request_status(request_id,movie_id,state,changed) SELECT r.id,c.id,'matched',%s FROM movie_requests r CROSS JOIN catalogue c WHERE r.id=%s AND c.id=%s AND c.file_id IS NOT NULL AND c.file_id<>'' ON CONFLICT DO NOTHING RETURNING request_id",(int(time.time()),rid,mid))
        await m.reply_text("✅ Request matched. Notification queued." if rows else "Request or file unavailable, cancelled, or already matched.")
    elif cmd=="setcast":
        if len(args)<2 or not valid_id(args[0]):
            await m.reply_text("Use /setcast FILE_ID Actor 1, Actor 2\nExample: /setcast 42 Example Actor, Another Actor")
            return
        mid=int(args[0]); raw=" ".join(args[1:]).split(",")
        labels=[clean_label(label,80) for label in raw]
        if not 1<=len(labels)<=20 or not all(labels):
            await m.reply_text("Enter 1–20 comma-separated actor names (2–80 characters each).")
            return
        if not await db("SELECT 1 FROM catalogue WHERE id=%s",(mid,)):
            await m.reply_text("File not found.")
            return
        data={normalize(label):label for label in labels}
        await db("WITH removed AS (DELETE FROM member_cast WHERE movie_id=%s AND NOT(actor_key=ANY(%s))) INSERT INTO member_cast(movie_id,actor_key,label) SELECT %s,k,v FROM unnest(%s::text[],%s::text[]) t(k,v) ON CONFLICT(movie_id,actor_key) DO UPDATE SET label=EXCLUDED.label",(mid,list(data),mid,list(data),list(data.values())))
        await m.reply_text("✅ Cast tags saved. Favourite Actor search can now find this file.")


async def route(u,c,db,admin,data):
    if not vf.private(u): return
    uid=u.effective_user.id; m=u.effective_message; parts=data.split(":"); action=parts[1]
    admins=(admin,) if isinstance(admin,int) else admin
    if action=="requests": await requests_page(m,db,uid)
    elif action=="episodes": await episodes_page(m,db,uid)
    elif action=="actors": await actors_page(m,db,uid)
    elif action=="reports":
        c.user_data.pop("member_report",None)
        await reports_page(m,db,uid)
    elif action=="adminreports" and uid in admins: await reports_page(m,db)
    elif action in ("requestnew","follownew","actornew"):
        vf.set_state(c,"mp_"+action)
        prompt={"requestnew":"Send a movie/series title and optional year, e.g. Example Film 2026.",
                "follownew":"Send the exact series name, e.g. Example Series. Or tap Follow Series on a numbered episode.",
                "actornew":"Send an actor name, e.g. Example Actor."}[action]
        await m.reply_text(prompt,reply_markup=M([[B("Cancel",callback_data="advanced")]]))
    elif len(parts)==3 and valid_id(parts[2]):
        value=int(parts[2])
        if action=="cancelreq": await cancel_request(m,db,uid,value)
        elif action=="unfollow":
            await db("DELETE FROM member_series WHERE id=%s AND uid=%s",(value,uid))
            await episodes_page(m,db,uid)
        elif action=="actorremove":
            await db("DELETE FROM member_actors WHERE id=%s AND uid=%s",(value,uid))
            await actors_page(m,db,uid)
        elif action=="actorfind": await actor_results(m,db,uid,value,uid in admins)
        elif action=="followfile":
            rows=await db("SELECT name FROM catalogue WHERE id=%s",(value,))
            info=episode_info(rows[0][0]) if rows else None
            if info: await follow(m,db,uid,info[1],info[2],info[3])
            else: await m.reply_text("Series/episode number not recognized. Use Episode Alerts → Follow a series.")
        elif action=="report": await report_begin(u,c,db,value)
        elif action=="closereport" and uid in admins:
            await db("UPDATE member_file_reports SET closed=TRUE WHERE id=%s",(value,))
            await reports_page(m,db)
    elif action=="reason" and len(parts)==4 and valid_id(parts[2]):
        await report_reason(u,c,db,admins[0],int(parts[2]),parts[3])


async def input_text(u,c,db,value,request_submit):
    state=c.user_data.get("vip_input")
    if not state or not state.get("kind","").startswith("mp_"):
        return False
    vf.clear_state(c)
    if not vf.private(u) or state["until"]<=time.time(): return False
    action=state["kind"]
    if action=="mp_requestnew": await request_submit(u,c,value)
    elif action=="mp_follownew": await follow(u.effective_message,db,u.effective_user.id,value)
    elif action=="mp_actornew": await add_actor(u.effective_message,db,u.effective_user.id,value)
    return True
