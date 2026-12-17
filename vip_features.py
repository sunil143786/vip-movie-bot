"""Private user features for an authorized media catalogue, independent per bot DB."""
import asyncio
import hashlib
import os
import re
import secrets
import time
from collections import OrderedDict
from datetime import datetime, timezone
from urllib.parse import urlencode, urlparse

import httpx
import usage_examples
import price_settings
import locale_ui
from telegram import InlineKeyboardButton as B, InlineKeyboardMarkup as M, LabeledPrice

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS vip_user_settings (uid BIGINT PRIMARY KEY, lang TEXT NOT NULL DEFAULT 'en' CHECK(lang IN ('en','hi','ta','te')), alerts BOOLEAN NOT NULL DEFAULT FALSE, alert_cursor BIGINT NOT NULL DEFAULT 0, alert_next BIGINT NOT NULL DEFAULT 0, history BOOLEAN NOT NULL DEFAULT TRUE)",
    "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='vip_user_settings'::regclass "
    "AND conname='vip_user_settings_lang_check' AND strpos(pg_get_constraintdef(oid), '''ta''') = 0) THEN "
    "ALTER TABLE vip_user_settings DROP CONSTRAINT vip_user_settings_lang_check, "
    "ADD CONSTRAINT vip_user_settings_lang_check CHECK(lang IN ('en','hi','ta','te')); END IF; END; $$",
    "CREATE TABLE IF NOT EXISTS vip_watchlist (uid BIGINT NOT NULL, movie_id BIGINT NOT NULL REFERENCES catalogue(id) ON DELETE CASCADE, saved_at BIGINT NOT NULL, PRIMARY KEY(uid,movie_id))",
    "CREATE TABLE IF NOT EXISTS vip_history (uid BIGINT NOT NULL, movie_id BIGINT NOT NULL REFERENCES catalogue(id) ON DELETE CASCADE, seen_at BIGINT NOT NULL, PRIMARY KEY(uid,movie_id))",
    "CREATE INDEX IF NOT EXISTS vip_history_seen ON vip_history(seen_at)",
    "CREATE TABLE IF NOT EXISTS vip_codes (digest TEXT PRIMARY KEY, days INT NOT NULL CHECK(days BETWEEN 1 AND 365), remaining INT NOT NULL CHECK(remaining>=0), expires BIGINT NOT NULL, created BIGINT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS vip_code_claims (digest TEXT NOT NULL REFERENCES vip_codes(digest) ON DELETE CASCADE, uid BIGINT NOT NULL, PRIMARY KEY(digest,uid))",
    "CREATE TABLE IF NOT EXISTS vip_release_events (id BIGSERIAL PRIMARY KEY, movie_id BIGINT NOT NULL UNIQUE REFERENCES catalogue(id) ON DELETE CASCADE, created BIGINT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS vip_search_counts (day BIGINT PRIMARY KEY, searches BIGINT NOT NULL DEFAULT 0)",
    "ALTER TABLE stars_orders ADD COLUMN IF NOT EXISTS recipient BIGINT",
    "CREATE TABLE IF NOT EXISTS vip_upcoming (id BIGSERIAL PRIMARY KEY, title TEXT NOT NULL, release_at BIGINT NOT NULL, created BIGINT NOT NULL, UNIQUE(title,release_at))",
    "CREATE INDEX IF NOT EXISTS vip_upcoming_date ON vip_upcoming(release_at)",
    "CREATE TABLE IF NOT EXISTS vip_discount_codes (digest TEXT PRIMARY KEY, price INT NOT NULL CHECK(price>0), original_price INT NOT NULL CHECK(original_price>price), days INT NOT NULL CHECK(days BETWEEN 1 AND 365), remaining INT NOT NULL CHECK(remaining>=0), expires BIGINT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS vip_discount_claims (digest TEXT NOT NULL REFERENCES vip_discount_codes(digest), uid BIGINT NOT NULL, payload TEXT NOT NULL UNIQUE, PRIMARY KEY(digest,uid))",
)
BACKUP_TABLES=("vip_user_settings","vip_watchlist","vip_history","vip_codes","vip_code_claims","vip_release_events","vip_search_counts","vip_upcoming","vip_discount_codes","vip_discount_claims")
STATE_TTL=600
MAX_ID=9223372036854775807
META_CACHE=OrderedDict()
META_LIMIT=asyncio.Semaphore(3)


def setup(sql):
    for statement in SCHEMA:
        sql(statement)


def tr(lang,en,hi):
    return locale_ui.translated(lang,en,hi)


def private(u):
    return bool(u.effective_user and u.effective_chat and u.effective_chat.type=="private")


def valid_id(value):
    return bool(value.isascii() and value.isdecimal() and len(value)<=19 and 0<int(value)<=MAX_ID)


def clear_state(c):
    if getattr(c,"user_data",None) is not None:
        c.user_data.pop("vip_input",None)


