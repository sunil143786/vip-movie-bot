import os
import time
import secrets
import hashlib
import httpx
from urllib.parse import urlparse
import logging
import psycopg
import asyncio
from search_filters import FILTERS, PAGE_SIZE, build_where, filter_label, verification_stage
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update, LabeledPrice
from telegram.ext import PreCheckoutQueryHandler, ApplicationHandlerStop, ChatJoinRequestHandler, ChatMemberHandler, Application, CommandHandler, CallbackQueryHandler, MessageHandler, filters

logging.basicConfig(level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
from collections import deque
from datetime import datetime, timezone
RECENT_ERRORS=deque(maxlen=50)

class SafeErrorBuffer(logging.Handler):
    def emit(self, record):
        # Do not expose raw exception messages, URLs, tokens or user data.
        kind=type(record.exc_info[1]).__name__ if record.exc_info and record.exc_info[1] else "Warning/Error"
        RECENT_ERRORS.append(f"{datetime.now(timezone.utc):%H:%M:%S} UTC | {record.levelname} | {record.funcName} | {kind}")

logging.getLogger().addHandler(SafeErrorBuffer(level=logging.WARNING))

ADMIN = int(os.environ["ADMIN_ID"])

async def logs_command(u,c):
    if not u.effective_user or u.effective_user.id!=ADMIN or u.effective_chat.type!="private":
        return
    lines=list(RECENT_ERRORS)[-25:]
    await u.effective_message.reply_text("🛠 BOT ERROR LOGS (current run)\n\n"+("\n".join(lines) if lines else "No warnings or errors recorded.")+"\n\nIndex running: "+str(bool(c.bot_data.get("index_running"))))

async def capture_error(u,c):
    err=c.error
    logging.error("Unhandled bot error",exc_info=(type(err),err,err.__traceback__) if err else None)

INDEX_CHANNEL = os.getenv("INDEX_CHANNEL_ID","").strip()
INDEX_ACCESS = "free"
LOG_CHANNEL = os.getenv("LOG_CHANNEL_ID","").strip()

async def send_log(c, message):
    if not LOG_CHANNEL:
        return
    try:
        await c.bot.send_message(chat_id=int(LOG_CHANNEL),text=message[:4000])
    except Exception:
        logging.warning("Log channel delivery failed")

def sql(query, args=()):
    with psycopg.connect(os.environ["DATABASE_URL"], sslmode="require") as db:
        with db.cursor() as cur:
            cur.execute(query, args)
            return cur.fetchall() if cur.description else []

STARS_PLANS = {'week': (10,7), 'month': (30,30), 'quarter': (80,90), 'year': (300,365)}

def setup():
    sql("CREATE TABLE IF NOT EXISTS stars_orders (payload TEXT PRIMARY KEY, uid BIGINT NOT NULL, price INTEGER NOT NULL, days INTEGER NOT NULL, charge TEXT UNIQUE)")
    sql("CREATE TABLE IF NOT EXISTS selected_payment_plan (uid BIGINT PRIMARY KEY, plan TEXT NOT NULL)")
    sql("CREATE TABLE IF NOT EXISTS bot_preferences (id INTEGER PRIMARY KEY, maintenance BOOLEAN NOT NULL DEFAULT FALSE, welcome TEXT NOT NULL)")
    sql("INSERT INTO bot_preferences VALUES (1,FALSE,%s) ON CONFLICT DO NOTHING",("✦ VJ • SMART FILTER\n\nSend a movie name to search the catalogue.",))
    sql("CREATE TABLE IF NOT EXISTS banned_users (uid BIGINT PRIMARY KEY)")
    sql("CREATE TABLE IF NOT EXISTS movie_requests (id BIGSERIAL PRIMARY KEY, uid BIGINT NOT NULL, title TEXT NOT NULL, created BIGINT NOT NULL)")
    sql("CREATE TABLE IF NOT EXISTS movie_popularity (movie_id BIGINT, uid BIGINT, day BIGINT, PRIMARY KEY(movie_id,uid,day))")
    sql("CREATE INDEX IF NOT EXISTS movie_popularity_day ON movie_popularity(day)")
    sql("CREATE TABLE IF NOT EXISTS payment_requests (id BIGSERIAL PRIMARY KEY, uid BIGINT NOT NULL, plan TEXT NOT NULL, price INTEGER NOT NULL, days INTEGER NOT NULL, utr TEXT UNIQUE NOT NULL, status TEXT NOT NULL DEFAULT 'pending')")
    sql("CREATE TABLE IF NOT EXISTS delete_settings (id INTEGER PRIMARY KEY, enabled BOOLEAN NOT NULL, minutes INTEGER NOT NULL)")
    sql("INSERT INTO delete_settings VALUES (1,TRUE,10) ON CONFLICT DO NOTHING")
    sql("CREATE TABLE IF NOT EXISTS pending_deletes (chat BIGINT, message BIGINT, due BIGINT, PRIMARY KEY(chat,message))")
    sql("CREATE TABLE IF NOT EXISTS fsub_requests (channel BIGINT, uid BIGINT, PRIMARY KEY(channel,uid))")
    sql("CREATE TABLE IF NOT EXISTS fsub_channels (id BIGINT PRIMARY KEY, link TEXT NOT NULL)")
    sql("CREATE TABLE IF NOT EXISTS fsub_settings (id INTEGER PRIMARY KEY, enabled BOOLEAN NOT NULL)")
    sql("INSERT INTO fsub_settings VALUES (1,FALSE) ON CONFLICT DO NOTHING")
    sql("CREATE TABLE IF NOT EXISTS users (id BIGINT PRIMARY KEY)")
    sql("ALTER TABLE users ADD COLUMN IF NOT EXISTS joined_at BIGINT")
    sql("CREATE TABLE IF NOT EXISTS index_checkpoint (id INTEGER PRIMARY KEY, channel TEXT, next_id BIGINT, last_id BIGINT)")
    sql("ALTER TABLE index_checkpoint ADD COLUMN IF NOT EXISTS resume_enabled BOOLEAN NOT NULL DEFAULT FALSE")
    sql("ALTER TABLE index_checkpoint ADD COLUMN IF NOT EXISTS paused BOOLEAN NOT NULL DEFAULT FALSE")
    sql("CREATE TABLE IF NOT EXISTS index_start_settings (id INTEGER PRIMARY KEY, start_id BIGINT NOT NULL DEFAULT 1)")
    sql("INSERT INTO index_start_settings VALUES (1,1) ON CONFLICT DO NOTHING")
    sql("CREATE TABLE IF NOT EXISTS vip_reminders (uid BIGINT, expiry BIGINT, PRIMARY KEY(uid,expiry))")
    sql("CREATE TABLE IF NOT EXISTS maintenance_jobs (name TEXT PRIMARY KEY, last_run BIGINT NOT NULL)")
    sql("CREATE TABLE IF NOT EXISTS members (id BIGINT PRIMARY KEY, expiry BIGINT)")
    sql("CREATE TABLE IF NOT EXISTS plans (name TEXT PRIMARY KEY, price INTEGER, days INTEGER)")
    sql("CREATE TABLE IF NOT EXISTS catalogue (id BIGSERIAL PRIMARY KEY, name TEXT, description TEXT, file_id TEXT, kind TEXT, access TEXT)")
    sql("CREATE TABLE IF NOT EXISTS verification_settings (id INTEGER PRIMARY KEY, enabled BOOLEAN NOT NULL, hours INTEGER NOT NULL)")
    sql("INSERT INTO verification_settings(id,enabled,hours) VALUES (1,FALSE,%s) ON CONFLICT DO NOTHING",(max(1,min(168,int(os.getenv("VERIFY_HOURS","12")))),))
    sql("CREATE TABLE IF NOT EXISTS verified_users (uid BIGINT PRIMARY KEY, expiry BIGINT NOT NULL)")
    sql("CREATE TABLE IF NOT EXISTS verification_tokens (digest TEXT PRIMARY KEY, uid BIGINT NOT NULL, expiry BIGINT NOT NULL)")
    sql("ALTER TABLE verification_settings ADD COLUMN IF NOT EXISTS stages INTEGER")
    # Migrate only the previously unset stage policy. Keep existing verification duration and ON/OFF.
    sql("UPDATE verification_settings SET stages=CASE WHEN hours>8 THEN 3 WHEN hours>4 THEN 2 ELSE 1 END WHERE stages IS NULL")
    sql("ALTER TABLE verification_settings ALTER COLUMN stages SET DEFAULT 1")
    sql("ALTER TABLE verification_settings ALTER COLUMN stages SET NOT NULL")
    sql("ALTER TABLE verification_settings ADD COLUMN IF NOT EXISTS second_gap INTEGER NOT NULL DEFAULT 4")
    sql("ALTER TABLE verification_settings ADD COLUMN IF NOT EXISTS third_gap INTEGER NOT NULL DEFAULT 4")
    sql("ALTER TABLE verified_users ADD COLUMN IF NOT EXISTS stage INTEGER NOT NULL DEFAULT 1")
    sql("ALTER TABLE verified_users ADD COLUMN IF NOT EXISTS checked_at BIGINT")
    sql("ALTER TABLE verification_tokens ADD COLUMN IF NOT EXISTS stage INTEGER NOT NULL DEFAULT 1")
    sql("ALTER TABLE verification_tokens ADD COLUMN IF NOT EXISTS movie_id BIGINT")
    sql("CREATE TABLE IF NOT EXISTS filter_groups (id BIGINT PRIMARY KEY, enabled BOOLEAN NOT NULL DEFAULT TRUE)")
    sql("CREATE TABLE IF NOT EXISTS search_preferences (id INTEGER PRIMARY KEY, private_enabled BOOLEAN NOT NULL DEFAULT TRUE, protect BOOLEAN NOT NULL DEFAULT FALSE)")
    sql("INSERT INTO search_preferences(id) VALUES (1) ON CONFLICT DO NOTHING")
    sql("ALTER TABLE catalogue ADD COLUMN IF NOT EXISTS file_size BIGINT")
    sql("ALTER TABLE catalogue ADD COLUMN IF NOT EXISTS unique_file_id TEXT")
    sql("CREATE UNIQUE INDEX IF NOT EXISTS catalogue_unique_file ON catalogue(unique_file_id)")
    for plan in [('week',9,7),('month',29,30),('quarter',79,90),('year',299,365)]:
        sql("INSERT INTO plans VALUES (%s,%s,%s) ON CONFLICT DO NOTHING", plan)

def active(uid):
    return bool(sql("SELECT id FROM members WHERE id=%s AND expiry>%s",(uid,int(time.time()))))

def home():
    return InlineKeyboardMarkup([[InlineKeyboardButton("🆕 Recently Added",callback_data="all"),InlineKeyboardButton("🔥 Trending",callback_data="trending")],[InlineKeyboardButton("Search",callback_data="search"),InlineKeyboardButton("💎 Unlock VIP Access",callback_data="plans")],[InlineKeyboardButton("Profile",callback_data="profile"),InlineKeyboardButton("Request Movie",callback_data="requestmovie")]])

def verification_settings():
    return sql("SELECT enabled,hours FROM verification_settings WHERE id=1")[0]

def verification_policy():
    return sql("SELECT enabled,hours,stages,second_gap,third_gap FROM verification_settings WHERE id=1")[0]


def next_verification(uid, policy=None, now=None):
    enabled,hours,stages,second_gap,third_gap=policy or verification_policy()
    if not enabled or uid==ADMIN:
        return 0
    now=int(time.time()) if now is None else now
    rows=sql("SELECT expiry,stage,checked_at FROM verified_users WHERE uid=%s",(uid,))
    if not rows:
        return 1
    return verification_stage(now,*rows[0],stages,second_gap,third_gap)


def verified(uid):
    return next_verification(uid)==0


def verification_buttons(movie_id=None):
    suffix=f":{movie_id}" if movie_id else ""
    return [
        [InlineKeyboardButton("♻️ Verify Now",callback_data="verify"+suffix)],
        [InlineKeyboardButton("❓ How to Verify",callback_data="verifyhelp"+suffix)],
        [InlineKeyboardButton("💎 Get Premium",callback_data="plans")],
    ]


async def verification_link(u,c,movie_id=None):
    uid=u.effective_user.id
    m=u.effective_message
    if u.effective_chat.type!="private":
        await m.reply_text("Please open the bot in private chat.")
        return
    policy=verification_policy()
    stage=next_verification(uid,policy) if uid!=ADMIN and not active(uid) else 0
    if not stage:
        if movie_id:
            await deliver_file(u,c,movie_id)
        else:
            await m.reply_text("Verification not required or already active.",reply_markup=home())
        return
    api=os.getenv("SOFTURL_API","").strip()
    if not api:
        await m.reply_text("Verification temporarily unavailable. Contact admin or choose Premium.",reply_markup=InlineKeyboardMarkup(verification_buttons(movie_id)))
        return
    token=secrets.token_urlsafe(24)
    digest=hashlib.sha256(token.encode()).hexdigest()
    now=int(time.time())
    destination=f"https://t.me/{c.bot.username}?start=verify_{token}"
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response=await client.get("https://softurl.in/api",params={"api":api,"url":destination})
            response.raise_for_status()
            data=response.json()
        link=data.get("shortenedUrl","")
        parsed=urlparse(link)
        if data.get("status")!="success" or parsed.scheme!="https" or parsed.hostname not in ("softurl.in","www.softurl.in"):
            raise ValueError("Unexpected shortlink response")
    except Exception:
        await m.reply_text("Verification link unavailable. Try again or use Premium.",reply_markup=InlineKeyboardMarkup(verification_buttons(movie_id)))
        return
    # Retain a single outstanding token per user, limited to 30 minutes.
    sql("DELETE FROM verification_tokens WHERE expiry<=%s OR uid=%s",(now,uid))
    sql("INSERT INTO verification_tokens(digest,uid,expiry,stage,movie_id) VALUES (%s,%s,%s,%s,%s)",(digest,uid,now+1800,stage,movie_id))
    keys=verification_buttons(movie_id)
    keys[0]=[InlineKeyboardButton("♻️ Verify Now",url=link)]
    await m.reply_text(
        f"🔐 Verification {stage}/{policy[2]}\n\n"
        f"Free access: complete verification to unlock eligible files for up to {policy[1]} hours.\n"
        "फाइल पाने के लिए Verify करें या Premium लें।\n\n"
        "💎 Premium members skip every verification step.\n"
        "Never enter passwords or install unknown apps on the external site.",
        reply_markup=InlineKeyboardMarkup(keys))


async def complete_verification(u,c,token):
    uid=u.effective_user.id
    m=u.effective_message
    digest=hashlib.sha256(token.encode()).hexdigest()
    now=int(time.time())
    policy=verification_policy()
    rows=sql("SELECT stage,movie_id FROM verification_tokens WHERE digest=%s AND uid=%s AND expiry>%s",(digest,uid,now))
    if not rows:
        await m.reply_text("Invalid or expired link. Use /verify to try again.")
        return
    stage,movie_id=rows[0]
    keys=[[InlineKeyboardButton("📂 Get File",callback_data=f"movie:{movie_id}")]] if movie_id else []
    keys.append([InlineKeyboardButton("🏠 Home",callback_data="home")])
    if not policy[0] or uid==ADMIN or active(uid):
        sql("DELETE FROM verification_tokens WHERE digest=%s AND uid=%s",(digest,uid))
        await m.reply_text("No verification required.",reply_markup=InlineKeyboardMarkup(keys))
        return
    required=next_verification(uid,policy,now)
    if required!=stage:
        await m.reply_text("Verification status changed. Open your file again.",reply_markup=InlineKeyboardMarkup(keys))
        return
    expiry=now+policy[1]*3600
    if stage>1:
        expiry=sql("SELECT expiry FROM verified_users WHERE uid=%s",(uid,))[0][0]
    saved=sql("WITH consumed AS (DELETE FROM verification_tokens WHERE digest=%s AND uid=%s AND expiry>%s AND stage=%s RETURNING uid) "
              "INSERT INTO verified_users(uid,expiry,stage,checked_at) SELECT uid,%s,%s,%s FROM consumed "
              "ON CONFLICT(uid) DO UPDATE SET expiry=EXCLUDED.expiry,stage=EXCLUDED.stage,checked_at=EXCLUDED.checked_at RETURNING uid",
              (digest,uid,now,stage,expiry,stage,now))
    if not saved:
        await m.reply_text("Link already used. Open the original file again.",reply_markup=InlineKeyboardMarkup(keys))
        return
    await m.reply_text(f"✅ Verification {stage}/{policy[2]} successful! Tap Get File to continue." if movie_id else "✅ Verification successful! Search for your file.",reply_markup=InlineKeyboardMarkup(keys))


async def start(u,c):
    if u.effective_chat.type!="private":
        await u.effective_message.reply_text("Open the bot to search and receive files.",reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Open Bot",url=f"https://t.me/{c.bot.username}")]]))
        return
    new=sql("INSERT INTO users(id,joined_at) VALUES (%s,%s) ON CONFLICT DO NOTHING RETURNING id",(u.effective_user.id,int(time.time())))
    if new:
        await send_log(c,f"#NewUser\nBot: @{c.bot.username}\nNew registration")
    if u.message and c.args and c.args[0].startswith("file_"):
        value=c.args[0][5:]
        if u.effective_chat.type=="private" and value.isascii() and value.isdigit() and len(value)<=18:
            await deliver_file(u,c,int(value))
        return
    if u.message and c.args and c.args[0].startswith("verify_"):
        if u.effective_chat.type!="private":
            return
        await complete_verification(u,c,c.args[0][7:])
        return
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from html import escape
    hour=datetime.now(ZoneInfo("Asia/Kolkata")).hour
    greeting="GOOD MORNING ☀️" if hour<12 else "GOOD AFTERNOON 🌤️" if hour<17 else "GOOD EVENING 🌆" if hour<21 else "GOOD NIGHT 🌙"
    name=escape(u.effective_user.first_name[:80])
    welcome=sql("SELECT welcome FROM bot_preferences WHERE id=1")[0][0]
    caption=f"<blockquote>✦ VJ • SMART FILTER ✦</blockquote>\n\nHey <b>{name}</b>, {greeting}\n\n<b>🎬 YOUR CINEMA COMPANION</b>\n🔎 Smart catalogue search\n📚 Movies & series catalogue\n💎 Premium membership\n\n{escape(welcome[:350])}"
    photo=os.getenv("WELCOME_PHOTO_ID","").strip()
    if photo:
        try:
            await u.effective_message.reply_photo(photo,caption=caption,parse_mode="HTML",reply_markup=home())
            return
        except Exception:
            logging.warning("Welcome photo unavailable")
    await u.effective_message.reply_text(caption,parse_mode="HTML",reply_markup=home())

def size_label(size):
    if size is None:
        return ""
    for unit,divisor in (("GB",1024**3),("MB",1024**2),("KB",1024)):
        if size>=divisor:
            return f"[{size/divisor:.1f} {unit}] "
    return f"[{size} B] "

async def listing(m,c,mode="all",name="",page=0,edit=False,quality="all",language="all",season="all",episode="all",year="all"):
    import re
    from html import escape
    selections=dict(quality=quality,language=language,season=season,episode=episode,year=year)
    name=name.strip()[:150]
    where,args=build_where(mode,name,selections)
    total=sql("SELECT COUNT(*) FROM catalogue WHERE "+where,args)[0][0]
    terms=re.findall(r"[^\W_]+",name.casefold())[:12]
    corrected=""
    suggestions=[]
    # Do not suggest a different title simply because a selected filter has no matches.
    if not total and all(v=="all" for v in selections.values()) and terms and len("".join(terms))>=3:
        from difflib import SequenceMatcher
        candidates=sql("SELECT DISTINCT name FROM catalogue WHERE (%s='all' OR access=%s) AND name IS NOT NULL ORDER BY name LIMIT 5000",(mode,mode))
        query=" ".join(terms)
        scores={}
        for (candidate,) in candidates:
            words=re.findall(r"[^\W_]+",candidate.casefold())
            for offset in range(min(3,len(words))):
                for length in range(max(1,len(terms)-1),len(terms)+2):
                    phrase=" ".join(words[offset:offset+length])
                    if not phrase:
                        continue
                    score=max(SequenceMatcher(None,query,phrase,autojunk=False).ratio(),SequenceMatcher(None,query.replace(" ",""),phrase.replace(" ",""),autojunk=False).ratio())
                    if score>=0.65:
                        scores[phrase]=max(score,scores.get(phrase,0))
        ranked=sorted(scores,key=lambda p:(-scores[p],p))
        suggestions=ranked[:3]
        if ranked and scores[ranked[0]]>=0.75 and (len(ranked)==1 or scores[ranked[0]]-scores[ranked[1]]>=0.06):
            fixed_where,fixed_args=build_where(mode,ranked[0],selections)
            fixed_total=sql("SELECT COUNT(*) FROM catalogue WHERE "+fixed_where,fixed_args)[0][0]
            if fixed_total:
                corrected=ranked[0]
                where,args,total=fixed_where,fixed_args,fixed_total
    pages=max(1,(total+PAGE_SIZE-1)//PAGE_SIZE)
    page=max(0,min(page,pages-1))
    rows=sql("SELECT id,name,file_size FROM catalogue WHERE "+where+" ORDER BY id DESC LIMIT %s OFFSET %s",args+[PAGE_SIZE,page*PAGE_SIZE])
    key=secrets.token_hex(6)
    states=c.user_data.setdefault("search_pages",{})
    state=dict(mode=mode,name=corrected or name,selections=selections,page=page,chat=m.chat_id,ids=[r[0] for r in rows],created=int(time.time()))
    states[key]=state
    while len(states)>30:
        states.pop(next(iter(states)))
    def filter_button(kind):
        field,label,_=FILTERS[kind]
        chosen=selections[field]
        if chosen!="all":
            label+=": "+filter_label(kind,chosen)
        return InlineKeyboardButton(label,callback_data=f"fm:{key}:{kind}:0")
    sendall=InlineKeyboardButton("📦 Send All (page)",callback_data=f"batch:{key}") if rows else InlineKeyboardButton("📦 No files",callback_data="noop")
    keys=[[filter_button("ep"),sendall],[filter_button("lg"),filter_button("ql")],[filter_button("yr"),filter_button("sn")]]
    keys.append([InlineKeyboardButton("« Prev",callback_data=f"pg:{key}:{page-1}" if page else "noop"),InlineKeyboardButton(f"{page+1}/{pages}",callback_data="noop"),InlineKeyboardButton("Next »",callback_data=f"pg:{key}:{page+1}" if page+1<pages else "noop")])
    if m.chat.type=="private":
        keys.append([InlineKeyboardButton("🔎 New Search",callback_data="search"),InlineKeyboardButton("🏠 Home",callback_data="home")])
    else:
        keys.append([InlineKeyboardButton("Open Bot",url=f"https://t.me/{c.bot.username}")])
    text=escape(f"✦ VJ • SMART FILTER\n\n🔎 Search: {name or mode.title()}\n📂 Files found: {total}\n📄 Page: {page+1}/{pages}")
    labels=[FILTERS[k][1]+": "+filter_label(k,selections[FILTERS[k][0]]) for k in FILTERS if selections[FILTERS[k][0]]!="all"]
    if labels:
        text+="\n"+escape(" | ".join(labels))
    if rows:
        text+="\n\n"+"\n\n".join(f'<a href="https://t.me/{c.bot.username}?start=file_{i}">{escape(size_label(size)+" ➤ "+(n or "Untitled")[:220])}</a>' for i,n,size in rows)
    else:
        text+="\n\nNo matching files. Try fewer words or reset filters."
    if corrected:
        text+="\n\n✨ Smart correction: "+escape(corrected[:150])
    elif not rows and suggestions:
        text+="\n\nDid you mean?"
        for suggestion in suggestions:
            sid=secrets.token_hex(6)
            states[sid]=dict(state,name=suggestion,page=0,ids=[])
            keys.append([InlineKeyboardButton(suggestion[:80],callback_data=f"pg:{sid}:0")])
    if any(v!="all" for v in selections.values()):
        keys.append([InlineKeyboardButton("Reset Filters",callback_data=f"reset:{key}")])
    if edit:
        await m.edit_text(text,parse_mode="HTML",disable_web_page_preview=True,reply_markup=InlineKeyboardMarkup(keys))
    else:
        sent=await m.reply_text(text,parse_mode="HTML",disable_web_page_preview=True,reply_markup=InlineKeyboardMarkup(keys))
        enabled,minutes=sql("SELECT enabled,minutes FROM delete_settings WHERE id=1")[0]
        if enabled:
            due=int(time.time())+minutes*60
            sql("INSERT INTO pending_deletes VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",(sent.chat_id,sent.message_id,due))
            if m.chat.type=="private" and m.from_user and not m.from_user.is_bot and m.text:
                sql("INSERT INTO pending_deletes VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",(m.chat_id,m.message_id,due))


async def search_callback(u,c,d):
    q=u.callback_query
    parts=d.split(":")
    action,key=parts[:2]
    state=c.user_data.get("search_pages",{}).get(key)
    if not state or state["chat"]!=q.message.chat_id or int(time.time())-state["created"]>3600:
        await q.message.reply_text("Search expired or belongs to another user. Please search again.")
        return
    if q.message.chat.type!="private" and not group_filter_enabled(q.message.chat_id):
        await q.message.reply_text("Group filtering is disabled.")
        return
    if q.message.chat.type=="private" and u.effective_user.id!=ADMIN and not sql("SELECT private_enabled FROM search_preferences WHERE id=1")[0][0]:
        await q.message.reply_text("Private searching is disabled.")
        return
    if action=="fm":
        kind=parts[2]
        if kind not in FILTERS:
            return
        field,label,values=FILTERS[kind]
        page=max(0,min(int(parts[3]),(len(values)-1)//12))
        choices=values[page*12:(page+1)*12]
        selected=state["selections"][field]
        keys=[[InlineKeyboardButton(("✓ " if selected==v else "")+filter_label(kind,v),callback_data=f"apply:{key}:{kind}:{v}") for v in choices[i:i+3]] for i in range(0,len(choices),3)]
        if len(values)>12:
            keys.append([InlineKeyboardButton("«",callback_data=f"fm:{key}:{kind}:{page-1}" if page else "noop"),InlineKeyboardButton(f"{page+1}/{(len(values)+11)//12}",callback_data="noop"),InlineKeyboardButton("»",callback_data=f"fm:{key}:{kind}:{page+1}" if (page+1)*12<len(values) else "noop")])
        keys.append([InlineKeyboardButton("« Back",callback_data=f"pg:{key}:{state['page']}")])
        await q.edit_message_reply_markup(reply_markup=InlineKeyboardMarkup(keys))
        return
    if action in ("batch","batchyes"):
        if q.message.chat.type!="private":
            await q.message.reply_text("Search in the private bot to send all files from a page.",reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Open Bot",url=f"https://t.me/{c.bot.username}")]]))
            return
        if not state["ids"]:
            await q.message.reply_text("No files to send.")
            return
        if action=="batch":
            await q.edit_message_reply_markup(reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"Send {len(state['ids'])} files",callback_data=f"batchyes:{key}")],[InlineKeyboardButton("Cancel",callback_data=f"pg:{key}:{state['page']}")]]))
            return
        if state.get("batch_used"):
            await q.message.reply_text("This batch was already requested. Search again to retry.")
            return
        # At most one page per confirmed action; normal file access checks apply to every item.
        state["batch_used"]=True
        await q.edit_message_reply_markup(reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Back to Results",callback_data=f"pg:{key}:{state['page']}")]]))
        sent=0
        for movie_id in state["ids"][:PAGE_SIZE]:
            result=await deliver_file(u,c,movie_id)
            if result is None:
                break
            if result:
                sent+=1
                await asyncio.sleep(1.1)
        if sent:
            await q.message.reply_text(f"Sent {sent}/{len(state['ids'])} files from this page.")
        return
    selections=dict(state["selections"])
    page=state["page"]
    if action=="apply":
        kind,value=parts[2:4]
        if kind not in FILTERS or value not in FILTERS[kind][2]:
            return
        selections[FILTERS[kind][0]]=value
        page=0
    elif action=="pg":
        page=int(parts[2])
    elif action=="reset":
        selections={k:"all" for k in selections}
        page=0
    await listing(q.message,c,state["mode"],state["name"],page=page,edit=True,**selections)


async def join_request(u,c):
    request=u.chat_join_request
    if request and sql("SELECT id FROM fsub_channels WHERE id=%s",(request.chat.id,)):
        sql("INSERT INTO fsub_requests VALUES (%s,%s) ON CONFLICT DO NOTHING",(request.chat.id,request.from_user.id))

async def membership_changed(u,c):
    change=u.chat_member
    if change:
        sql("DELETE FROM fsub_requests WHERE channel=%s AND uid=%s",(change.chat.id,change.new_chat_member.user.id))

async def subscription_ok(u,c,movie_id):
    uid=u.effective_user.id
    if uid==ADMIN or not sql("SELECT enabled FROM fsub_settings WHERE id=1")[0][0]:
        return True
    missing=[]
    try:
        for channel,link in sql("SELECT id,link FROM fsub_channels ORDER BY id"):
            member=await c.bot.get_chat_member(channel,uid)
            if sql("SELECT uid FROM fsub_requests WHERE channel=%s AND uid=%s",(channel,uid)) and member.status=="left":
                continue
            if member.status not in ("member","administrator","creator") and not (member.status=="restricted" and member.is_member):
                missing.append(link)
    except Exception:
        await u.effective_message.reply_text("Membership check unavailable. Please try later.")
        return False
    if missing:
        keys=[[InlineKeyboardButton(f"📢 Join Channel {i}",url=link)] for i,link in enumerate(missing,1)]
        keys.append([InlineKeyboardButton("✅ Try Again",callback_data=f"movie:{movie_id}")])
        await u.effective_message.reply_text("Join the required channels, then tap Try Again.",reply_markup=InlineKeyboardMarkup(keys))
        return False
    return True

async def buttons(u,c):
    q=u.callback_query
    await q.answer()
    uid=u.effective_user.id
    d=q.data
    if d.startswith("adm:"):
        if uid!=ADMIN or q.message.chat.type!="private":
            return
        action=d[4:]
        if action in ("pm","protect"):
            column="private_enabled" if action=="pm" else "protect"
            sql("UPDATE search_preferences SET "+column+"=NOT "+column+" WHERE id=1")
        if action=="verifystatus":
            enabled,hours,stages,second,third=verification_policy()
            await q.message.reply_text(f"Verification: {'ON' if enabled else 'OFF'}\nWindow: {hours}h\nStages: {stages}\nGaps: {second}h / {third}h\nPremium bypasses all stages.\n/setverify HOURS\n/verifystages 3 4 4")
            return
        toggles={"fsub":("fsub_settings",),"verify":("verification_settings",),"delete":("delete_settings",)}
        if action in toggles:
            table=toggles[action][0]
            if action=="fsub" and not sql("SELECT id FROM fsub_channels LIMIT 1"):
                await q.message.reply_text("Add channels using /fsubadd first.")
                return
            if action=="verify" and not os.getenv("SOFTURL_API","").strip():
                await q.message.reply_text("Configure SOFTURL_API first.")
                return
            sql("UPDATE "+table+" SET enabled=NOT enabled WHERE id=1")
        await admin_panel(q.message,edit=False)
    elif d=="ixpause":
        if uid!=ADMIN or str(q.message.chat_id)!=LOG_CHANNEL:
            return
        if c.bot_data.get("index_running") and c.bot_data.get("index_progress_id")==q.message.message_id:
            c.bot_data["index_stop"]=True
            sql("UPDATE index_checkpoint SET resume_enabled=FALSE,paused=TRUE WHERE id=1")
            await q.message.reply_text("Indexer will pause after the current batch.")
    elif d=="ixresume":
        if uid!=ADMIN or str(q.message.chat_id)!=LOG_CHANNEL or c.bot_data.get("index_running"):
            return
        rows=sql("SELECT next_id,last_id FROM index_checkpoint WHERE id=1 AND channel=%s AND paused AND next_id<=last_id",(INDEX_CHANNEL,))
        if not rows:
            await q.message.reply_text("No paused indexing job.")
            return
        c.bot_data["index_running"]=True
        c.bot_data["index_stop"]=False
        sql("UPDATE index_checkpoint SET resume_enabled=TRUE,paused=FALSE WHERE id=1")
        c.application.create_task(range_worker(c,*rows[0]))
        await q.message.edit_reply_markup(reply_markup=None)
        await q.message.reply_text("Indexer resumed.")
    elif d=="ixcancel":
        if uid!=ADMIN or str(q.message.chat_id)!=LOG_CHANNEL:
            return
        if c.bot_data.get("index_running") and c.bot_data.get("index_progress_id")==q.message.message_id:
            c.bot_data["index_stop"]=True
            sql("UPDATE index_checkpoint SET resume_enabled=FALSE,paused=FALSE WHERE id=1")
        elif sql("SELECT paused FROM index_checkpoint WHERE id=1 AND paused=TRUE"):
            sql("UPDATE index_checkpoint SET resume_enabled=FALSE,paused=FALSE WHERE id=1")
            await q.message.edit_reply_markup(reply_markup=None)
            await q.message.reply_text("Index cancellation requested.")
    elif d.startswith(("ixyes:","ixno:")):
        if uid!=ADMIN or str(q.message.chat_id)!=LOG_CHANNEL:
            return
        action,end=d.split(":")
        if action=="ixno":
            await q.edit_message_reply_markup(reply_markup=None)
            await q.message.reply_text("Index request rejected.")
            return
        if c.bot_data.get("index_running"):
            await q.message.reply_text("Index already running.")
            return
        last=int(end)
        if not INDEX_CHANNEL or last<1:
            return
        c.bot_data["index_running"]=True
        c.bot_data["index_stop"]=False
        await q.edit_message_reply_markup(reply_markup=None)
        first=sql("SELECT start_id FROM index_start_settings WHERE id=1")[0][0]
        if first>last:
            c.bot_data["index_running"]=False
            await q.message.reply_text("Start ID exceeds last ID. Use /setskip 0.")
            return
        c.application.create_task(range_worker(c,first,last))
        await q.message.reply_text("Index approved. MTProto history scan started.")
    elif d in ("all","free","vip"):
        if q.message.chat.type!="private" or (uid!=ADMIN and not sql("SELECT private_enabled FROM search_preferences WHERE id=1")[0][0]):
            await q.message.reply_text("Private searching is disabled.")
            return
        await listing(q.message,c,d)
    elif d=="noop":
        return
    elif d.split(":")[0] in ("fm","pg","apply","reset","batch","batchyes"):
        await search_callback(u,c,d)
    elif d=="verify" or d.startswith("verify:"):
        await verification_link(u,c,int(d.split(":")[1]) if ":" in d else None)
    elif d=="home":
        await start(u,c)
    elif d=="search":
        await q.message.reply_text("Send movie name or /search Name")
    elif d.startswith("payreview:"):
        if uid!=ADMIN or str(q.message.chat_id)!=LOG_CHANNEL:
            return
        _,action,rid=d.split(":")
        if action not in ("yes","no") or not rid.isascii() or not rid.isdigit():
            return
        if action=="yes":
            now=int(time.time())
            rows=sql("WITH approved AS (UPDATE payment_requests SET status='approved' WHERE id=%s AND status='pending' RETURNING uid,days), grant_vip AS (INSERT INTO members(id,expiry) SELECT uid,%s+days*86400::bigint FROM approved ON CONFLICT(id) DO UPDATE SET expiry=GREATEST(members.expiry,%s)+(EXCLUDED.expiry-%s) RETURNING id) SELECT id FROM grant_vip",(int(rid),now,now,now))
        else:
            rows=sql("UPDATE payment_requests SET status='rejected' WHERE id=%s AND status='pending' RETURNING uid",(int(rid),))
        if not rows:
            await q.message.reply_text("Already processed.")
            return
        await q.edit_message_reply_markup(reply_markup=None)
        await q.message.reply_text("Payment "+("approved" if action=="yes" else "rejected"))
        try:
            await c.bot.send_message(rows[0][0],"VIP activated!" if action=="yes" else "Payment rejected. Contact admin if paid.")
        except Exception:
            logging.warning("Payment notification failed")
    elif d.startswith("payplan:"):
        if q.message.chat.type!="private":
            return
        plan=d.split(":")[1]
        if plan not in STARS_PLANS:
            return
        price,days=STARS_PLANS[plan]
        payload=secrets.token_urlsafe(24)
        sql("INSERT INTO stars_orders(payload,uid,price,days) VALUES (%s,%s,%s,%s)",(payload,uid,price,days))
        await c.bot.send_invoice(chat_id=uid,title=f"VIP membership • {days} days",description=f"One-time VIP membership for {days} days. No automatic renewal.",payload=payload,provider_token="",currency="XTR",prices=[LabeledPrice("VIP membership",price)])
    elif d=="verifyhelp" or d.startswith("verifyhelp:"):
        if q.message.chat.type!="private":
            return
        movie_id=int(d.split(":")[1]) if ":" in d else None
        await q.message.reply_text("1. Tap Verify Now.\n2. Follow the shortlink instructions safely.\n3. Return to the bot via the final Telegram link.\n4. Tap Get File.\nNever share passwords or install unknown apps.",reply_markup=InlineKeyboardMarkup(verification_buttons(movie_id)))
    elif d=="plans":
        await plans_command(u,c)
    elif d=="oldpayment":
        await previous_payment_help(u,c)
    elif d.startswith("utrplan:"):
        if q.message.chat.type!="private" or not LOG_CHANNEL or not os.getenv("BHARATPE_QR_FILE_ID","").strip():
            return
        plan=d.split(":")[1]
        if plan not in STARS_PLANS or not sql("SELECT name FROM plans WHERE name=%s",(plan,)):
            return
        sql("INSERT INTO selected_payment_plan(uid,plan) VALUES (%s,%s) ON CONFLICT(uid) DO UPDATE SET plan=EXCLUDED.plan",(uid,plan))
        await q.message.reply_text("Send the actual 12-digit UTR for your previous payment. Admin will verify the received transaction before approval.")
    elif d=="profile":
        await q.message.reply_text(f"ID: {uid}\nVIP: {'Active' if active(uid) else 'Inactive'}")
    elif d=="trending":
        rows=sql("SELECT c.id,c.name,COUNT(*) FROM movie_popularity p JOIN catalogue c ON c.id=p.movie_id WHERE p.day>=%s GROUP BY c.id,c.name ORDER BY COUNT(*) DESC,c.id DESC LIMIT 10",(int(time.time())//86400-6,))
        if not rows:
            await q.message.reply_text("No trending files yet.",reply_markup=home())
        else:
            await q.message.reply_text("Trending files • last 7 days",reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(n[:65]+f" ({count})",callback_data=f"movie:{i}")] for i,n,count in rows]+[[InlineKeyboardButton("Home",callback_data="home")]]))
    elif d=="requestmovie":
        await q.message.reply_text("Send /request followed by the movie title. Only licensed or authorized content can be added.")
    elif d.startswith("movie:"):
        await deliver_file(u,c,int(d.split(":")[1]))

async def deliver_file(u,c,movie_id):
    if u.effective_chat.type!="private":
        return
    uid=u.effective_user.id
    rows=sql("SELECT name,description,file_id,kind,access FROM catalogue WHERE id=%s",(movie_id,))
    if not rows:
        await u.effective_message.reply_text("Movie not found")
        return False
    if not await subscription_ok(u,c,movie_id):
        return
    n,desc,fid,kind,access=rows[0]
    if uid!=ADMIN and not active(uid) and verification_settings()[0] and not verified(uid):
        await verification_link(u,c,movie_id)
        return
    if fid:
        send={"video":u.effective_message.reply_video,"document":u.effective_message.reply_document,"photo":u.effective_message.reply_photo}.get(kind)
        if send:
            enabled,minutes=sql("SELECT enabled,minutes FROM delete_settings WHERE id=1")[0]
            caption="📂 VJ • FILE DELIVERY\n\n"+(n or "Untitled")[:650]+"\n\n"+("💎 Premium Access" if active(uid) else "📁 Catalogue File")
            if enabled:
                caption+=f"\n⚠️ This message will be deleted after {minutes} minutes."
            sent=await send(fid,caption=caption,protect_content=sql("SELECT protect FROM search_preferences WHERE id=1")[0][0],reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("💎 Premium",callback_data="plans"),InlineKeyboardButton("🏠 Home",callback_data="home")]]))
            if uid!=ADMIN:
                sql("INSERT INTO movie_popularity VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",(movie_id,uid,int(time.time())//86400))
            if enabled:
                sql("INSERT INTO pending_deletes VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",(sent.chat_id,sent.message_id,int(time.time())+minutes*60))
            return True
    if not fid and kind=="text":
        await u.effective_message.reply_text((n or "Untitled")[:150]+"\n"+(desc or "")[:3000])
        return True
    await u.effective_message.reply_text("File unavailable.")
    return False

def group_filter_enabled(chat_id):
    return bool(sql("SELECT id FROM filter_groups WHERE id=%s AND enabled",(chat_id,)))


async def group_search(u,c):
    if not group_filter_enabled(u.effective_chat.id) or not u.effective_user or u.effective_user.is_bot:
        return
    name=u.effective_message.text.strip()
    if 2<=len(name)<=150 and not name.startswith(("http://","https://","@","#")):
        await listing(u.effective_message,c,name=name)


async def plans_command(u,c):
    if u.effective_chat.type!="private":
        await u.effective_message.reply_text("Open the private bot to view Premium.")
        return
    keys=[[InlineKeyboardButton(f"{days} days • ⭐ {price}",callback_data="payplan:"+n)] for n,(price,days) in STARS_PLANS.items()]
    if LOG_CHANNEL and os.getenv("BHARATPE_QR_FILE_ID","").strip():
        keys.append([InlineKeyboardButton("Previous BharatPe payment / UTR",callback_data="oldpayment")])
    await u.effective_message.reply_text("💎 VJ • PREMIUM CLUB\n\n⚡ Skip all verification\n⭐ Automatic activation after Telegram Stars payment\n\nChoose your membership duration:",reply_markup=InlineKeyboardMarkup(keys))


async def previous_payment_help(u,c):
    if u.effective_chat.type!="private":
        return
    if not LOG_CHANNEL or not os.getenv("BHARATPE_QR_FILE_ID","").strip():
        await u.effective_message.reply_text("Payment receipt review is unavailable. Contact admin.")
        return
    keys=[[InlineKeyboardButton(f"{days} days • ₹{price}",callback_data=f"utrplan:{plan}")] for plan,price,days in sql("SELECT name,price,days FROM plans ORDER BY days")]
    await u.effective_message.reply_text("Already paid via BharatPe? Select the plan for your actual previous payment, then send its UTR. Admin checks the received transaction before approving. This is for reviewing existing payments, not a new purchase.",reply_markup=InlineKeyboardMarkup(keys))


async def search(u,c):
    if u.effective_chat.type=="private" and u.effective_user.id!=ADMIN and not sql("SELECT private_enabled FROM search_preferences WHERE id=1")[0][0]:
        await u.effective_message.reply_text("Private searching is disabled.")
        return
    if u.effective_chat.type!="private" and not group_filter_enabled(u.effective_chat.id):
        return
    await listing(u.effective_message,c,name=" ".join(c.args) if c.args else "")

async def submit_utr(u,c):
    m=u.effective_message
    if m.chat.type!="private":
        return
    if not LOG_CHANNEL or not os.getenv("BHARATPE_QR_FILE_ID","").strip():
        await m.reply_text("Payment setup pending.")
        return
    args=list(c.args or [])
    if len(args)==1:
        selected=sql("SELECT plan FROM selected_payment_plan WHERE uid=%s",(u.effective_user.id,))
        if not selected:
            await m.reply_text("Use /utr PLAN UTR for an existing BharatPe payment (e.g. /utr month YOUR_UTR).")
            return
        args=[selected[0][0],args[0]]
    if len(args)!=2 or len(args[1])!=12 or not args[1].isascii() or not args[1].isdigit():
        await m.reply_text("Use /utr month 123456789012 with your actual plan and UTR.")
        return
    plan,utr=args
    rows=sql("SELECT price,days FROM plans WHERE name=%s",(plan,))
    if not rows:
        await m.reply_text("Invalid plan.")
        return
    price,days=rows[0]
    uid=u.effective_user.id
    saved=sql("INSERT INTO payment_requests(uid,plan,price,days,utr) VALUES (%s,%s,%s,%s,%s) ON CONFLICT(utr) DO NOTHING RETURNING id",(uid,plan,price,days,utr))
    if not saved:
        saved=sql("SELECT id FROM payment_requests WHERE utr=%s AND uid=%s AND plan=%s AND status='pending'",(utr,uid,plan))
        if not saved:
            await m.reply_text("UTR already submitted. Contact admin.")
            return
    rid=saved[0][0]
    try:
        await c.bot.send_message(int(LOG_CHANNEL),f"#PaymentRequest\nUser: {uid}\nPlan: {plan}\nAmount: ₹{price}\nUTR: {utr}\nVerify actual received payment in BharatPe before approving.",reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Accept",callback_data=f"payreview:yes:{rid}"),InlineKeyboardButton("Reject",callback_data=f"payreview:no:{rid}")]]))
    except Exception:
        await m.reply_text("Request saved but log delivery failed. Retry the same command.")
        return
    sql("DELETE FROM selected_payment_plan WHERE uid=%s",(uid,))
    await m.reply_text("UTR submitted. Awaiting admin verification.")

async def text_search(u,c):
    value=u.effective_message.text.strip()
    if len(value)==12 and value.isascii() and value.isdigit() and sql("SELECT plan FROM selected_payment_plan WHERE uid=%s",(u.effective_user.id,)):
        old_args=c.args
        try:
            c.args=[value]
            await submit_utr(u,c)
        finally:
            c.args=old_args
        return
    if u.effective_user.id!=ADMIN and not sql("SELECT private_enabled FROM search_preferences WHERE id=1")[0][0]:
        return
    await listing(u.effective_message,c,name=value)

async def myid(u,c):
    await u.effective_message.reply_text(str(u.effective_user.id))

async def legacy_range_worker(c,first,last):
    import asyncio
    from telegram.error import RetryAfter, BadRequest, Forbidden
    storage=os.getenv("INDEX_STORAGE_ID","").strip()
    if not storage or not storage.startswith("-100") or not storage[1:].isdigit() or storage in (INDEX_CHANNEL,LOG_CHANNEL):
        c.bot_data["index_running"]=False
        await c.bot.send_message(ADMIN,"Configure a separate private INDEX_STORAGE_ID channel.")
        return
    added=skipped=0
    fetched=duplicates=missing=nonmedia=errors=0
    progress=None
    last_update=0
    next_id=first
    async def show_progress(final=False):
        nonlocal progress,last_update
        if not LOG_CHANNEL:
            return
        now=time.monotonic()
        if not final and now-last_update<10:
            return
        last_update=now
        status=("Completed" if next_id>last else "Stopped") if final else "Running"
        msg=f"⚡ VJ • SMART INDEXER | {status}\n\nMessage IDs checked: {next_id-first}/{last-first+1}\nTotal messages fetched: {fetched}\nTotal files saved: {added}\nDuplicate files skipped: {duplicates}\nMissing messages skipped: {missing}\nNon-media / unnamed skipped: {nonmedia}\nErrors occurred: {errors}\nNext ID: {next_id}"
        markup=None if final else InlineKeyboardMarkup([[InlineKeyboardButton("Cancel Indexing",callback_data="ixcancel")]])
        try:
            if progress:
                await progress.edit_text(msg,reply_markup=markup)
            else:
                progress=await c.bot.send_message(int(LOG_CHANNEL),msg,reply_markup=markup)
                c.bot_data["index_progress_id"]=progress.message_id
        except Exception:
            logging.warning("Index progress update failed")
    sql("INSERT INTO index_checkpoint(id,channel,next_id,last_id,resume_enabled) VALUES (1,%s,%s,%s,TRUE) ON CONFLICT(id) DO UPDATE SET channel=EXCLUDED.channel,next_id=EXCLUDED.next_id,last_id=EXCLUDED.last_id,resume_enabled=TRUE",(INDEX_CHANNEL,first,last))
    try:
        await show_progress()
        for mid in range(first,last+1):
            next_id=mid
            if c.bot_data.get("index_stop"):
                break
            try:
                forwarded=await c.bot.forward_message(chat_id=int(storage),from_chat_id=int(INDEX_CHANNEL),message_id=mid,disable_notification=True)
            except RetryAfter as exc:
                errors+=1
                await asyncio.sleep(float(exc.retry_after)+1)
                break
            except Forbidden:
                errors+=1
                await send_log(c,f"Index stopped at {mid}: channel access denied. Check source and storage permissions.")
                sql("UPDATE index_checkpoint SET resume_enabled=FALSE WHERE id=1")
                break
            except BadRequest as exc:
                logging.warning("Index message %s: %s",mid,str(exc))
                if mid==first or "protected" in str(exc).lower() or "can\'t be forwarded" in str(exc).lower():
                    await send_log(c,f"Index diagnostic at message {mid}: {str(exc)[:300]}")
                if "protected" in str(exc).lower() or "can't be forwarded" in str(exc).lower():
                    errors+=1
                    sql("UPDATE index_checkpoint SET resume_enabled=FALSE WHERE id=1")
                    break
                if "not found" in str(exc).lower():
                    missing+=1
                else:
                    errors+=1
                skipped+=1
                next_id=mid+1
                sql("UPDATE index_checkpoint SET next_id=%s WHERE id=1",(next_id,))
                await show_progress()
                await asyncio.sleep(1.1)
                continue
            try:
                fetched+=1
                media=forwarded.video or forwarded.document
                rows=index_media(forwarded)
                if not rows:
                    if media and (media.file_name or (forwarded.caption or "").strip()):
                        duplicates+=1
                    else:
                        nonmedia+=1
                added+=bool(rows)
                skipped+=not bool(rows)
                next_id=mid+1
                sql("UPDATE index_checkpoint SET next_id=%s WHERE id=1",(next_id,))
            finally:
                try:
                    await forwarded.delete()
                except Exception:
                    pass
            await show_progress()
            await asyncio.sleep(1.1)
    finally:
        await show_progress(final=True)
        c.bot_data.pop("index_progress_id",None)
        c.bot_data["index_running"]=False
        summary=f"Index ended. Added: {added}; skipped: {skipped}; next ID: {next_id}; end ID: {last}"
        await c.bot.send_message(ADMIN,summary)
        await send_log(c,summary)

async def range_worker(c,first,last):
    from history_index import history_worker
    await history_worker(c,first,last,sql,INDEX_CHANNEL,LOG_CHANNEL,INDEX_ACCESS,ADMIN,send_log)

async def admin_panel(m,edit=False):
    users=sql("SELECT COUNT(*),COUNT(*) FILTER (WHERE joined_at>%s) FROM users",(int(time.time())-86400,))[0]
    members=sql("SELECT COUNT(*) FROM members WHERE expiry>%s",(int(time.time()),))[0][0]
    files=sql("SELECT COUNT(*) FROM catalogue")[0][0]
    keys=[]
    for label,action,table in (("Force Subscribe","fsub","fsub_settings"),("Verification","verify","verification_settings"),("Auto Delete","delete","delete_settings")):
        enabled=sql("SELECT enabled FROM "+table+" WHERE id=1")[0][0]
        keys.append([InlineKeyboardButton(label+": "+("ON" if enabled else "OFF"),callback_data="adm:"+action)])
    private_enabled,protect=sql("SELECT private_enabled,protect FROM search_preferences WHERE id=1")[0]
    keys.append([InlineKeyboardButton("Private search: "+("ON" if private_enabled else "OFF"),callback_data="adm:pm"),InlineKeyboardButton("Protect files: "+("ON" if protect else "OFF"),callback_data="adm:protect")])
    keys.append([InlineKeyboardButton("Verification details",callback_data="adm:verifystatus"),InlineKeyboardButton("Refresh Stats",callback_data="adm:refresh")])
    await m.reply_text(f"⚙️ ADMIN CONTROL PANEL\nUsers: {users[0]}\nNew users (24h): {users[1]}\nActive VIP: {members}\nCatalogue: {files}\nUse /commands for advanced controls. /logs for recent errors.",reply_markup=InlineKeyboardMarkup(keys))

async def access_guard(u,c):
    if not u.effective_user or u.effective_user.id==ADMIN or not u.effective_chat:
        return
    if not (u.message or u.callback_query):
        return
    if u.effective_chat.type!="private" and not group_filter_enabled(u.effective_chat.id):
        return
    banned=sql("SELECT uid FROM banned_users WHERE uid=%s",(u.effective_user.id,))
    maintenance=sql("SELECT maintenance FROM bot_preferences WHERE id=1")[0][0]
    if banned or maintenance:
        msg="Access restricted. Contact admin." if banned else "Bot is under maintenance. Please try later."
        if u.callback_query:
            await u.callback_query.answer(msg,show_alert=True)
        else:
            await u.effective_message.reply_text(msg)
        raise ApplicationHandlerStop

async def request_movie(u,c):
    if u.effective_chat.type!="private":
        return
    title=" ".join(c.args).strip()
    if not title or len(title)>200:
        await u.effective_message.reply_text("Use /request Movie Name (max 200 characters).")
        return
    uid=u.effective_user.id
    now=int(time.time())
    if sql("SELECT id FROM movie_requests WHERE uid=%s AND created>%s LIMIT 1",(uid,now-300)):
        await u.effective_message.reply_text("Please wait 5 minutes before another request.")
        return
    rid=sql("INSERT INTO movie_requests(uid,title,created) VALUES (%s,%s,%s) RETURNING id",(uid,title,now))[0][0]
    await send_log(c,f"#MovieRequest {rid}\nTitle: {title}")
    await u.effective_message.reply_text(f"Request #{rid} saved.")

async def admin(u,c):
    if not u.effective_user or u.effective_user.id!=ADMIN:
        return
    m=u.effective_message
    cmd=m.text.split()[0].split("@")[0].lower()
    a=c.args
    try:
        if cmd in ("/ban","/unban","/maintenanceon","/maintenanceoff","/setwelcome","/requests"):
            if m.chat.type!="private":
                return
            if cmd in ("/ban","/unban"):
                target=int(a[0])
                if target==ADMIN:
                    raise ValueError()
                if cmd=="/ban":
                    sql("INSERT INTO banned_users VALUES (%s) ON CONFLICT DO NOTHING",(target,))
                else:
                    sql("DELETE FROM banned_users WHERE uid=%s",(target,))
            elif cmd in ("/maintenanceon","/maintenanceoff"):
                sql("UPDATE bot_preferences SET maintenance=%s WHERE id=1",(cmd=="/maintenanceon",))
            elif cmd=="/setwelcome":
                welcome=" ".join(a).strip()
                if not welcome or len(welcome)>2000:
                    raise ValueError()
                sql("UPDATE bot_preferences SET welcome=%s WHERE id=1",(welcome,))
            else:
                rows=sql("SELECT id,title FROM movie_requests ORDER BY id DESC LIMIT 15")
                await m.reply_text("\n".join(f"{i}: {title}" for i,title in rows) or "No requests.")
                return
            await m.reply_text("Updated.")
            return
        if cmd in ("/groupfilteron","/groupfilteroff"):
            if m.chat.type not in ("group","supergroup"):
                await m.reply_text("Use this command in the group you want to configure.")
                return
            sql("INSERT INTO filter_groups VALUES (%s,%s) ON CONFLICT(id) DO UPDATE SET enabled=EXCLUDED.enabled",(m.chat_id,cmd=="/groupfilteron"))
            await m.reply_text("Group filter "+("enabled" if cmd=="/groupfilteron" else "disabled")+". Make bot admin for text auto-filter.")
            return
        if cmd in ("/pmsearchon","/pmsearchoff","/protecton","/protectoff"):
            if m.chat.type!="private":
                return
            column="private_enabled" if cmd.startswith("/pmsearch") else "protect"
            sql("UPDATE search_preferences SET "+column+"=%s WHERE id=1",(cmd.endswith("on"),))
            await m.reply_text("Setting updated.")
            return
        if cmd in ("/verifystages","/verifystatus"):
            if m.chat.type!="private":
                return
            if cmd=="/verifystages":
                stages=int(a[0])
                second=int(a[1]) if len(a)>1 else 4
                third=int(a[2]) if len(a)>2 else 4
                if stages not in (1,2,3) or min(second,third)<1 or max(second,third)>168:
                    raise ValueError()
                enabled,hours=verification_settings()
                if (second if stages>=2 else 0)+(third if stages>=3 else 0)>=hours:
                    await m.reply_text("Stage gaps must total less than /setverify hours.")
                    return
                sql("UPDATE verification_settings SET stages=%s,second_gap=%s,third_gap=%s WHERE id=1",(stages,second,third))
            enabled,hours,stages,second,third=verification_policy()
            await m.reply_text(f"Verification: {'ON' if enabled else 'OFF'}\nWindow: {hours} hours\nStages: {stages}\nStage gaps: {second}h / {third}h\nShortener: SoftURL (existing SOFTURL_API)\nPremium: bypass all stages.")
            return
        if cmd in ("/deleteon","/deleteoff","/setdelete"):
            if cmd=="/setdelete":
                minutes=int(a[0])
                if not 1<=minutes<=1440:
                    raise ValueError()
                sql("UPDATE delete_settings SET minutes=%s WHERE id=1",(minutes,))
                await m.reply_text(f"New files expire after {minutes} minutes.")
            else:
                sql("UPDATE delete_settings SET enabled=%s WHERE id=1",(cmd=="/deleteon",))
                await m.reply_text("Auto delete updated for future deliveries.")
            return
        if cmd=="/fsubadd":
            channel=int(a[0])
            link=a[1]
            parsed=urlparse(link)
            if channel>=0 or parsed.scheme!="https" or parsed.netloc!="t.me" or not parsed.path.strip("/"):
                raise ValueError()
            try:
                chat=await c.bot.get_chat(channel)
                member=await c.bot.get_chat_member(channel,c.bot.id)
                if chat.type!="channel" or member.status not in ("administrator","creator"):
                    raise ValueError()
            except Exception:
                await m.reply_text("Make bot admin in the channel and check its ID.")
                return
            sql("INSERT INTO fsub_channels VALUES (%s,%s) ON CONFLICT(id) DO UPDATE SET link=EXCLUDED.link",(channel,link))
            await m.reply_text("Force subscribe channel saved. Ensure the join link matches the channel.")
            return
        if cmd=="/fsubremove":
            sql("DELETE FROM fsub_requests WHERE channel=%s",(int(a[0]),))
            sql("DELETE FROM fsub_channels WHERE id=%s",(int(a[0]),))
            await m.reply_text("Channel removed.")
            return
        if cmd in ("/fsubon","/fsuboff"):
            if cmd=="/fsubon" and not sql("SELECT id FROM fsub_channels LIMIT 1"):
                await m.reply_text("Add a channel first.")
                return
            sql("UPDATE fsub_settings SET enabled=%s WHERE id=1",(cmd=="/fsubon",))
            await m.reply_text("Force subscribe enabled." if cmd=="/fsubon" else "Force subscribe disabled.")
            return
        if cmd=="/fsublist":
            enabled=sql("SELECT enabled FROM fsub_settings WHERE id=1")[0][0]
            await m.reply_text(f"Force subscribe: {enabled}\n"+ "\n".join(str(i) for i,link in sql("SELECT id,link FROM fsub_channels")))
            return
        if cmd=="/setskip":
            if m.chat.type!="private" or len(a)!=1:
                raise ValueError()
            skip=int(a[0])
            if not 0<=skip<=2000000000:
                raise ValueError()
            sql("UPDATE index_start_settings SET start_id=%s WHERE id=1",(skip+1,))
            await m.reply_text(f"Next forwarded index starts at message {skip+1}. Reset with /setskip 0.")
            return
        if cmd=="/indexpause":
            c.bot_data["index_stop"]=True
            sql("UPDATE index_checkpoint SET resume_enabled=FALSE,paused=TRUE WHERE id=1")
            await m.reply_text("Index pause requested.")
            return
        if cmd=="/indexresume":
            if m.chat.type!="private" or c.bot_data.get("index_running"):
                return
            rows=sql("SELECT next_id,last_id FROM index_checkpoint WHERE id=1 AND channel=%s AND next_id<=last_id",(INDEX_CHANNEL,))
            if not rows:
                await m.reply_text("No unfinished index.")
                return
            c.bot_data["index_running"]=True
            c.bot_data["index_stop"]=False
            sql("UPDATE index_checkpoint SET resume_enabled=TRUE,paused=FALSE WHERE id=1")
            c.application.create_task(range_worker(c,*rows[0]))
            await m.reply_text("Index resumed.")
            return
        if cmd=="/index":
            if m.chat.type!="private" or not INDEX_CHANNEL:
                await m.reply_text("Configure index channel and use private chat.")
                return
            if c.bot_data.get("index_running"):
                await m.reply_text("Index already running.")
                return
            if len(a) not in (1,2):
                raise ValueError()
            first,last=(1,int(a[0])) if len(a)==1 else map(int,a)
            if first<1 or last<first or last>2000000000:
                raise ValueError()
            c.bot_data["index_running"]=True
            c.bot_data["index_stop"]=False
            c.application.create_task(range_worker(c,first,last))
            await m.reply_text("Index started. Only import media you have distribution rights to. Use /indexstop to stop.")
            return
        if cmd=="/indexstop":
            c.bot_data["index_stop"]=True
            sql("UPDATE index_checkpoint SET resume_enabled=FALSE,paused=FALSE WHERE id=1")
            await m.reply_text("Cancel requested.")
            return
        if cmd=="/logtest":
            await send_log(c,"Log channel test")
            await m.reply_text("Test attempted. Check your log channel.")
            return
        if cmd=="/indexstatus":
            count=sql("SELECT COUNT(*) FROM catalogue WHERE unique_file_id IS NOT NULL")[0][0]
            checkpoint=sql("SELECT next_id,last_id,paused,resume_enabled FROM index_checkpoint WHERE id=1")
            state=("none" if not checkpoint else f"{checkpoint[0][0]} / {checkpoint[0][1]} (paused={checkpoint[0][2]}, auto_resume={checkpoint[0][3]})")
            configured=bool(os.getenv("API_ID") and os.getenv("API_HASH"))
            await m.reply_text(f"Index channel configured: {bool(INDEX_CHANNEL)}\nMTProto credentials configured: {configured}\nIndexed files: {count}\nCheckpoint: {state}\nRunning: {bool(c.bot_data.get('index_running'))}\nDefault access: {INDEX_ACCESS}")
            return
        if cmd=="/verifyon":
            if not os.getenv("SOFTURL_API","").strip():
                await m.reply_text("Set SOFTURL_API first.")
                return
            sql("UPDATE verification_settings SET enabled=TRUE WHERE id=1")
            await m.reply_text("Verification enabled.")
            return
        if cmd=="/verifyoff":
            sql("UPDATE verification_settings SET enabled=FALSE WHERE id=1")
            await m.reply_text("Verification disabled.")
            return
        if cmd=="/setverify":
            hours=int(a[0])
            if not 1<=hours<=168:
                raise ValueError()
            _,_,stages,second,third=verification_policy()
            if (second if stages>=2 else 0)+(third if stages>=3 else 0)>=hours:
                await m.reply_text("Reduce stage gaps with /verifystages first.")
                return
            sql("UPDATE verification_settings SET hours=%s WHERE id=1",(hours,))
            await m.reply_text(f"New verifications last {hours} hours.")
            return
        if cmd=="/admin":
            if m.chat.type=="private":
                await admin_panel(m)
            return
        if cmd=="/commands":
            await m.reply_text("/addmovie Name | Description | free\nUpload owned/licensed media with caption Name | Description | vip\n/deletemovie ID\n/addvip USER_ID month\n/removevip USER_ID\n/setprice week 9\n/members\n/users\n/broadcast Message\n/verifyon\n/verifyoff\n/setverify 12\n/indexstatus\n/logtest\n/index START_ID END_ID\n/indexpause\n/indexresume\n/setskip 0\n/indexstop\n/fsubadd CHANNEL_ID JOIN_LINK\n/fsubremove CHANNEL_ID\n/fsubon\n/fsuboff\n/fsublist\n/deleteon\n/deleteoff\n/setdelete MINUTES\n/verifystages 3 4 4\n/verifystatus\n/groupfilteron (in group)\n/groupfilteroff\n/pmsearchon | /pmsearchoff\n/protecton | /protectoff")
            return
        if cmd=="/addmovie":
            n,d,v=map(str.strip," ".join(a).split("|",2))
            if not n or v not in ("free","vip"):
                raise ValueError()
            i=sql("INSERT INTO catalogue(name,description,file_id,kind,access) VALUES (%s,%s,'','text',%s) RETURNING id",(n,d,v))[0][0]
            await m.reply_text(f"Movie added: {i}")
        elif cmd=="/deletemovie":
            sql("DELETE FROM catalogue WHERE id=%s",(int(a[0]),))
            await m.reply_text("Deleted")
        elif cmd=="/addvip":
            uid=int(a[0])
            days=sql("SELECT days FROM plans WHERE name=%s",(a[1],))[0][0]
            sql("INSERT INTO members VALUES (%s,%s) ON CONFLICT(id) DO UPDATE SET expiry=GREATEST(members.expiry,%s)+%s",(uid,int(time.time())+days*86400,int(time.time()),days*86400))
            await m.reply_text("VIP activated")
        elif cmd=="/removevip":
            sql("DELETE FROM members WHERE id=%s",(int(a[0]),))
            await m.reply_text("VIP removed")
        elif cmd=="/setprice":
            price=int(a[1])
            if price<0 or a[0] not in ("week","month","quarter","year"):
                raise ValueError()
            sql("UPDATE plans SET price=%s WHERE name=%s",(price,a[0]))
            await m.reply_text("Price updated")
        elif cmd=="/members":
            rows=sql("SELECT id,expiry FROM members WHERE expiry>%s",(int(time.time()),))
            await m.reply_text("Active members: "+str(len(rows))+"\n"+"\n".join(str(i) for i,e in rows[:100]))
        elif cmd=="/users":
            await m.reply_text("Users: "+str(sql("SELECT COUNT(*) FROM users")[0][0]))
        elif cmd=="/broadcast":
            if not a:
                raise ValueError()
            sent=0
            for (uid,) in sql("SELECT id FROM users"):
                try:
                    await c.bot.send_message(uid," ".join(a))
                    sent+=1
                except Exception:
                    pass
                import asyncio
                await asyncio.sleep(0.08)
            await m.reply_text(f"Sent: {sent}")
    except (ValueError,IndexError):
        await m.reply_text("Invalid command. See /admin")

def index_media(m):
    media=m.video or m.document
    if not media:
        return []
    kind="video" if m.video else "document"
    filename=media.file_name or ""
    caption=(m.caption or "").strip()
    name=filename or (caption.splitlines()[0] if caption else "")
    if not name:
        return []
    sql("UPDATE catalogue SET file_size=%s WHERE unique_file_id=%s AND file_size IS NULL",(media.file_size,media.file_unique_id))
    return sql("INSERT INTO catalogue(name,description,file_id,kind,access,unique_file_id,file_size) VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(unique_file_id) DO NOTHING RETURNING id",(name,caption,media.file_id,kind,INDEX_ACCESS,media.file_unique_id,media.file_size))

async def channel_index(u,c):
    m=u.channel_post
    if m and INDEX_CHANNEL and str(m.chat_id)==INDEX_CHANNEL:
        try:
            rows=index_media(m)
            await send_log(c, f"Indexed file ID: {rows[0][0]}" if rows else "Duplicate or unnamed file skipped")
        except Exception:
            await send_log(c,"Channel indexing error")
            raise

async def upload(u,c):
    if u.effective_user.id!=ADMIN:
        return
    m=u.effective_message
    if m.photo and (m.caption or "").strip()=="/welcomephoto":
        await m.reply_text("Set WELCOME_PHOTO_ID in Koyeb to:\n"+m.photo[-1].file_id)
        return
    if m.photo and (m.caption or "").strip()=="/paymentqr":
        await m.reply_text("Set BHARATPE_QR_FILE_ID in Koyeb to:\n"+m.photo[-1].file_id)
        return
    origin=m.forward_origin
    if INDEX_CHANNEL and origin and getattr(origin,"chat",None) and str(origin.chat.id)==INDEX_CHANNEL:
        if LOG_CHANNEL and getattr(origin,"message_id",None):
            end=origin.message_id
            try:
                await c.bot.send_message(int(LOG_CHANNEL),f"#IndexRequest\nChannel ID: {INDEX_CHANNEL}\nLast Message ID: {end}\nOnly approve owned or licensed media.",reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Accept Index",callback_data=f"ixyes:{end}")],[InlineKeyboardButton("Reject Index",callback_data=f"ixno:{end}")]]))
                await m.reply_text("Thank you for the contribution. Wait for admin approval.")
            except Exception:
                await m.reply_text("Log channel unavailable. Check configuration.")
            return
        rows=index_media(m)
        await send_log(c, f"Imported file ID: {rows[0][0]}" if rows else "Duplicate or unnamed file skipped")
        await m.reply_text("Indexed: "+str(rows[0][0]) if rows else "Already indexed or no named video/document.")
        return
    try:
        n,d,a=map(str.strip,(m.caption or "").split("|",2))
        if not n or a not in ("free","vip"):
            raise ValueError()
    except ValueError:
        if m.photo:
            await m.reply_text("Photo received. For payment QR, send with /paymentqr caption.")
            return
        media=m.video or m.document
        if not media:
            return
        d=(m.caption or "").strip()
        n=media.file_name or (d.splitlines()[0] if d else "Video "+media.file_unique_id)
        a="vip"
    kind,fid=("video",m.video.file_id) if m.video else ("document",m.document.file_id) if m.document else ("photo",m.photo[-1].file_id)
    media=m.video or m.document or m.photo[-1]
    rows=sql("INSERT INTO catalogue(name,description,file_id,kind,access,file_size,unique_file_id) VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(unique_file_id) DO NOTHING RETURNING id",(n,d,fid,kind,a,media.file_size,media.file_unique_id))
    await m.reply_text(f"Uploaded: {rows[0][0]} | {n} | {a.upper()}" if rows else "Already indexed.")

async def delete_worker(app):
    import asyncio
    from telegram.error import BadRequest, Forbidden
    while True:
        try:
            for chat,message in sql("SELECT chat,message FROM pending_deletes WHERE due<=%s ORDER BY due LIMIT 50",(int(time.time()),)):
                try:
                    await app.bot.delete_message(chat,message)
                except (BadRequest,Forbidden):
                    pass
                except Exception:
                    continue
                sql("DELETE FROM pending_deletes WHERE chat=%s AND message=%s",(chat,message))
        except Exception:
            logging.warning("Auto delete worker error")
        await asyncio.sleep(10)

async def backup_data(bot):
    import io,json,gzip
    tables=("users","members","plans","catalogue","stars_orders","payment_requests","fsub_channels","fsub_settings","delete_settings","pending_deletes","verification_settings","verified_users","filter_groups","search_preferences","selected_payment_plan","index_checkpoint","vip_reminders","bot_preferences","banned_users","movie_requests","movie_popularity")
    with psycopg.connect(os.environ["DATABASE_URL"],sslmode="require") as db:
        with db.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            data={}
            for table in tables:
                cur.execute("SELECT * FROM "+table)
                data[table]={"columns":[x.name for x in cur.description],"rows":cur.fetchall()}
    payload=gzip.compress(json.dumps(data,default=str).encode())
    if len(payload)>49*1024*1024:
        raise ValueError("Backup exceeds Telegram upload limit")
    await bot.send_document(ADMIN,document=io.BytesIO(payload),filename="vip-backup-"+str(int(time.time()))+".json.gz",caption="Private database snapshot. Keep secure; contains user and payment records.")

async def maintenance_worker(app):
    import asyncio
    while True:
        try:
            now=int(time.time())
            if os.getenv("AUTO_BACKUP","off").lower()=="on":
                rows=sql("SELECT last_run FROM maintenance_jobs WHERE name='backup'")
                if not rows or now-rows[0][0]>=86400:
                    await backup_data(app.bot)
                    sql("INSERT INTO maintenance_jobs VALUES ('backup',%s) ON CONFLICT(name) DO UPDATE SET last_run=EXCLUDED.last_run",(now,))
        except Exception:
            logging.warning("Automatic backup failed")
        try:
            for uid,expiry in sql("SELECT id,expiry FROM members WHERE expiry>%s AND expiry<=%s AND NOT EXISTS (SELECT 1 FROM vip_reminders WHERE vip_reminders.uid=members.id AND vip_reminders.expiry=members.expiry) LIMIT 100",(now,now+86400)):
                try:
                    await app.bot.send_message(uid,"Your VIP membership expires within 24 hours. Open /start to renew.")
                    sql("INSERT INTO vip_reminders VALUES (%s,%s) ON CONFLICT DO NOTHING",(uid,expiry))
                except Exception:
                    continue
        except Exception:
            logging.warning("VIP reminder worker failed")
        await asyncio.sleep(300)

async def backup_command(u,c):
    if u.effective_user.id!=ADMIN or u.effective_chat.type!="private":
        return
    try:
        await backup_data(c.bot)
    except Exception:
        await u.effective_message.reply_text("Backup failed. Check deployment logs.")

async def shutdown_delete(app):
    for key in ("maintenance_task","resume_task"):
        task=app.bot_data.get(key)
        if task:
            task.cancel()
            import asyncio
            await asyncio.gather(task,return_exceptions=True)
    task=app.bot_data.get("delete_task")
    if task:
        task.cancel()
        import asyncio
        await asyncio.gather(task,return_exceptions=True)

async def startup(app):
    import asyncio
    app.bot_data["delete_task"]=asyncio.create_task(delete_worker(app))
    app.bot_data["maintenance_task"]=asyncio.create_task(maintenance_worker(app))
    if INDEX_CHANNEL:
        rows=sql("SELECT next_id,last_id FROM index_checkpoint WHERE id=1 AND channel=%s AND resume_enabled AND next_id<=last_id",(INDEX_CHANNEL,))
        if rows:
            from types import SimpleNamespace
            app.bot_data["index_running"]=True
            app.bot_data["index_stop"]=False
            app.bot_data["resume_task"]=asyncio.create_task(range_worker(SimpleNamespace(bot=app.bot,bot_data=app.bot_data),*rows[0]))
    from datetime import datetime
    from zoneinfo import ZoneInfo
    if LOG_CHANNEL:
        try:
            now=datetime.now(ZoneInfo("Asia/Kolkata"))
            await app.bot.send_message(int(LOG_CHANNEL),f"#BotStartup\nDate: {now:%Y-%m-%d}\nTime: {now:%H:%M:%S}\nTimezone: Asia/Kolkata\nBot initialized")
        except Exception:
            logging.warning("Startup log failed")

async def stars_checkout(u,c):
    q=u.pre_checkout_query
    try:
        rows=sql("SELECT uid,price FROM stars_orders WHERE payload=%s AND charge IS NULL",(q.invoice_payload,))
        ok=bool(rows and rows[0]==(q.from_user.id,q.total_amount) and q.currency=="XTR")
    except Exception:
        ok=False
    await q.answer(ok=ok,error_message=None if ok else "Invalid or unavailable order. Please create a new invoice.")

async def stars_paid(u,c):
    p=u.effective_message.successful_payment
    uid=u.effective_user.id
    if p.currency!="XTR":
        return
    now=int(time.time())
    rows=sql("WITH paid AS (UPDATE stars_orders SET charge=%s WHERE payload=%s AND uid=%s AND price=%s AND charge IS NULL RETURNING uid,days), grant_vip AS (INSERT INTO members(id,expiry) SELECT uid,%s+days*86400::bigint FROM paid ON CONFLICT(id) DO UPDATE SET expiry=GREATEST(members.expiry,%s)+(EXCLUDED.expiry-%s) RETURNING expiry) SELECT expiry FROM grant_vip",(p.telegram_payment_charge_id,p.invoice_payload,uid,p.total_amount,now,now,now))
    if rows:
        await u.effective_message.reply_text("✅ Payment successful! Your VIP membership is active.")
        await send_log(c,f"#StarsPayment\\nUser: {uid}\\nStars: {p.total_amount}\\nVIP activated automatically")
    else:
        await u.effective_message.reply_text("Payment already processed or needs review. Use /paysupport if VIP is not active.")
    raise ApplicationHandlerStop

async def paysupport(u,c):
    if u.effective_chat.type!="private":
        return
    await u.effective_message.reply_text("For payment support, contact the bot administrator. Keep your Telegram Stars receipt.")
    await send_log(c,f"#PaymentSupport User: {u.effective_user.id}")

def main():
    setup()
    app=Application.builder().token(os.environ["BOT_TOKEN"]).post_init(startup).post_stop(shutdown_delete).build()
    app.add_handler(PreCheckoutQueryHandler(stars_checkout),group=-2)
    app.add_handler(MessageHandler(filters.SUCCESSFUL_PAYMENT,stars_paid),group=-2)
    app.add_handler(CommandHandler("paysupport",paysupport),group=-2)
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE | filters.ChatType.GROUPS,access_guard),group=-1)
    app.add_handler(CallbackQueryHandler(access_guard),group=-1)
    app.add_handler(CommandHandler("request",request_movie))
    app.add_handler(CommandHandler("utr",submit_utr))
    app.add_handler(CommandHandler("plans",plans_command))
    app.add_error_handler(capture_error)
    app.add_handler(CommandHandler("logs",logs_command))
    app.add_handler(CommandHandler("backup",backup_command))
    app.add_handler(CommandHandler("start",start))
    app.add_handler(CommandHandler("verify",verification_link))
    app.add_handler(CommandHandler("myid",myid))
    app.add_handler(CommandHandler("search",search))
    app.add_handler(CommandHandler("movies",search))
    app.add_handler(CommandHandler(["ban","unban","maintenanceon","maintenanceoff","setwelcome","requests","admin","commands","addmovie","deletemovie","addvip","removevip","setprice","members","users","broadcast","verifyon","verifyoff","setverify","indexstatus","logtest","index","indexstop","indexpause","indexresume","setskip","fsubadd","fsubremove","fsubon","fsuboff","fsublist","deleteon","deleteoff","setdelete","verifystages","verifystatus","groupfilteron","groupfilteroff","pmsearchon","pmsearchoff","protecton","protectoff"],admin))
    app.add_handler(ChatJoinRequestHandler(join_request))
    app.add_handler(ChatMemberHandler(membership_changed,ChatMemberHandler.CHAT_MEMBER))
    app.add_handler(CallbackQueryHandler(buttons))
    app.add_handler(MessageHandler(filters.UpdateType.CHANNEL_POST & (filters.VIDEO | filters.Document.ALL),channel_index))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & (filters.VIDEO | filters.Document.ALL | filters.PHOTO),upload))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.TEXT & ~filters.COMMAND,text_search))
    app.add_handler(MessageHandler(filters.ChatType.GROUPS & filters.TEXT & ~filters.COMMAND,group_search))
    app.run_webhook(listen="0.0.0.0",port=int(os.getenv("PORT","8000")),url_path="telegram",webhook_url=os.environ["WEBHOOK_URL"].rstrip("/")+"/telegram",secret_token=os.environ["WEBHOOK_SECRET"],bootstrap_retries=5,allowed_updates=["message","callback_query","channel_post","chat_join_request","chat_member","pre_checkout_query"])

if __name__=="__main__":
    main()