def set_state(c,kind):
    for key in ("font_until","voice_until","voice_lang","ai_photo","support_mode"):
        c.user_data.pop(key,None)
    c.user_data["vip_input"]={"kind":kind,"until":time.time()+STATE_TTL}


async def lang_for(db,uid):
    rows=await db("SELECT lang FROM vip_user_settings WHERE uid=%s",(uid,))
    return rows[0][0] if rows else "en"


async def welcome_status(db,uid):
    rows=await db("SELECT COALESCE((SELECT lang FROM vip_user_settings WHERE uid=%s),'en'),EXISTS(SELECT 1 FROM members WHERE id=%s AND expiry>%s)", (uid,uid,int(time.time())))
    return rows[0] if rows else ("en",False)


def menu_labels(lang):
    return [[B(tr(lang,"🔎 Smart Search","🔎 स्मार्ट सर्च"),callback_data="vf:search"),B(tr(lang,"🎬 Movie Details","🎬 फ़िल्म जानकारी"),callback_data="vf:details")],
            [B(tr(lang,"❤️ Favourites / Watchlist","❤️ पसंदीदा"),callback_data="vf:watchlist"),B(tr(lang,"📜 History","📜 हिस्ट्री"),callback_data="vf:history")],
            [B(tr(lang,"🎟️ Redeem Code","🎟️ कूपन"),callback_data="vf:redeem"),B(tr(lang,"🎁 Gift VIP","🎁 VIP गिफ्ट"),callback_data="vf:gift")],
            [B(tr(lang,"🔔 New Movie Alerts","🔔 नई फ़िल्म की सूचना"),callback_data="vf:alerts"),B(tr(lang,"🌐 Language","🌐 भाषा"),callback_data="vf:language")],
            [B(tr(lang,"👑 My VIP","👑 मेरा VIP"),callback_data="vf:vip"),B(tr(lang,"🎟️ Discount Coupon","🎟️ डिस्काउंट कूपन"),callback_data="vf:coupon")],
            [B(tr(lang,"📅 Coming Soon","📅 जल्द आ रहा है"),callback_data="vf:coming"),B(tr(lang,"🎲 Surprise Me","🎲 सरप्राइज़"),callback_data="vf:surprise")]]


def delivery_keys(mid):
    return [B("❤️ Save",callback_data=f"vf:save:{mid}"),B("🎬 Details",callback_data=f"vf:detail:{mid}")]


async def record_delivery(db,uid,mid):
    now=int(time.time())
    await db("INSERT INTO vip_history(uid,movie_id,seen_at) SELECT %s,%s,%s WHERE COALESCE((SELECT history FROM vip_user_settings WHERE uid=%s),TRUE) AND EXISTS(SELECT 1 FROM catalogue WHERE id=%s) ON CONFLICT(uid,movie_id) DO UPDATE SET seen_at=EXCLUDED.seen_at",(uid,mid,now,uid,mid))
    await db("DELETE FROM vip_history WHERE uid=%s AND movie_id IN (SELECT movie_id FROM vip_history WHERE uid=%s ORDER BY seen_at DESC,movie_id DESC OFFSET 50)",(uid,uid))


async def record_search(db):
    await db("INSERT INTO vip_search_counts(day,searches) VALUES (%s,1) ON CONFLICT(day) DO UPDATE SET searches=vip_search_counts.searches+1",(int(time.time())//86400,))


async def record_release(db,mid):
    await db("INSERT INTO vip_release_events(movie_id,created) SELECT %s,%s WHERE EXISTS(SELECT 1 FROM catalogue WHERE id=%s) ON CONFLICT(movie_id) DO NOTHING",(mid,int(time.time()),mid))


async def show_list(m,db,uid,kind,lang):
    table,order=("vip_watchlist","saved_at") if kind=="watchlist" else ("vip_history","seen_at")
    rows=await db(f"SELECT c.id,c.name FROM {table} v JOIN catalogue c ON c.id=v.movie_id WHERE v.uid=%s ORDER BY v.{order} DESC,c.id DESC LIMIT 20",(uid,))
    keys=[]
    for mid,name in rows:
        row=[B((name or "Video")[:55],callback_data=f"movie:{mid}")]
        if kind=="watchlist": row.append(B("✖",callback_data=f"vf:remove:{mid}"))
        keys.append(row)
    title=tr(lang,"❤️ Watchlist","❤️ पसंदीदा सूची") if kind=="watchlist" else tr(lang,"📜 Your file history","📜 आपकी फ़ाइल हिस्ट्री")
    if kind=="history":
        settings=await db("SELECT history FROM vip_user_settings WHERE uid=%s",(uid,))
        enabled=settings[0][0] if settings else True
        keys.append([B(tr(lang,"Clear history","हिस्ट्री हटाएँ"),callback_data="vf:historyclear"),B(tr(lang,"History: ","हिस्ट्री: ")+("ON" if enabled else "OFF"),callback_data="vf:historytoggle")])
        title+="\n"+tr(lang,"Private • last 20 shown; up to 50 kept for 30 days.","निजी • नवीनतम 20 दिखेंगे; अधिकतम 50, 30 दिन तक।")
    if not rows: title+="\n\n"+tr(lang,"Nothing here yet.","अभी सूची खाली है।")
    keys.append([B(tr(lang,"Back","वापस"),callback_data="home")])
    await m.reply_text(title,reply_markup=M(keys))


async def alerts_page(m,db,uid,lang):
    rows=await db("SELECT alerts FROM vip_user_settings WHERE uid=%s",(uid,))
    on=bool(rows and rows[0][0])
    await m.reply_text(tr(lang,"🔔 New catalogue alerts\nOpt in for at most one daily digest of newly added authorized files; historical imports are excluded.","🔔 नई फ़ाइलों की सूचना\nदिन में अधिकतम एक सूचना। पुरानी इंडेक्सिंग शामिल नहीं होगी।"),reply_markup=M([[B(("ON" if on else "OFF")+" • "+tr(lang,"Change","बदलें"),callback_data="vf:alerttoggle")],[B("Back",callback_data="home")]]))


async def alert_worker_once(bot,db,now=None):
    now=int(time.time()) if now is None else now
    await db("DELETE FROM vip_history WHERE seen_at<%s",(now-30*86400,))
    await db("DELETE FROM vip_release_events WHERE created<%s",(now-7*86400,))
    targets=await db("SELECT s.uid,s.alert_cursor,s.lang FROM vip_user_settings s JOIN users u ON u.id=s.uid JOIN bot_preferences p ON p.id=1 WHERE s.alerts AND s.alert_next<=%s AND NOT p.maintenance AND NOT EXISTS(SELECT 1 FROM banned_users b WHERE b.uid=s.uid) AND EXISTS(SELECT 1 FROM vip_release_events e WHERE e.id>s.alert_cursor) ORDER BY s.alert_next LIMIT 20",(now,))
    for uid,cursor,lang in targets:
        latest=await db("SELECT MAX(id) FROM vip_release_events WHERE id>%s",(cursor,))
        end=latest[0][0] if latest else None
        if not end: continue
        rows=await db("SELECT c.name FROM vip_release_events e JOIN catalogue c ON c.id=e.movie_id WHERE e.id>%s AND e.id<=%s ORDER BY e.id DESC LIMIT 5",(cursor,end))
        # A claim before delivery ensures at-most-once per daily interval, even on restart.
        claimed=await db("UPDATE vip_user_settings SET alert_cursor=%s,alert_next=%s WHERE uid=%s AND alerts AND alert_cursor=%s AND alert_next<=%s RETURNING uid",(end,now+86400,uid,cursor,now))
        if not claimed or not rows: continue
        try:
            await bot.send_message(uid,tr(lang,"🔔 New catalogue additions","🔔 नई फ़ाइलें")+"\n\n"+"\n".join("• "+(r[0] or "Video")[:100] for r in rows),reply_markup=M([[B(tr(lang,"Recent files","नई फ़ाइलें"),callback_data="all"),B(tr(lang,"Alert settings","सूचना सेटिंग"),callback_data="vf:alerts")]]))
        except Exception:
            # Blocked/failed sends do not trigger bursts of retry messages.
            pass


def is_redeem_code(value):
    """Exact issued free VIP code; do not interpret arbitrary movie titles as codes."""
    return isinstance(value,str) and re.fullmatch(r"VJ-[A-Fa-f0-9]{16}",value.strip(),re.IGNORECASE|re.ASCII) is not None


def code_hash(code):
    return hashlib.sha256(code.strip().upper().encode()).hexdigest()


async def make_code(m,db,days,uses,hours):
    if not (1<=days<=365 and 1<=uses<=100 and 1<=hours<=720):
        await m.reply_text(usage_examples.MAKECODE_HELP)
        return
    code="VJ-"+secrets.token_hex(8).upper()
    now=int(time.time())
    await db("INSERT INTO vip_codes(digest,days,remaining,expires,created) VALUES (%s,%s,%s,%s,%s)",(code_hash(code),days,uses,now+hours*3600,now))
    await m.reply_text(f"🎟️ New redeem code\n\n{code}\nVIP: {days} days • {uses} use(s) • expires in {hours} hours.\nShare only with intended recipients. They can send the code alone in the private bot chat (no command needed). The plaintext code is shown once.")


async def redeem(m,db,uid,value,lang):
    if not is_redeem_code(value):
        await m.reply_text(tr(lang,"Invalid code format. Example format: VJ-0123456789ABCDEF (sample only; send the actual issued code).","रिडीम कोड सही नहीं है। उदाहरण: VJ-0123456789ABCDEF (सिर्फ उदाहरण; अपना असली कोड भेजें)।"))
        return
    now=int(time.time())
    # Atomic row lock, per-user unique claim, decrement and membership extension.
    rows=await db("WITH eligible AS (SELECT digest,days FROM vip_codes WHERE digest=%s AND remaining>0 AND expires>%s FOR UPDATE), "
                  "claimed AS (INSERT INTO vip_code_claims(digest,uid) SELECT digest,%s FROM eligible ON CONFLICT DO NOTHING RETURNING digest,uid), "
                  "used AS (UPDATE vip_codes v SET remaining=v.remaining-1 FROM claimed c WHERE v.digest=c.digest RETURNING v.days,c.uid), "
                  "grant_vip AS (INSERT INTO members(id,expiry) SELECT uid,%s+days*86400::bigint FROM used ON CONFLICT(id) DO UPDATE SET expiry=GREATEST(members.expiry,%s)+(EXCLUDED.expiry-%s) RETURNING expiry) SELECT expiry FROM grant_vip",
                  (code_hash(value),now,uid,now,now,now))
    if not rows:
        await m.reply_text(tr(lang,"Code expired, exhausted, invalid, or already redeemed.","कूपन समाप्त, गलत या पहले इस्तेमाल हो चुका है।"));return
    await m.reply_text(tr(lang,"👑 Premium activated!","👑 प्रीमियम सक्रिय हो गया!"),reply_markup=M([[B(tr(lang,"👑 My VIP","👑 मेरा VIP"),callback_data="vf:vip")]]))
    return True


async def gift_recipient(m,db,uid,value,lang,plans):
    if not valid_id(value.strip()) or int(value)==uid:
        await m.reply_text(tr(lang,"Enter another member's numeric Telegram ID. Example: 123456789 (replace with their /myid).","दूसरे सदस्य की Telegram ID भेजें। उदाहरण: 123456789 (उनकी /myid वाली असली ID भेजें)।"));return
    recipient=int(value)
    rows=await db("SELECT id FROM users WHERE id=%s AND NOT EXISTS(SELECT 1 FROM banned_users WHERE uid=%s)",(recipient,recipient))
    if not rows:
        await m.reply_text(tr(lang,"Recipient must start this bot first and be eligible.","सदस्य पहले इस बॉट में /start करे।"));return
    keys=[[B(f"{days} days • ⭐ {price}",callback_data=f"vf:giftplan:{recipient}:{plan}")] for plan,(price,days) in plans.items()]
    keys.append([B("Cancel",callback_data="home")])
    await m.reply_text(tr(lang,f"🎁 Gift VIP to ID {recipient}\nSelect duration; you pay once with Telegram Stars. The other member receives VIP.",f"🎁 ID {recipient} को VIP गिफ्ट\nअवधि चुनें। भुगतान Stars से होगा।"),reply_markup=M(keys))


async def gift_invoice(u,c,db,uid,recipient,plan,plans):
    if recipient==uid or plan not in plans: return
    if not await db("SELECT id FROM users WHERE id=%s AND NOT EXISTS(SELECT 1 FROM banned_users WHERE uid=%s)",(recipient,recipient)):
        await u.effective_message.reply_text("Recipient is no longer eligible.");return
    price,days=plans[plan]
    payload=secrets.token_urlsafe(24)
    await db("INSERT INTO stars_orders(payload,uid,price,days,recipient) VALUES (%s,%s,%s,%s,%s)",(payload,uid,price,days,recipient))
    await c.bot.send_invoice(chat_id=uid,title=f"Gift VIP • {days} days",description=f"One-time gift for Telegram user ID {recipient}. No automatic renewal.",payload=payload,provider_token="",currency="XTR",prices=[LabeledPrice("Gift VIP",amount=price)])


def clean_title(value):
    # Remove common release filename separators and technical suffixes, not title words.
    v=re.sub(r"\.(mkv|mp4|avi|webm|mov)$","",value.strip(),flags=re.I)
    v=re.sub(r"\[[^\]]{1,100}\]"," ",v)
    v=re.sub(r"(?i)@\w+"," ",v)
    v=re.sub(r"[._]+"," ",v)
    year_match=re.search(r"\b(19\d{2}|20\d{2})\b",v)
    year=year_match.group(1) if year_match and year_match.start()>0 else None
    if year: v=v[:year_match.start()]
    v=re.split(r"(?i)\b(?:s\d{1,2}(?:e\d{1,3})?|season\s+\d+|[124][08]80p|720p|1080p|2160p|4k|web[ -]?dl|webrip|bluray|x26[45]|hevc|aac)\b",v,maxsplit=1)[0]
    return re.sub(r"\s+"," ",v).strip(" -()[]")[:100] or value[:100],year


async def metadata(title,year):
    key=os.getenv("OMDB_API_KEY","").strip()
    if not key: return None
    cache_key=(title.casefold(),year)
    saved=META_CACHE.get(cache_key)
    if saved and saved[0]>time.monotonic():return saved[1]
    params={"apikey":key,"t":title,"plot":"short","r":"json"}
    if year: params["y"]=year
    try:
        async with asyncio.timeout(10):
            async with META_LIMIT:
                async with httpx.AsyncClient(timeout=8,follow_redirects=False) as client:
                    response=await client.get("https://www.omdbapi.com/",params=params)
                    response.raise_for_status(); result=response.json()
        if not isinstance(result,dict) or result.get("Response")!="True": return None
        if not re.fullmatch(r"tt\d{5,12}",str(result.get("imdbID",""))):return None
        META_CACHE[cache_key]=(time.monotonic()+3600,result)
        while len(META_CACHE)>128:META_CACHE.popitem(last=False)
        return result
    except Exception:
        return None


async def movie_details(m,title,lang,mid=None):
    title,year=clean_title(title)
    result=await metadata(title,year)
    keyrows=[]
    if mid: keyrows.append([B(tr(lang,"Get file","फ़ाइल लें"),callback_data=f"movie:{mid}")])
    if result:
        fields=[("Year","Year"),("IMDb rating","imdbRating"),("Genre","Genre"),("Runtime","Runtime")]
        text="🎬 "+str(result.get("Title",title))[:140]+"\n"+"\n".join(f"{label}: {str(result.get(field,'N/A'))[:100]}" for label,field in fields)+"\n\n"+str(result.get("Plot",""))[:400]+"\nSource: OMDb • Title match, check before relying on it."
        keyrows.append([B("IMDb • Details / trailers",url="https://www.imdb.com/title/"+result["imdbID"]+"/")])
    else:
        text="🎬 "+title+(f" ({year})" if year else "")+"\n"+tr(lang,"Live movie details unavailable. Search IMDb for confirmed information.","लाइव जानकारी उपलब्ध नहीं है। IMDb पर जाँचें।")
        keyrows.append([B("IMDb search",url="https://www.imdb.com/find/?"+urlencode({"q":title}))])
    keyrows.append([B("🔎 Find official trailer",url="https://www.youtube.com/results?"+urlencode({"search_query":title+" "+(year or "")+" official trailer"}))])
    poster=str(result.get("Poster","")) if result else ""
    if poster.startswith("https://") and urlparse(poster).hostname in ("m.media-amazon.com","ia.media-imdb.com"):
        try:
            await m.reply_photo(poster,caption=text[:1000],reply_markup=M(keyrows));return
        except Exception:pass
    await m.reply_text(text,reply_markup=M(keyrows))


async def admin_dashboard(m,db):
    now=int(time.time())
    rows=await db("SELECT (SELECT count(*) FROM users),(SELECT count(*) FROM members WHERE expiry>%s),(SELECT count(*) FROM catalogue),(SELECT count(*) FROM vip_history WHERE seen_at>%s),(SELECT count(*) FROM vip_watchlist),(SELECT count(*) FROM vip_user_settings WHERE alerts),(SELECT count(*) FROM stars_orders WHERE charge IS NOT NULL),(SELECT count(*) FROM vip_codes WHERE remaining>0 AND expires>%s),(SELECT COALESCE(sum(searches),0) FROM vip_search_counts WHERE day=%s)",(now,now-86400,now,now//86400))
    users,vip,files,deliveries,saves,alerts,orders,codes,searches=rows[0]
    await m.reply_text(f"📊 VIP DASHBOARD\nUsers: {users}\nActive VIP: {vip}\nFiles: {files}\nSearches today (UTC): {searches}\nRecent history entries (24h): {deliveries}\nSaved files: {saves}\nAlert subscribers: {alerts}\nPaid Stars orders: {orders}\nActive codes: {codes}",reply_markup=M([[B("🎟️ Create 7-day code",callback_data="adm:code7"),B("30-day code",callback_data="adm:code30")],[B("🎟️ Discount Coupons",callback_data="adm:couponhelp")],[B("Refresh",callback_data="adm:dashboard"),B("Back",callback_data="adm:refresh")]]))


async def vip_card(m,db,uid,lang,now=None):
    from zoneinfo import ZoneInfo
    now=int(time.time()) if now is None else now
    rows=await db("SELECT expiry FROM members WHERE id=%s",(uid,))
    expiry=rows[0][0] if rows else None
    if expiry and expiry>now:
        days,rest=divmod(expiry-now,86400)
        hours,rest=divmod(rest,3600)
        mins=max(1,rest//60) if not days and not hours else rest//60
        date=datetime.fromtimestamp(expiry,ZoneInfo("Asia/Kolkata")).strftime("%d %b %Y • %I:%M %p IST")
        text=f"👑 VIP MEMBER CARD\n\n💎 Status: ACTIVE\nValid until: {date}\nTime left: {days}d {hours}h {mins}m\n\nVerification-free access • Premium tools"
    else:
        text="🎫 MEMBER CARD\n\nStatus: "+("VIP expired" if expiry else "Free member")+"\nChoose a plan, use a coupon or claim an eligible free trial."
    await m.reply_text(text,reply_markup=M([[B("💎 VIP Plans",callback_data="plans"),B("🎟️ Coupon",callback_data="vf:coupon")],[B("🎁 Gift VIP",callback_data="vf:gift"),B("🔄 Refresh",callback_data="vf:vip")]]))


async def coming_page(m,db,owner=False,now=None):
    from zoneinfo import ZoneInfo
    now=int(time.time()) if now is None else now
    # Keep the whole announced calendar date visible, including release day.
    rows=await db("SELECT id,title,release_at FROM vip_upcoming WHERE release_at+86400>%s ORDER BY release_at,id LIMIT 15",(now,))
    lines=[f"• {title} — {datetime.fromtimestamp(d,ZoneInfo('Asia/Kolkata')):%d %b %Y}"+(f" (#{rid})" if owner else "") for rid,title,d in rows]
    keys=[[B("🔔 New Movie / Series Alerts",callback_data="vf:alerts")]]
    if owner:
        keys.extend([[B(f"Remove #{rid}",callback_data=f"adm:comingdel:{rid}")] for rid,_,_ in rows])
    await m.reply_text("📅 COMING SOON\n\n"+("\n".join(lines) or "No upcoming titles announced yet.")+"\n\nDates are manually announced by the owner, subject to changes; availability is not guaranteed.",reply_markup=M(keys))


async def add_coming(m,db,args,now=None):
    from zoneinfo import ZoneInfo
    now=int(time.time()) if now is None else now
    try:
        date=datetime.strptime(args[0],"%Y-%m-%d").replace(tzinfo=ZoneInfo("Asia/Kolkata"))
        due=int(date.timestamp())
        title=" ".join(args[1:]).strip()
        if not now-86400<due<=now+365*86400 or not 1<=len(title)<=120 or any(ord(x)<32 for x in title):
            raise ValueError()
    except (ValueError,IndexError,OverflowError):
        await m.reply_text(usage_examples.usage("comingadd"))
        return
    rows=await db("INSERT INTO vip_upcoming(title,release_at,created) VALUES (%s,%s,%s) ON CONFLICT(title,release_at) DO NOTHING RETURNING id",(title,due,now))
    await m.reply_text("✅ Coming Soon entry added." if rows else "That title and date are already listed.")


async def remove_coming(m,db,rid):
    rows=await db("DELETE FROM vip_upcoming WHERE id=%s RETURNING id",(rid,))
    await m.reply_text("Upcoming announcement removed." if rows else "Announcement not found.")


async def surprise(m,db,uid,owner=False):
    if not owner and not (await db("SELECT private_enabled FROM search_preferences WHERE id=1"))[0][0]:
        await m.reply_text("Private searching is disabled.")
        return
    # Bounded selection by primary-key pivot avoids scanning/sorting all catalogue rows randomly.
    rows=await db("WITH bounds AS (SELECT min(id) AS low,max(id) AS high FROM catalogue), "
                  "pivot AS (SELECT low+floor(random()*(high-low+1))::bigint AS id FROM bounds), "
                  "choices AS ((SELECT c.id,c.name,0 AS priority FROM catalogue c,pivot p WHERE c.id>=p.id AND c.kind IN ('video','document') AND c.file_id<>'' ORDER BY c.id LIMIT 1) UNION ALL "
                  "(SELECT c.id,c.name,1 AS priority FROM catalogue c WHERE c.kind IN ('video','document') AND c.file_id<>'' ORDER BY c.id LIMIT 1)) "
                  "SELECT id,name FROM choices ORDER BY priority LIMIT 1")
    if not rows:
        await m.reply_text("🎲 No catalogue titles available yet.");return
    mid,name=rows[0]
    await m.reply_text("🎲 SURPRISE PICK\n\n"+(name or "Untitled")[:250]+"\n\nNormal access rules still apply.",reply_markup=M([[B("🎬 View details",callback_data=f"vf:detail:{mid}"),B("Open file",callback_data=f"movie:{mid}")],[B("🎲 Try another",callback_data="vf:surprise")]]))


async def make_coupon(m,db,args,plans,now=None):
    now=int(time.time()) if now is None else now
    try:
        plan,pct,uses,hours=args
        plan=price_settings.normalize(plan)
        if plan not in plans or not all(x.isascii() and x.isdecimal() and len(x)<=4 for x in (pct,uses,hours)):
            raise ValueError()
        pct,uses,hours=map(int,(pct,uses,hours))
        price,days=plans[plan]
        discounted=max(1,(price*(100-pct)+99)//100)
        if not (5<=pct<=90 and 1<=uses<=100 and 1<=hours<=720 and discounted<price):
            raise ValueError()
    except (ValueError,TypeError):
        await m.reply_text(usage_examples.usage("makecoupon")+"\nLimits: 5–90%, 1–100 uses, 1–720 hours; discount must reduce Stars price.")
        return
    code="VC-"+secrets.token_hex(8).upper()
    await db("INSERT INTO vip_discount_codes(digest,price,original_price,days,remaining,expires) VALUES (%s,%s,%s,%s,%s,%s)",(code_hash(code),discounted,price,days,uses,now+hours*3600))
    await m.reply_text(f"🎟️ DISCOUNT COUPON\n\n{code}\n{days} days VIP • ⭐ {discounted} instead of {price}\n{uses} invoice reservations • expires in {hours}h.\nShare privately. One reservation per user; payment required.")


async def apply_coupon(u,c,db,value,now=None):
    import vip_reactions
    now=int(time.time()) if now is None else now
    m=u.effective_message
    uid=u.effective_user.id
    if not re.fullmatch(r"VC-[A-Fa-f0-9]{16}",value.strip(),re.IGNORECASE):
        await m.reply_text("Invalid discount coupon. Example format: VC-0123456789ABCDEF (sample only). Use /redeem for free VIP codes beginning VJ-.");vip_reactions.for_update(u,c,"invalid",db);return
    digest=code_hash(value);payload=secrets.token_urlsafe(24)
    # Claim and decrement atomically; the existing Stars checkout checks exact payer and price.
    rows=await db("WITH eligible AS (SELECT digest,price,days FROM vip_discount_codes WHERE digest=%s AND remaining>0 AND expires>%s "
                  "AND EXISTS(SELECT 1 FROM users WHERE id=%s) AND NOT EXISTS(SELECT 1 FROM banned_users WHERE uid=%s) FOR UPDATE), "
                  "claimed AS (INSERT INTO vip_discount_claims(digest,uid,payload) SELECT digest,%s,%s FROM eligible ON CONFLICT DO NOTHING RETURNING digest,uid,payload), "
                  "used AS (UPDATE vip_discount_codes v SET remaining=v.remaining-1 FROM claimed c WHERE v.digest=c.digest RETURNING v.price,v.days,c.uid,c.payload), "
                  "ordered AS (INSERT INTO stars_orders(payload,uid,price,days) SELECT payload,uid,price,days FROM used RETURNING payload,price,days) SELECT payload,price,days FROM ordered",
                  (digest,now,uid,uid,uid,payload))
    if not rows:
        await m.reply_text("Coupon is invalid, expired, exhausted or already reserved. If you already created an invoice, use that invoice or contact Support.");vip_reactions.for_update(u,c,"invalid",db);return
    payload,price,days=rows[0]
    try:
        await c.bot.send_invoice(chat_id=uid,title=f"Discount VIP • {days} days",description=f"One-time coupon purchase: {days} days VIP for {price} Stars. No automatic renewal.",payload=payload,provider_token="",currency="XTR",prices=[LabeledPrice("Discount VIP",amount=price)])
        vip_reactions.for_update(u,c,"coupon",db)
    except Exception:
        await m.reply_text("Invoice could not be displayed. Your reservation was recorded; contact Support before trying to pay again.")


async def input_text(u,c,db,value,plans):
    state=getattr(c,"user_data",{}).get("vip_input")
    if not state: return False
    clear_state(c)
    if state.get("until",0)<time.time() or not private(u): return False
    uid=u.effective_user.id;m=u.effective_message;lang=await lang_for(db,uid)
    if state["kind"]=="redeem":
        import vip_reactions
        success=await redeem(m,db,uid,value,lang)
        vip_reactions.for_update(u,c,"premium" if success else "invalid",db,True if success else None)
    elif state["kind"]=="coupon":await apply_coupon(u,c,db,value)
    elif state["kind"]=="gift":await gift_recipient(m,db,uid,value,lang,plans)
    elif state["kind"]=="details":await movie_details(m,value[:150],lang)
    else:return False
    return True


async def route(u,c,db,data,plans,owner=False):
    if not private(u):return
    uid=u.effective_user.id;m=u.effective_message;parts=data.split(":");action=parts[1];lang=await lang_for(db,uid)
    if action=="vip":await vip_card(m,db,uid,lang)
    elif action=="coming":await coming_page(m,db,owner)
    elif action=="surprise":await surprise(m,db,uid,owner)
    elif action in ("watchlist","history"):await show_list(m,db,uid,action,lang)
    elif action in ("redeem","gift","details","coupon"):
        set_state(c,action)
        prompts={"coupon":("🎟️ Send a discount coupon (VC-…). Example: VC-0123456789ABCDEF (sample only). One use is reserved when an invoice is created; pay with Stars only if you want VIP.","🎟️ डिस्काउंट कूपन भेजें (VC-…). उदाहरण: VC-0123456789ABCDEF (सिर्फ उदाहरण)। भुगतान Stars से होगा।"),"redeem":("🎟️ Send your redeem code here or directly in the private bot chat. Example: VJ-0123456789ABCDEF (sample only). Send your actual issued code; no command needed.","🎟️ अपना रिडीम कोड सीधे निजी चैट में भेजें। उदाहरण: VJ-0123456789ABCDEF (सिर्फ उदाहरण)। कोई कमांड ज़रूरी नहीं है।"),"gift":("🎁 Send the recipient's Telegram numeric ID (they must have started the bot). Example: 123456789 (replace with their /myid).","🎁 दूसरे सदस्य की Telegram ID भेजें। उदाहरण: 123456789 (उनकी /myid वाली असली ID भेजें)।"),"details":("🎬 Send a movie or series title (optionally include year). Example: Example Film 2026.","🎬 फ़िल्म या सीरीज़ का नाम भेजें। उदाहरण: Example Film 2026.")}
        await m.reply_text(tr(lang,*prompts[action]),reply_markup=M([[B("Cancel",callback_data="vf:cancel")]]))
    elif action=="cancel":clear_state(c);await m.reply_text(tr(lang,"Cancelled.","रद्द किया गया।"))
    elif action=="search":clear_state(c);await m.reply_text(tr(lang,"🔎 Send a title, e.g. Example Film 2026. Smart Search automatically corrects likely spelling errors and suggests close matches.","🔎 नाम भेजें, उदाहरण: Example Film 2026। स्मार्ट सर्च वर्तनी सुधार और सुझाव देता है।"))
    elif action=="language":await m.reply_text("🌐 Choose welcome/menu language",reply_markup=M([[B("English",callback_data="vf:lang:en"),B("हिन्दी",callback_data="vf:lang:hi")],[B("தமிழ்",callback_data="vf:lang:ta"),B("తెలుగు",callback_data="vf:lang:te")]]))
    elif action=="lang" and len(parts)==3 and parts[2] in locale_ui.LANGUAGES:
        await db("INSERT INTO vip_user_settings(uid,lang) VALUES (%s,%s) ON CONFLICT(uid) DO UPDATE SET lang=EXCLUDED.lang",(uid,parts[2]));await m.reply_text({"en":"English selected.","hi":"हिन्दी चुनी गई।","ta":"தமிழ் தேர்ந்தெடுக்கப்பட்டது.","te":"తెలుగు ఎంచుకోబడింది."}[parts[2]],reply_markup=M([[B("Main menu / मेनू",callback_data="home")]]))
    elif action=="alerts":await alerts_page(m,db,uid,lang)
    elif action=="alerttoggle":
        now=int(time.time());await db("INSERT INTO vip_user_settings(uid,alerts,alert_cursor,alert_next) VALUES (%s,TRUE,COALESCE((SELECT MAX(id) FROM vip_release_events),0),%s) ON CONFLICT(uid) DO UPDATE SET alerts=NOT vip_user_settings.alerts,alert_cursor=EXCLUDED.alert_cursor,alert_next=EXCLUDED.alert_next",(uid,now));await alerts_page(m,db,uid,lang)
    elif action=="historyclear":await db("DELETE FROM vip_history WHERE uid=%s",(uid,));await show_list(m,db,uid,"history",lang)
    elif action=="historytoggle":
        await db("INSERT INTO vip_user_settings(uid,history) VALUES (%s,FALSE) ON CONFLICT(uid) DO UPDATE SET history=NOT vip_user_settings.history",(uid,));await show_list(m,db,uid,"history",lang)
    elif action in ("save","remove","detail") and len(parts)==3 and valid_id(parts[2]):
        mid=int(parts[2]);rows=await db("SELECT name FROM catalogue WHERE id=%s",(mid,))
        if not rows:await m.reply_text("File no longer available.");return
        if action=="save":
            await db("INSERT INTO vip_watchlist(uid,movie_id,saved_at) SELECT %s,%s,%s WHERE (SELECT count(*) FROM vip_watchlist WHERE uid=%s)<100 ON CONFLICT DO NOTHING",(uid,mid,int(time.time()),uid));await m.reply_text(tr(lang,"Watchlist updated (maximum 100 items).","पसंदीदा सूची अपडेट हुई।"),reply_markup=M([[B("❤️ Watchlist",callback_data="vf:watchlist")]]))
        elif action=="remove":await db("DELETE FROM vip_watchlist WHERE uid=%s AND movie_id=%s",(uid,mid));await show_list(m,db,uid,"watchlist",lang)
        else:await movie_details(m,rows[0][0] or "Video",lang,mid)
    elif action=="giftplan" and len(parts)==4 and valid_id(parts[2]):await gift_invoice(u,c,db,uid,int(parts[2]),parts[3],plans)
