"""Standalone JK Cinema website: password sessions, browser downloads and VIP linking."""
import asyncio
import hashlib
import html
import hmac
import json
import logging
import os
import re
import secrets
import time
from collections import OrderedDict,deque
from pathlib import Path
from functools import lru_cache
from urllib.parse import urlparse
import httpx
from aiohttp import web
import daily_quota
import price_settings
import web_push
import verification_log

@lru_cache(maxsize=8)
def website_qr_png(url):
    """Generate a standard, locally-rendered QR for the configured public URL."""
    from io import BytesIO
    from PIL import Image,ImageDraw
    from reportlab.graphics.barcode.qrencoder import QRCode,QRErrorCorrectLevel
    code=QRCode(None,QRErrorCorrectLevel.M)
    code.addData(url);code.make()
    border=4;scale=10;side=(code.moduleCount+2*border)*scale
    image=Image.new("1",(side,side),1)
    draw=ImageDraw.Draw(image)
    for y,row in enumerate(code.modules):
        for x,filled in enumerate(row):
            if filled:
                left=(x+border)*scale;top=(y+border)*scale
                draw.rectangle((left,top,left+scale-1,top+scale-1),fill=0)
    out=BytesIO();image.save(out,format="PNG")
    return out.getvalue()

ROOT=Path(__file__).resolve().parent
HEADERS={"Cache-Control":"private, no-store","Referrer-Policy":"no-referrer","X-Content-Type-Options":"nosniff","X-Robots-Tag":"noindex, nofollow"}
COOKIE="jk_cinema_session"
TOKEN=re.compile(r"[A-Za-z0-9_-]{43}")
USERNAME=re.compile(r"[a-z0-9_]{3,32}")
SESSION_TTL=14*86400
GRANT_TTL=6*3600
OWNER_CODE_MIN=8
OWNER_CODE_MAX=128

# Both Python and PostgreSQL use the same ASCII season/episode tag rules.
SERIES_SEASON=r"(?i)(?:^|[^a-z0-9])(?:season[ ._-]*|s)0*([0-9]{1,3})(?=e[0-9]|[^a-z0-9]|$)"
SERIES_EPISODE=r"(?i)(?:^|[^a-z0-9]|s[0-9]{1,3})(?:episode[ ._-]*|ep[ ._-]*|e)0*([0-9]{1,4})(?=[^a-z0-9]|$)"
SERIES_RANGE=r"(?i)(?:e|ep|episode)[ ._-]*[0-9]+(?:[ ._-]*(?:to|[-+&])[ ._-]*(?:e|ep|episode)?[ ._-]*[0-9]+|e[0-9]+)"

def series_tags(name):
    name=str(name or "")
    sm=re.search(SERIES_SEASON,name);em=re.search(SERIES_EPISODE,name)
    season=int(sm.group(1)) if sm else (0 if em else None)
    episode=int(em.group(1)) if em and not re.search(SERIES_RANGE,name) else None
    return season,episode

def series_identity(name):
    """Only choose a next file with the same normalized title prefix."""
    name=re.sub(r"^\s*(?:\[[^]]{1,120}\]\s*)+","",str(name or ""))
    sm=re.search(SERIES_SEASON,name);em=re.search(SERIES_EPISODE,name)
    starts=[m.start() for m in (sm,em) if m]
    if not starts:return ()
    return tuple(re.findall(r"[^\W_]+",name[:min(starts)].casefold()))

def series_sql_columns():
    # Static regexes only; never interpolate search values into SQL.
    season="substring(c.name from '"+SERIES_SEASON+"')::int"
    episode="substring(c.name from '"+SERIES_EPISODE+"')::int"
    return ("COALESCE("+season+",CASE WHEN "+episode+" IS NOT NULL THEN 0 END)",
            "CASE WHEN c.name ~ '"+SERIES_RANGE+"' THEN NULL ELSE "+episode+" END")

QUALITY_TAG=re.compile(r"(?i)(?<![a-z0-9])(2160p|4k|1080p|720p|540p|480p|360p|240p)(?![a-z0-9])")
LANGUAGE_TAGS={
    "Hindi":r"hindi|hin","English":r"english|eng","Bhojpuri":r"bhojpuri",
    "Tamil":r"tamil","Telugu":r"telugu","Malayalam":r"malayalam",
    "Kannada":r"kannada","Marathi":r"marathi","Bengali":r"bengali|bangla",
    "Punjabi":r"punjabi","Gujarati":r"gujarati","Korean":r"korean",
    "Japanese":r"japanese","Dual audio":r"dual(?:[ ._-]*audio)?",
    "Multi audio":r"multi(?:[ ._-]*audio)?"
}
MEDIA_SUFFIX=re.compile(r"(?i)(?:[ ._\-\[\]()]+)(?:hindi|hin|english|eng|bhojpuri|tamil|telugu|malayalam|kannada|marathi|bengali|bangla|punjabi|gujarati|korean|japanese|dual(?:[ ._-]*audio)?|multi(?:[ ._-]*audio)?|org|hq|hd|sd|fhd|uhd|10[ ._-]*bit|8[ ._-]*bit|web[ ._-]*dl|web[ ._-]*rip|bluray|hdtc|hdrip|webrip|nf|amzn|aac|x264|x265|h[ ._-]*264|h[ ._-]*265|hevc|hdr|esub|sub)(?=[ ._\-\[\]()]+|$)")

def media_labels(name):
    name=str(name or "")
    m=QUALITY_TAG.search(name)
    quality=("2160p" if m.group(1).lower()=="4k" else m.group(1).lower()) if m else None
    cleaned=re.sub(r"^\s*(?:\[[^]]{1,120}\]\s*)+","",name)
    identity=series_identity(cleaned) if series_tags(cleaned)[0] is not None else movie_identity(cleaned)
    tokens=list(re.finditer(r"[^\W_]+",cleaned))
    suffix=cleaned[tokens[len(identity)-1].end():] if identity and len(tokens)>=len(identity) else cleaned
    languages=[label for label,pattern in LANGUAGE_TAGS.items() if re.search(r"(?i)(?<![a-z0-9])(?:"+pattern+r")(?![a-z0-9])",suffix)]
    return quality,languages

def movie_identity(name):
    """Conservative title/version key: keep release year and don't merge ambiguous titles."""
    name=re.sub(r"^\s*(?:\[[^]]{1,120}\]\s*)+","",str(name or ""))
    name=re.sub(r"(?i)\.(mkv|mp4|avi|mov|webm|m4v|ts)$","",name)
    m=QUALITY_TAG.search(name)
    if m:
        prefix=name[:m.start()].rstrip(" ._-[]()")
        # Remove only recognized trailing tags; never remove words in the middle of a title.
        while True:
            matches=[x for x in MEDIA_SUFFIX.finditer(prefix) if x.end()==len(prefix)]
            if not matches:break
            prefix=prefix[:matches[-1].start()].rstrip(" ._-[]()")
        name=prefix
    return tuple(re.findall(r"[^\W_]+",name.casefold()))

def media_variant_key(name):
    season,episode=series_tags(name)
    if season is not None:
        return ("episode",series_identity(name),season,episode) if episode is not None else None
    identity=movie_identity(name)
    return ("movie",identity) if identity else None

def catalogue_item(row):
    mid,name,kind,size,pos,duration,last,has_thumb=row[:8]
    season,episode=series_tags(name)
    quality,languages=media_labels(name)
    return {"id":str(mid),"name":str(name or "Untitled")[:220],"size":size,"position":pos,"duration":duration,
            "last_download":last,"thumbnail":f"/cinema/thumbnail/{mid}" if has_thumb else None,"season":season,"episode":episode,"quality":quality,"languages":languages}


def smart_search_patterns(terms):
    """Bounded, index-friendly candidate anchors including adjacent transpositions."""
    anchors=[]
    for word in sorted((w for w in terms if len(w)>=3 and w.isalpha()),key=len,reverse=True)[:3]:
        if len(word)>=4:
            anchors.extend((word[:3],word[-3:]))
        else:
            anchors.append(word)
        if 4<=len(word)<=10:
            anchors.extend(word[:i]+word[i+1]+word[i]+word[i+2:] for i in range(len(word)-1))
            anchors.extend(word[:i]+word[i+1:] for i in range(len(word)))
        elif len(word)>10:
            anchors.extend((word[len(word)//2-1:len(word)//2+2],))
    return ["%"+x+"%" for x in dict.fromkeys(anchors) if len(x)>=3][:24]


def smart_search_phrases(terms,names):
    """Rank real filename phrases; never change a requested year/episode/quality number."""
    from difflib import SequenceMatcher
    query=" ".join(terms)
    compact=query.replace(" ","")
    numbers=re.findall(r"\d+",query)
    scores={}
    seen=set()
    metadata={"hindi","english","tamil","telugu","dual","audio","mkv","mp4","web","dl","rip","bluray","hdrip","x264","x265","hevc"}
    for name in names:
        words=re.findall(r"[^\W_]+",str(name or "")[:350].casefold())[:24]
        for start in range(min(12,len(words))):
            for length in range(max(1,len(terms)-1),len(terms)+2):
                seq=words[start:start+length]
                if len(seq)!=length or all(w in metadata for w in seq):continue
                phrase=" ".join(seq)
                if not phrase or phrase in seen:continue
                seen.add(phrase)
                if numbers!=re.findall(r"\d+",phrase):continue
                if abs(len(compact)-len(phrase.replace(" ","")))>max(2,len(compact)//3):continue
                matcher=SequenceMatcher(None,compact,phrase.replace(" ",""),autojunk=False)
                if matcher.quick_ratio()<0.72:continue
                score=matcher.ratio()
                if score>=0.72:scores[phrase]=score
    ranked=sorted(scores,key=lambda phrase:(-scores[phrase],abs(len(phrase)-len(query)),phrase))
    # Near-identical alternate tokenization should not hide a clear correction.
    unique=[];compact_seen=set()
    for phrase in ranked:
        if phrase.replace(" ","") not in compact_seen:
            compact_seen.add(phrase.replace(" ",""));unique.append(phrase)
    best=unique[0] if unique else None
    minimum=0.86 if len(compact)<=3 else 0.75 if len(compact)<=5 else 0.80
    corrected=best if best and scores[best]>=minimum and (len(unique)==1 or scores[best]-scores[unique[1]]>=0.06) else None
    return corrected,unique[:3]


MUSIC_TYPES={".mp3":"audio/mpeg",".m4a":"audio/mp4",".ogg":"audio/ogg",".opus":"audio/ogg",".wav":"audio/wav",".flac":"audio/flac"}

def music_tracks():
    """Only locally supplied files explicitly listed by the authorized catalogue."""
    root=(ROOT/"music_library").resolve()
    try:
        manifest=json.loads((root/"manifest.json").read_text(encoding="utf-8"))
    except (OSError,ValueError):
        return []
    if not isinstance(manifest,list):return []
    results=[];seen=set()
    for item in manifest:
        if not isinstance(item,dict):continue
        key=item.get("id");file=item.get("file")
        if not isinstance(key,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}",key) or key in seen or not isinstance(file,str):continue
        if not re.fullmatch(r"[a-zA-Z0-9_. -]{1,180}",file) or not item.get("authorized") is True:continue
        path=(root/file).resolve()
        if path.parent!=root or path.suffix.lower() not in MUSIC_TYPES or not path.is_file():continue
        fields={name:item.get(name,"") for name in ("title","artist","album","language")}
        if not all(isinstance(v,str) and len(v)<=200 for v in fields.values()) or not fields["title"]:continue
        seen.add(key)
        results.append(dict(fields,id=key,download=item.get("download") is True,path=path))
    return results

def enabled(base):
    return bool(base and os.getenv("WEBHOOK_SECRET","").strip() and os.getenv("WEB_PORTAL_ENABLED","1").lower() not in ("0","off","false","no"))

def url(base):
    return base+"/cinema" if enabled(base) else None

def setup(sql):
    sql("CREATE TABLE IF NOT EXISTS web_accounts (id BIGSERIAL PRIMARY KEY, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, telegram_uid BIGINT UNIQUE, vip_expiry BIGINT NOT NULL DEFAULT 0, verified_until BIGINT NOT NULL DEFAULT 0, created BIGINT NOT NULL, disabled BOOLEAN NOT NULL DEFAULT FALSE)")
    sql("ALTER TABLE web_accounts ADD COLUMN IF NOT EXISTS vip_reset_expiry BIGINT NOT NULL DEFAULT 0")
    sql("CREATE TABLE IF NOT EXISTS web_sessions (digest TEXT PRIMARY KEY, account_id BIGINT NOT NULL REFERENCES web_accounts(id) ON DELETE CASCADE, expires BIGINT NOT NULL)")
    sql("CREATE INDEX IF NOT EXISTS web_sessions_expiry ON web_sessions(expires)")
    sql("ALTER TABLE web_sessions ADD COLUMN IF NOT EXISTS last_seen BIGINT NOT NULL DEFAULT 0")
    sql("ALTER TABLE web_sessions ADD COLUMN IF NOT EXISTS owner_passcode_hash TEXT")
    sql("CREATE INDEX IF NOT EXISTS web_sessions_seen ON web_sessions(last_seen)")
    sql("CREATE TABLE IF NOT EXISTS web_owner_passcodes (owner_uid BIGINT PRIMARY KEY, password_hash TEXT NOT NULL)")
    sql("CREATE TABLE IF NOT EXISTS web_link_tokens (digest TEXT PRIMARY KEY, account_id BIGINT NOT NULL REFERENCES web_accounts(id) ON DELETE CASCADE, expires BIGINT NOT NULL)")
    sql("CREATE TABLE IF NOT EXISTS web_verify_tokens (digest TEXT PRIMARY KEY, account_id BIGINT NOT NULL REFERENCES web_accounts(id) ON DELETE CASCADE, expires BIGINT NOT NULL)")
    sql("CREATE TABLE IF NOT EXISTS web_download_grants (digest TEXT PRIMARY KEY, account_id BIGINT NOT NULL REFERENCES web_accounts(id) ON DELETE CASCADE, movie_id BIGINT NOT NULL REFERENCES catalogue(id) ON DELETE CASCADE, file_digest TEXT NOT NULL, expires BIGINT NOT NULL)")
    sql("CREATE INDEX IF NOT EXISTS web_download_grants_expiry ON web_download_grants(expires)")
    sql("ALTER TABLE web_download_grants ADD COLUMN IF NOT EXISTS download_logged BOOLEAN NOT NULL DEFAULT FALSE")
    sql("CREATE TABLE IF NOT EXISTS web_external_grants (digest TEXT PRIMARY KEY, parent_digest TEXT NOT NULL REFERENCES web_download_grants(digest) ON DELETE CASCADE, session_digest TEXT NOT NULL REFERENCES web_sessions(digest) ON DELETE CASCADE, expires BIGINT NOT NULL, UNIQUE(parent_digest,session_digest))")
    sql("CREATE TABLE IF NOT EXISTS web_watch_progress (account_id BIGINT NOT NULL REFERENCES web_accounts(id) ON DELETE CASCADE, movie_id BIGINT NOT NULL REFERENCES catalogue(id) ON DELETE CASCADE, source_file_id TEXT NOT NULL, position_seconds INT NOT NULL, duration_seconds INT NOT NULL, updated BIGINT NOT NULL, PRIMARY KEY(account_id,movie_id))")
    sql("CREATE INDEX IF NOT EXISTS web_watch_recent ON web_watch_progress(account_id,updated DESC)")
    # Partial indexes use the exact browser catalogue eligibility predicate.
    # Optional index privileges must never prevent the service from starting.
    eligible="file_id IS NOT NULL AND file_id<>'' AND kind IN ('video','document') AND file_size>0"
    try:
        sql("CREATE INDEX IF NOT EXISTS web_catalogue_eligible_latest ON catalogue(id DESC) WHERE "+eligible)
        sql("CREATE INDEX IF NOT EXISTS web_movie_popularity_recent ON movie_popularity(day,movie_id)")
    except Exception:
        logging.warning("Optional website catalogue indexes unavailable")
    try:
        sql("CREATE EXTENSION IF NOT EXISTS pg_trgm")
        sql("CREATE INDEX IF NOT EXISTS web_catalogue_name_search ON catalogue USING GIN (name gin_trgm_ops) WHERE "+eligible)
    except Exception:
        logging.warning("Optional website text search index unavailable; standard search remains active")
    sql("CREATE TABLE IF NOT EXISTS web_download_history (account_id BIGINT NOT NULL REFERENCES web_accounts(id) ON DELETE CASCADE, movie_id BIGINT NOT NULL REFERENCES catalogue(id) ON DELETE CASCADE, last_requested BIGINT NOT NULL, requests BIGINT NOT NULL DEFAULT 1, PRIMARY KEY(account_id,movie_id))")
    sql("CREATE INDEX IF NOT EXISTS web_download_history_recent ON web_download_history(account_id,last_requested DESC)")
    sql("CREATE TABLE IF NOT EXISTS web_support_messages (id BIGSERIAL PRIMARY KEY, account_id BIGINT NOT NULL REFERENCES web_accounts(id) ON DELETE CASCADE, from_owner BOOLEAN NOT NULL DEFAULT FALSE, message TEXT NOT NULL, created BIGINT NOT NULL)")
    sql("CREATE INDEX IF NOT EXISTS web_support_thread ON web_support_messages(account_id,id DESC)")
    # Existing conversation history is retained; new messages start unread.
    sql("ALTER TABLE web_support_messages ADD COLUMN IF NOT EXISTS is_read BOOLEAN NOT NULL DEFAULT TRUE")
    sql("CREATE INDEX IF NOT EXISTS web_support_unread ON web_support_messages(from_owner,account_id) WHERE NOT is_read")
    sql("CREATE TABLE IF NOT EXISTS web_manual_vip_grants (request_id TEXT PRIMARY KEY, account_id BIGINT NOT NULL REFERENCES web_accounts(id) ON DELETE CASCADE, owner_uid BIGINT NOT NULL, days INT NOT NULL CHECK(days BETWEEN 1 AND 3650), created BIGINT NOT NULL)")
    sql("CREATE INDEX IF NOT EXISTS web_manual_vip_account ON web_manual_vip_grants(account_id,created DESC)")
    sql("CREATE TABLE IF NOT EXISTS web_notices (account_id BIGINT NOT NULL REFERENCES web_accounts(id) ON DELETE CASCADE, kind TEXT NOT NULL, duration INT NOT NULL, created BIGINT NOT NULL, PRIMARY KEY(account_id,kind))")
    sql("CREATE TABLE IF NOT EXISTS web_quotes (account_id BIGINT PRIMARY KEY REFERENCES web_accounts(id) ON DELETE CASCADE, plan TEXT NOT NULL, price INT NOT NULL, days INT NOT NULL, expires BIGINT NOT NULL)")
    sql("ALTER TABLE payment_requests ADD COLUMN IF NOT EXISTS web_account_id BIGINT REFERENCES web_accounts(id)")
    sql("CREATE INDEX IF NOT EXISTS web_payment_account ON payment_requests(web_account_id,id DESC)")
    sql("CREATE TABLE IF NOT EXISTS web_access_settings (id INT PRIMARY KEY, free_mode BOOLEAN NOT NULL DEFAULT FALSE)")
    sql("INSERT INTO web_access_settings(id) VALUES (1) ON CONFLICT DO NOTHING")
    sql("CREATE TABLE IF NOT EXISTS web_plan_prices (name TEXT PRIMARY KEY, price INT NOT NULL CHECK(price>=0), days INT NOT NULL CHECK(days>0))")
    sql("INSERT INTO web_plan_prices(name,price,days) SELECT name,price,days FROM plans WHERE price>=0 AND days>0 ON CONFLICT DO NOTHING")
    web_push.setup(sql)
    verification_log.setup(sql)

def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()

def password_hash(password,salt=None):
    salt=salt or secrets.token_bytes(16)
    key=hashlib.scrypt(password.encode(),salt=salt,n=32768,r=8,p=3,dklen=32,maxmem=64*1024*1024)
    return salt.hex()+":"+key.hex()

def check_password(password,encoded):
    try:
        salt,expected=encoded.split(":")
        return hmac.compare_digest(password_hash(password,bytes.fromhex(salt)).split(":")[1],expected)
    except (ValueError,TypeError,AttributeError):
        return False

def json_response(payload,status=200):
    return web.json_response(payload,status=status,headers=HEADERS)

def qr_enabled():
    return bool(os.getenv("BHARATPE_CHECKOUT","off").strip().lower()=="on"
        and re.fullmatch(r"[A-Za-z0-9_-]{1,1024}",os.getenv("BHARATPE_QR_FILE_ID","").strip())
        and re.fullmatch(r"-100[0-9]+",os.getenv("LOG_CHANNEL_ID","").strip()))

def account_state(row):
    # id, username, linked Telegram UID, local expiry, verified, disabled, linked expiry, banned
    aid,username,uid,local_expiry,verified,disabled,linked_expiry,banned=row
    return {"id":aid,"username":username,"uid":uid,"quota_uid":uid or -aid,
            "expiry":(linked_expiry or 0) if uid else local_expiry,"verified":verified,
            "blocked":bool(disabled or banned)}

class Portal:
    def __init__(self,bot,db,base,stream):
        self.bot,self.db,self.base,self.stream=bot,db,base,stream
        try:
            self.owner_id=int(os.getenv("ADMIN_ID","0"))
        except ValueError:
            self.owner_id=0
        self.auth_slots=asyncio.Semaphore(2)
        self.limits=OrderedDict()
        self.qr_cache=None
        self.thumbnail_cache=OrderedDict()
        self.thumbnail_slots=asyncio.Semaphore(4)
        self.smart_search_slots=asyncio.Semaphore(2)
        self.smart_trgm_retry_at=0.0
        self.library_count_cache=None
        self.library_count_lock=asyncio.Lock()
        self.youtube_cache=OrderedDict()
        self.youtube_search_times=deque()
        self.youtube_lock=asyncio.Lock()
        self.youtube_inflight={}
        self.youtube_slots=asyncio.Semaphore(4)
        self.push=web_push.PushService(db,base)

    def rate(self,key,limit=12):
        now=time.monotonic()
        q=self.limits.setdefault(key,deque());self.limits.move_to_end(key)
        while q and q[0]<now-60:q.popleft()
        while len(self.limits)>5000:self.limits.popitem(last=False)
        if len(q)>=limit:return False
        q.append(now);return True

    async def account(self,request):
        raw=request.cookies.get(COOKIE,"")
        if not TOKEN.fullmatch(raw):return None
        rows=await self.db("SELECT a.id,a.username,a.telegram_uid,a.vip_expiry,a.verified_until,a.disabled,CASE WHEN m.expiry=a.vip_reset_expiry THEN 0 ELSE m.expiry END,"
            "EXISTS(SELECT 1 FROM banned_users b WHERE b.uid=a.telegram_uid) FROM web_sessions s JOIN web_accounts a ON a.id=s.account_id "
            "LEFT JOIN members m ON m.id=a.telegram_uid WHERE s.digest=%s AND s.expires>%s AND (s.owner_passcode_hash IS NULL OR EXISTS(SELECT 1 FROM web_owner_passcodes p WHERE p.owner_uid=a.telegram_uid AND p.password_hash=s.owner_passcode_hash))",(digest(raw),int(time.time())))
        return account_state(rows[0]) if rows else None

    async def body(self,request):
        # Same-origin JSON only. Cookies are Secure, HttpOnly and SameSite=Lax.
        if request.headers.get("Origin")!=self.base or request.content_type!="application/json":
            raise web.HTTPForbidden(text="Open the website and try again.")
        if request.content_length is not None and request.content_length>12000:
            raise web.HTTPRequestEntityTooLarge(max_size=12000,actual_size=request.content_length)
        try:
            data=await request.json()
            if not isinstance(data,dict):raise ValueError()
            return data
        except Exception:
            raise web.HTTPBadRequest(text="Invalid request.") from None

    async def auth(self,request):
        data=await self.body(request)
        action=data.get("action")
        if action=="owner_reauth":
            old=request.cookies.get(COOKIE,"")
            if TOKEN.fullmatch(old):
                await self.db("DELETE FROM web_sessions WHERE digest=%s",(digest(old),))
            response=json_response({"ok":True})
            response.del_cookie(COOKIE,path="/")
            return response
        if action=="owner":return await self.owner_auth(request,data)
        username=data.get("username");password=data.get("password")
        if not isinstance(username,str) or not isinstance(password,str):
            return json_response({"error":"Enter username and password."},400)
        username=username.strip().lower()
        if not USERNAME.fullmatch(username) or not 10<=len(password)<=128:
            return json_response({"error":"Username: 3–32 letters, numbers or underscore. Password: 10–128 characters."},400)
        if action not in ("register","login"):
            return json_response({"error":"Invalid action."},400)
        if not self.rate(("auth-ip",request.remote),12) or not self.rate(("auth-user",username),6) or self.auth_slots.locked():
            return json_response({"error":"Too many attempts. Wait one minute."},429)
        async with self.auth_slots:
            if action=="register":
                encoded=await asyncio.to_thread(password_hash,password)
                rows=await self.db("INSERT INTO web_accounts(username,password_hash,created) VALUES (%s,%s,%s) ON CONFLICT(username) DO NOTHING RETURNING id",(username,encoded,int(time.time())))
                if not rows:return json_response({"error":"Username unavailable. Choose another."},409)
                aid=rows[0][0]
            else:
                rows=await self.db("SELECT id,password_hash,disabled FROM web_accounts WHERE username=%s",(username,))
                # Use equivalent scrypt work for unknown usernames.
                encoded=rows[0][1] if rows else "00"*16+":"+"00"*32
                valid=await asyncio.to_thread(check_password,password,encoded)
                if not rows or not valid or rows[0][2]:return json_response({"error":"Invalid username or password."},401)
                aid=rows[0][0]
            raw=secrets.token_urlsafe(32)
            now=int(time.time())
            old=request.cookies.get(COOKIE,"")
            if TOKEN.fullmatch(old):
                await self.db("DELETE FROM web_sessions WHERE digest=%s",(digest(old),))
            await self.db("INSERT INTO web_sessions(digest,account_id,expires,last_seen) VALUES (%s,%s,%s,%s)",(digest(raw),aid,now+SESSION_TTL,now))
            response=json_response({"ok":True})
            response.set_cookie(COOKIE,raw,max_age=SESSION_TTL,httponly=True,secure=True,samesite="Lax",path="/")
            return response

    async def owner_auth(self,request,data):
        if (not self.rate(("owner-auth",request.remote),8) or not self.rate(("owner-auth-global",),30)
                or self.auth_slots.locked()):
            return json_response({"error":"Too many attempts. Wait one minute."},429)
        code=data.get("code")
        if self.owner_id<=0 or not isinstance(code,str) or not OWNER_CODE_MIN<=len(code)<=OWNER_CODE_MAX:
            return json_response({"error":"Invalid owner passcode."},401)
        async with self.auth_slots:
            credentials=await self.db("SELECT password_hash FROM web_owner_passcodes WHERE owner_uid=%s",(self.owner_id,))
            encoded=credentials[0][0] if credentials else "00"*16+":"+"00"*32
            valid=await asyncio.to_thread(check_password,code,encoded)
            if not credentials or not valid:
                return json_response({"error":"Invalid owner passcode."},401)
            now=int(time.time());raw=secrets.token_urlsafe(32)
            old=request.cookies.get(COOKIE,"")
            old_digest=digest(old) if TOKEN.fullmatch(old) else ""
            # Recheck and lock the actual credential in the session-issuing SQL.
            # Rotation cannot issue a session using a previously validated hash.
            username="owner_"+secrets.token_hex(8)
            unavailable_password=secrets.token_hex(16)+":"+secrets.token_hex(32)
            rows=await self.db(
                "WITH claimed AS (SELECT owner_uid FROM web_owner_passcodes WHERE owner_uid=%s AND password_hash=%s FOR UPDATE), "
                "account AS (INSERT INTO web_accounts(username,password_hash,created,telegram_uid) "
                "SELECT %s,%s,%s,owner_uid FROM claimed "
                "WHERE NOT EXISTS(SELECT 1 FROM banned_users b WHERE b.uid=claimed.owner_uid) "
                "ON CONFLICT(telegram_uid) DO UPDATE SET telegram_uid=EXCLUDED.telegram_uid WHERE NOT web_accounts.disabled RETURNING id), "
                "old_session AS (DELETE FROM web_sessions WHERE digest=%s AND EXISTS(SELECT 1 FROM account)), "
                "issued AS (INSERT INTO web_sessions(digest,account_id,expires,last_seen,owner_passcode_hash) "
                "SELECT %s,id,%s,%s,%s FROM account RETURNING account_id) SELECT account_id FROM issued",
                (self.owner_id,encoded,username,unavailable_password,now,old_digest,digest(raw),now+SESSION_TTL,now,encoded))
            if not rows:return json_response({"error":"Invalid owner passcode."},401)
            response=json_response({"ok":True})
            response.set_cookie(COOKIE,raw,max_age=SESSION_TTL,httponly=True,secure=True,samesite="Lax",path="/")
            return response

    async def access(self,acct):
        rows=await self.db("SELECT bp.maintenance,sp.private_enabled,sp.protect,vs.enabled,vs.hours,ss.enabled,ws.free_mode "
            "FROM bot_preferences bp CROSS JOIN search_preferences sp CROSS JOIN verification_settings vs CROSS JOIN stream_settings ss CROSS JOIN web_access_settings ws "
            "WHERE ws.id=1 AND bp.id=1 AND sp.id=1 AND vs.id=1 AND ss.id=1")
        if not rows:raise web.HTTPServiceUnavailable(text="Catalogue unavailable.")
        maintenance,private,protected,verify,hours,stream,free=rows[0]
        if acct["blocked"] or maintenance or not private:
            raise web.HTTPForbidden(text="Catalogue access is restricted.")
        return protected,verify and not free,hours,stream,free

    async def api(self,request):
        data=await self.body(request)
        acct=await self.account(request)
        if not acct:return json_response({"error":"Sign in to continue."},401)
        if not self.rate(("api",acct["id"]),45):return json_response({"error":"Please wait and retry."},429)
        now=int(time.time())
        await self.db("UPDATE web_sessions SET last_seen=%s WHERE digest=%s AND expires>%s AND last_seen<=%s",(now,digest(request.cookies[COOKIE]),now,now-60))
        action=data.get("action")
        if action=="logout":
            await self.db("DELETE FROM web_sessions WHERE digest=%s",(digest(request.cookies[COOKIE]),))
            r=json_response({"ok":True});r.del_cookie(COOKIE,path="/");return r
        if acct["blocked"]:return json_response({"error":"Account restricted."},403)
        if action=="push_key":
            _,public=await self.push.keys()
            return json_response({"public_key":public})
        if action=="push_subscribe":
            if not self.rate(("push_subscribe",acct["id"]),6):return json_response({"error":"Please wait before enabling again."},429)
            ok=await self.push.subscribe(acct,digest(request.cookies[COOKIE]),data.get("subscription"))
            return json_response({"ok":True}) if ok else json_response({"error":"Unsupported or invalid browser subscription."},400)
        if action=="push_unsubscribe":
            ok=await self.push.unsubscribe(acct,data.get("endpoint"))
            return json_response({"ok":True}) if ok else json_response({"error":"Invalid subscription."},400)
        if action=="profile":
            return await self.profile(acct,initial=data.get("initial") is True)
        if action=="notices":
            return await self.notices(acct)
        if action=="owner_verification":
            if self.owner_id<=0 or acct["uid"]!=self.owner_id or acct.get("blocked",False):return json_response({"error":"Owner only."},403)
            return json_response(await verification_log.summary(self.db,now))
        if action=="owner_premium_mode":
            return await self.owner_premium_mode(acct,data)
        if action=="owner_dashboard":
            return await self.owner_dashboard(acct)
        if action in ("owner_payments","owner_review_payment"):
            return await self.owner_payments(acct,data,action)
        if action in ("owner_members","owner_grant_vip","owner_remove_vip"):
            return await self.manage_members(acct,data,action)
        if action in ("support_threads","support_read","support_send","support_status"):
            return await self.support(acct,data,action)
        if action=="plans":
            return await self.plans(acct)
        if action=="quote":
            return await self.quote(acct,data)
        if action=="receipt":
            return await self.receipt(acct,data)
        if action=="link":
            return await self.link(acct)
        protected,verify,hours,stream,free=await self.access(acct)
        now=int(time.time());vip=acct["expiry"]>now
        if action=="catalogue":
            return await self.catalogue(acct,data)
        if action=="next_episode":
            return await self.next_episode(acct,data)
        if action in ("media_variants","season_files"):
            if not self.rate(("media-versions",acct["id"]),12):return json_response({"error":"Please wait before searching more versions."},429)
            return await self.media_versions(acct,data,action=="season_files")
        if action=="library_count":
            return await self.library_count()
        if action=="verify":
            if vip or not verify or acct["verified"]>now:return json_response({"ok":True})
            if not self.rate(("verify",acct["id"]),2):return json_response({"error":"Wait before requesting another verification link."},429)
            key=os.getenv("SOFTURL_API","").strip()
            if not key:return json_response({"error":"Verification is not configured. Contact support."},503)
            raw=secrets.token_urlsafe(32)
            try:
                async with httpx.AsyncClient(timeout=15) as client:
                    r=await client.get("https://softurl.in/api",params={"api":key,"url":self.base+"/cinema/verify/"+raw});r.raise_for_status()
                    body=r.json();link=body.get("shortenedUrl","");p=urlparse(link)
                    if str(body.get("status","")).casefold()!="success" or p.scheme!="https" or p.netloc.lower() not in ("softurl.in","www.softurl.in") or not p.path.strip("/"):raise ValueError()
            except Exception:
                return json_response({"error":"Verification link unavailable. Try again."},503)
            await self.db("DELETE FROM web_verify_tokens WHERE account_id=%s",(acct["id"],))
            await self.db("INSERT INTO web_verify_tokens(digest,account_id,expires) VALUES (%s,%s,%s)",(digest(raw),acct["id"],now+1800))
            return json_response({"url":link})
        if action=="external_player":
            if not self.stream or protected or not stream or (verify and not vip and acct["verified"]<=now):return json_response({"error":"Access unavailable."},403)
            return await self.external_player(acct,data,digest(request.cookies[COOKIE]))
        if action=="progress":
            if protected or not stream or (verify and not vip and acct["verified"]<=now):return json_response({"error":"Access unavailable."},403)
            return await self.save_progress(acct,data)
        if action=="download":
            if not self.stream or protected or not stream:return json_response({"error":"Browser downloads are disabled or unavailable."},503)
            if verify and not vip and acct["verified"]<=now:return json_response({"error":"Complete free verification or activate VIP.","code":"verify"},403)
            return await self.download(acct,data)
        return json_response({"error":"Invalid action."},400)

    async def notices(self,acct):
        # Deliver each most-recent success notification once per account.
        rows=await self.db("WITH delivered AS (DELETE FROM web_notices WHERE account_id=%s RETURNING kind,duration,created) "
            "SELECT kind,duration FROM delivered WHERE created>%s ORDER BY created,kind",(acct["id"],int(time.time())-7*86400))
        return json_response({"items":[{"kind":kind,"duration":duration} for kind,duration in rows]})

    async def profile(self,acct,initial=False):
        now=int(time.time());vip=acct["expiry"]>now
        # Read the day's quota in the same database round trip as access settings.
        rows=await self.db("SELECT v.enabled,v.hours,w.free_mode,COALESCE((SELECT used FROM daily_file_quota WHERE uid=%s AND day=%s),0) "
            "FROM verification_settings v CROSS JOIN web_access_settings w WHERE v.id=1 AND w.id=1",
            (acct["quota_uid"],daily_quota.day(now)))
        verify,hours,free,used=rows[0] if rows else (True,0,False,0)
        remaining=None if vip or free else max(0,daily_quota.LIMIT-used)
        payload={"free_mode":free,"username":acct["username"],"linked":bool(acct["uid"]),"vip":vip,"expiry":acct["expiry"],
            "verified":vip or free or not verify or acct["verified"]>now,"verify_hours":hours,"remaining":remaining,"limit":daily_quota.LIMIT,
            "payment":qr_enabled() and not free}
        # Only the primary verified owner sees counts. On initial opening the
        # expensive aggregate is deferred; membership and authorization are not.
        if self.owner_id>0 and acct["uid"]==self.owner_id and not acct.get("blocked",False):
            if initial:
                payload["owner_stats"]={"registered":None,"signed_in":None,"online":None}
                payload["owner_stats_deferred"]=True
            else:
                stats=await self.db("SELECT (SELECT COUNT(*) FROM web_accounts WHERE NOT disabled),COUNT(DISTINCT s.account_id),COUNT(DISTINCT CASE WHEN s.last_seen>%s THEN s.account_id END) FROM web_sessions s JOIN web_accounts a ON a.id=s.account_id WHERE NOT a.disabled AND s.expires>%s",(now-300,now))
                registered,signed_in,online=stats[0] if stats else (0,0,0)
                payload["owner_stats"]={"registered":registered,"signed_in":signed_in,"online":online}
        return json_response(payload)

    async def owner_premium_mode(self,acct,data):
        if self.owner_id<=0 or acct["uid"]!=self.owner_id or acct.get("blocked",False):
            return json_response({"error":"Owner only."},403)
        enabled=data.get("premium_enabled")
        if type(enabled) is not bool:
            return json_response({"error":"Invalid premium mode."},400)
        free=await set_free_mode(self.db,not enabled)
        return json_response({"premium_enabled":not free,"free_mode":free})

    async def support(self,acct,data,action):
        owner=self.owner_id>0 and acct["uid"]==self.owner_id
        if acct.get("blocked",False):return json_response({"error":"Account restricted."},403)
        if action=="support_status":
            if owner:
                rows=await self.db("SELECT COUNT(*) FROM web_support_messages WHERE NOT is_read AND NOT from_owner")
            else:
                rows=await self.db("SELECT COUNT(*) FROM web_support_messages WHERE NOT is_read AND from_owner AND account_id=%s",(acct["id"],))
            return json_response({"unread":int(rows[0][0]) if rows else 0})
        if action=="support_threads":
            if not owner:return json_response({"error":"Owner only."},403)
            offset=data.get("offset",0)
            if type(offset) is not int or not 0<=offset<=10000:return json_response({"error":"Invalid page."},400)
            rows=await self.db("SELECT a.id,a.username,last.message,last.from_owner,last.created,COALESCE(u.unread,0) "
                "FROM (SELECT DISTINCT ON (account_id) account_id,message,from_owner,created,id FROM web_support_messages ORDER BY account_id,id DESC) last "
                "JOIN web_accounts a ON a.id=last.account_id LEFT JOIN (SELECT account_id,COUNT(*) unread FROM web_support_messages WHERE NOT is_read AND NOT from_owner GROUP BY account_id) u ON u.account_id=a.id "
                "ORDER BY last.id DESC LIMIT 51 OFFSET %s",(offset,))
            return json_response({"threads":[{"id":str(aid),"username":name,"preview":message[:100],"from_owner":sender,"created":created,"unread":int(unread)} for aid,name,message,sender,created,unread in rows[:50]],"more":len(rows)>50})
        aid=acct["id"]
        directed=owner and "account_id" in data
        if directed:
            raw=data["account_id"]
            if not isinstance(raw,str) or not re.fullmatch(r"[1-9][0-9]{0,18}",raw) or int(raw)>9223372036854775807:
                return json_response({"error":"Invalid conversation."},400)
            aid=int(raw)
            if not await self.db("SELECT 1 FROM web_support_messages WHERE account_id=%s LIMIT 1",(aid,)):
                return json_response({"error":"Conversation not found."},404)
        elif "account_id" in data:
            return json_response({"error":"Owner only."},403)
        if action=="support_read":
            # Only the authenticated recipient marks incoming messages read; never mark a later arrival.
            now=int(time.time())
            peer_column="a.id" if directed else "a.telegram_uid"
            peer_id=aid if directed else self.owner_id
            rows=await self.db("WITH recent AS MATERIALIZED (SELECT id,from_owner,message,created FROM web_support_messages WHERE account_id=%s ORDER BY id DESC LIMIT 100), "
                "marked AS (UPDATE web_support_messages SET is_read=TRUE WHERE account_id=%s AND from_owner<>%s AND NOT is_read AND id<=(SELECT max(id) FROM recent)), "
                "presence AS (SELECT EXISTS(SELECT 1 FROM web_sessions s JOIN web_accounts a ON a.id=s.account_id WHERE "+peer_column+"=%s "
                "AND NOT a.disabled AND NOT EXISTS(SELECT 1 FROM banned_users b WHERE b.uid=a.telegram_uid) "
                "AND s.expires>%s AND s.last_seen>%s AND (s.owner_passcode_hash IS NULL OR EXISTS(SELECT 1 FROM web_owner_passcodes p WHERE p.owner_uid=a.telegram_uid AND p.password_hash=s.owner_passcode_hash))) AS online) "
                "SELECT r.id,r.from_owner,r.message,r.created,presence.online FROM presence LEFT JOIN recent r ON TRUE ORDER BY r.id ASC NULLS LAST",
                (aid,aid,directed,peer_id,now,now-90))
            return json_response({"messages":[{"id":str(mid),"from_owner":sender,"message":message,"created":created} for mid,sender,message,created,_ in rows if mid is not None],
                "peer_online":bool(rows and rows[0][4])})
        if action!="support_send":return json_response({"error":"Invalid support action."},400)
        message=data.get("message")
        if not isinstance(message,str) or not 1<=len(message.strip())<=1500:
            return json_response({"error":"Write a message of 1–1500 characters."},400)
        if not self.rate(("support",acct["id"]),10):return json_response({"error":"Too many messages. Try again shortly."},429)
        await self.db("INSERT INTO web_support_messages(account_id,from_owner,message,created,is_read) VALUES (%s,%s,%s,%s,FALSE)",(aid,directed,message.strip(),int(time.time())))
        return json_response({"ok":True})

    async def manage_members(self,acct,data,action):
        # Only the primary linked owner can inspect, grant or remove website VIP.
        if self.owner_id<=0 or acct["uid"]!=self.owner_id or acct.get("blocked",False):
            return json_response({"error":"Owner only."},403)
        now=int(time.time())
        if action=="owner_members":
            query=data.get("q","");offset=data.get("offset",0)
            if not isinstance(query,str) or len(query)>32 or type(offset) is not int or not 0<=offset<=100000:
                return json_response({"error":"Invalid member search."},400)
            query=query.strip().lower()
            if not re.fullmatch(r"[a-z0-9_]*",query):
                return json_response({"error":"Enter a website username."},400)
            rows=await self.db("SELECT a.id,a.username,a.telegram_uid IS NOT NULL,"
                "CASE WHEN a.telegram_uid IS NULL THEN a.vip_expiry WHEN m.expiry=a.vip_reset_expiry THEN 0 ELSE COALESCE(m.expiry,0) END,"
                "a.disabled OR EXISTS(SELECT 1 FROM banned_users b WHERE b.uid=a.telegram_uid) "
                "FROM web_accounts a LEFT JOIN members m ON m.id=a.telegram_uid WHERE strpos(a.username,%s)>0 "
                "ORDER BY a.username LIMIT 31 OFFSET %s",(query,offset))
            return json_response({"members":[{"id":str(aid),"username":name,"linked":linked,"expiry":int(expiry),"vip":expiry>now,"blocked":blocked} for aid,name,linked,expiry,blocked in rows[:30]],"more":len(rows)>30})
        if action=="owner_remove_vip":
            raw=data.get("account_id");expected=data.get("expected_expiry")
            if (not isinstance(raw,str) or not re.fullmatch(r"[1-9][0-9]{0,18}",raw) or int(raw)>9223372036854775807
                or type(expected) is not int or not 0<expected<=9223372036854775807):
                return json_response({"error":"Select an active VIP member."},400)
            # Lock only this website account. For a linked Telegram member, mask
            # the currently observed bot expiry without writing to members.
            # A stale list must not remove a newly renewed VIP. Revoke existing
            # website download grants; external-player grants cascade on delete.
            rows=await self.db(
                "WITH target AS MATERIALIZED (SELECT a.id,a.telegram_uid,a.vip_expiry,a.vip_reset_expiry,m.expiry AS bot_expiry "
                "FROM web_accounts a LEFT JOIN members m ON m.id=a.telegram_uid WHERE a.id=%s FOR UPDATE OF a), "
                "reset AS (UPDATE web_accounts a SET vip_expiry=0,vip_reset_expiry=CASE WHEN t.telegram_uid IS NULL THEN 0 ELSE t.bot_expiry END "
                "FROM target t WHERE a.id=t.id AND ((t.telegram_uid IS NULL AND t.vip_expiry=%s AND t.vip_expiry>%s) OR "
                "(t.telegram_uid IS NOT NULL AND t.bot_expiry=%s AND t.bot_expiry>%s AND t.bot_expiry<>t.vip_reset_expiry)) "
                "RETURNING a.id,a.telegram_uid), "
                "revoked AS (DELETE FROM web_download_grants g USING reset r WHERE g.account_id=r.id RETURNING g.digest), "
                "notice AS (INSERT INTO web_notices(account_id,kind,duration,created) SELECT id,'vip_removed',0,%s FROM reset "
                "ON CONFLICT(account_id,kind) DO UPDATE SET created=EXCLUDED.created RETURNING account_id) "
                "SELECT id,telegram_uid IS NOT NULL,(SELECT COUNT(*) FROM revoked) FROM reset",
                (int(raw),expected,now,expected,now,now))
            if not rows:return json_response({"error":"VIP already expired or changed. Refresh the member list."},409)
            return json_response({"ok":True,"linked":bool(rows[0][1]),"revoked":int(rows[0][2])})
        raw=data.get("account_id");days=data.get("days");request_id=data.get("request_id")
        if not isinstance(raw,str) or not re.fullmatch(r"[1-9][0-9]{0,18}",raw) or int(raw)>9223372036854775807 or type(days) is not int or not 1<=days<=3650 or not isinstance(request_id,str) or not re.fullmatch(r"[a-f0-9]{32}",request_id):
            return json_response({"error":"Select a member and enter 1–3650 whole days."},400)
        aid=int(raw)
        # One transaction: lock account, claim the idempotency key, extend the
        # existing expiry, and deliver an owner-granted (not payment) notice.
        rows=await self.db("WITH target AS (SELECT a.id,a.telegram_uid FROM web_accounts a WHERE a.id=%s AND NOT a.disabled "
            "AND NOT EXISTS(SELECT 1 FROM banned_users b WHERE b.uid=a.telegram_uid) FOR UPDATE OF a), "
            "requested AS (INSERT INTO web_manual_vip_grants(request_id,account_id,owner_uid,days,created) SELECT %s,t.id,%s,%s,%s FROM target t "
            "ON CONFLICT(request_id) DO NOTHING RETURNING account_id,days), "
            "site AS (UPDATE web_accounts a SET vip_expiry=GREATEST(a.vip_expiry,%s)+r.days*86400::bigint "
            "FROM requested r JOIN target t ON t.id=r.account_id WHERE a.id=r.account_id AND t.telegram_uid IS NULL RETURNING a.id,a.vip_expiry), "
            "bot AS (INSERT INTO members(id,expiry) SELECT t.telegram_uid,%s+r.days*86400::bigint FROM requested r JOIN target t ON t.id=r.account_id WHERE t.telegram_uid IS NOT NULL "
            "ON CONFLICT(id) DO UPDATE SET expiry=GREATEST(members.expiry,%s)+(EXCLUDED.expiry-%s) RETURNING id,expiry), "
            "notice AS (INSERT INTO web_notices(account_id,kind,duration,created) SELECT account_id,'grant',days,%s FROM requested "
            "ON CONFLICT(account_id,kind) DO UPDATE SET duration=EXCLUDED.duration,created=EXCLUDED.created RETURNING account_id) "
            "SELECT t.id,COALESCE(site.vip_expiry,bot.expiry),t.telegram_uid IS NOT NULL FROM target t JOIN requested r ON r.account_id=t.id "
            "LEFT JOIN site ON site.id=t.id LEFT JOIN bot ON bot.id=t.telegram_uid",
            (aid,request_id,self.owner_id,days,now,now,now,now,now,now))
        if rows and rows[0][1] is not None:
            return json_response({"ok":True,"expiry":int(rows[0][1]),"linked":bool(rows[0][2])})
        # Safe retry after a lost response. A different account/duration cannot reuse the key.
        prior=await self.db("SELECT CASE WHEN a.telegram_uid IS NULL THEN a.vip_expiry ELSE COALESCE(m.expiry,0) END,a.telegram_uid IS NOT NULL "
            "FROM web_manual_vip_grants g JOIN web_accounts a ON a.id=g.account_id LEFT JOIN members m ON m.id=a.telegram_uid "
            "WHERE g.request_id=%s AND g.account_id=%s AND g.owner_uid=%s AND g.days=%s",(request_id,aid,self.owner_id,days))
        if prior:return json_response({"ok":True,"expiry":int(prior[0][0]),"linked":bool(prior[0][1]),"already_granted":True})
        return json_response({"error":"Member unavailable or request already used."},409)

    async def owner_payments(self,acct,data,action):
        # Private website receipts, using the same atomic approval path as Telegram.
        if self.owner_id<=0 or acct["uid"]!=self.owner_id or acct.get("blocked",False):
            return json_response({"error":"Owner only."},403)
        if action=="owner_payments":
            status=data.get("status","pending");offset=data.get("offset",0)
            if status not in ("pending","approved","rejected") or type(offset) is not int or not 0<=offset<=100000:
                return json_response({"error":"Invalid payment filter."},400)
            rows=await self.db("SELECT p.id,a.username,p.price,p.days,p.utr,p.status,a.telegram_uid IS NOT NULL,a.disabled "
                "FROM payment_requests p JOIN web_accounts a ON a.id=p.web_account_id WHERE p.status=%s "
                "ORDER BY p.id DESC LIMIT 31 OFFSET %s",(status,offset))
            return json_response({"payments":[{"id":str(rid),"username":name,"price":price,"days":days,"utr":utr,"status":state,"linked":linked,"disabled":disabled}
                for rid,name,price,days,utr,state,linked,disabled in rows[:30]],"more":len(rows)>30})
        raw=data.get("payment_id");decision=data.get("decision")
        if not isinstance(raw,str) or not re.fullmatch(r"[1-9][0-9]{0,18}",raw) or int(raw)>9223372036854775807 or decision not in ("approve","reject"):
            return json_response({"error":"Select a valid payment and decision."},400)
        if decision=="approve" and data.get("payment_verified") is not True:
            return json_response({"error":"Verify the received amount and UTR before approving."},400)
        rows=await review_payment(self.db,int(raw),decision=="approve")
        if not rows:
            return json_response({"error":"Already processed or unavailable. Refresh payments."},409)
        return json_response({"ok":True,"status":"approved" if decision=="approve" else "rejected"})

    async def owner_dashboard(self,acct):
        if self.owner_id<=0 or acct["uid"]!=self.owner_id or acct.get("blocked",False):
            return json_response({"error":"Owner only."},403)
        now=int(time.time())
        rows=await self.db("SELECT "
            "(SELECT COUNT(*) FROM web_accounts a LEFT JOIN members m ON m.id=a.telegram_uid WHERE NOT a.disabled AND "
            "((a.telegram_uid IS NULL AND a.vip_expiry>%s) OR (a.telegram_uid IS NOT NULL AND m.expiry>%s AND m.expiry<>a.vip_reset_expiry))),"
            "(SELECT COUNT(*) FROM payment_requests WHERE web_account_id IS NOT NULL AND status='pending'),"
            "(SELECT COUNT(*) FROM payment_requests WHERE web_account_id IS NOT NULL AND status='approved'),"
            "(SELECT COALESCE(SUM(price),0) FROM payment_requests WHERE web_account_id IS NOT NULL AND status='approved'),"
            "(SELECT COALESCE(SUM(requests),0) FROM web_download_history),"
            "(SELECT COUNT(*) FROM web_watch_progress WHERE position_seconds>0),"
            "(SELECT COUNT(*) FROM catalogue)",(now,now))
        vip,pending,approved,amount,downloads,watched,files=rows[0] if rows else (0,0,0,0,0,0,0)
        return json_response({"active_vip":int(vip),"pending_payments":int(pending),"approved_payments":int(approved),
            "approved_amount":int(amount),"download_requests":int(downloads),"watched_titles":int(watched),"catalogue_files":int(files)})

    async def library_count(self):
        # Same file eligibility as catalogue listings. Cache globally to avoid
        # a full COUNT for every member's 30-second refresh.
        async with self.library_count_lock:
            now=time.monotonic()
            if self.library_count_cache is None or now-self.library_count_cache[0]>=15:
                rows=await self.db("SELECT COUNT(*) FROM catalogue WHERE file_id IS NOT NULL AND file_id<>'' AND kind IN ('video','document') AND file_size>0")
                self.library_count_cache=(time.monotonic(),int(rows[0][0]) if rows else 0)
            return json_response({"files":self.library_count_cache[1]})

    async def smart_search(self,acct,terms):
        query=" ".join(terms)
        if not 3<=len(query)<=60 or len(terms)>6 or not any(w.isalpha() for w in terms):
            return None,[]
        anchors=smart_search_patterns(terms)
        if not anchors or self.smart_search_slots.locked() or not self.rate(("smart-search",acct["id"]),12):
            return None,[]
        eligible="c.file_id IS NOT NULL AND c.file_id<>'' AND c.kind IN ('video','document') AND c.file_size>0"
        async with self.smart_search_slots:
            rows=None
            if time.monotonic()>=self.smart_trgm_retry_at:
                try:
                    rows=await self.db(
                        "SELECT c.name,word_similarity(%s,c.name) AS score FROM catalogue c WHERE "+eligible+
                        " AND (c.name %%> %s OR c.name ILIKE ANY(%s::text[])) "
                        "ORDER BY score DESC,c.id DESC LIMIT 300",(query,query,anchors))
                except Exception:
                    # pg_trgm is optional on managed PostgreSQL. Use bounded literal anchors instead.
                    self.smart_trgm_retry_at=time.monotonic()+300
            if rows is None:
                try:
                    rows=await self.db("SELECT c.name FROM catalogue c WHERE "+eligible+
                        " AND c.name ILIKE ANY(%s::text[]) ORDER BY c.id DESC LIMIT 300",(anchors,))
                except Exception:
                    logging.warning("Website smart-search candidates unavailable")
                    return None,[]
            return await asyncio.to_thread(smart_search_phrases,terms,[row[0] for row in rows])

    async def series_catalogue(self,acct,terms,offset,selected=-1):
        """All matching catalogue files grouped by numbered season, no title-management commands."""
        season,episode=series_sql_columns()
        eligible="c.file_id IS NOT NULL AND c.file_id<>'' AND c.kind IN ('video','document') AND c.file_size>0"
        where=eligible+"".join(" AND c.name ILIKE %s" for _ in terms)
        params=tuple("%"+term+"%" for term in terms)
        matching=("SELECT c.id,c.name,c.kind,c.file_size,c.file_id,c.thumbnail_file_id,"+
                  season+" AS season_no,"+episode+" AS episode_no FROM catalogue c WHERE "+where)
        restriction="";args=params
        if selected==-2:restriction=" WHERE season_no IS NULL"
        elif selected>=0:restriction=" WHERE season_no=%s";args+= (selected,)
        rows=await self.db("WITH tagged AS MATERIALIZED ("+matching+"), page AS (SELECT * FROM tagged"+restriction+
            " ORDER BY season_no NULLS LAST,episode_no NULLS LAST,id DESC LIMIT %s OFFSET %s) "
            "SELECT c.id,c.name,c.kind,c.file_size,COALESCE(w.position_seconds,0),COALESCE(w.duration_seconds,0),NULL::bigint,c.thumbnail_file_id IS NOT NULL "
            "FROM page c LEFT JOIN web_watch_progress w ON w.movie_id=c.id AND w.account_id=%s AND w.source_file_id=c.file_id "
            "ORDER BY c.season_no NULLS LAST,c.episode_no NULLS LAST,c.id DESC",
            (*args,25,offset,acct["id"]))
        payload={"items":[catalogue_item(row) for row in rows[:24]],"more":len(rows)>24 and offset<1000000,"series_season":selected}
        if offset==0:
            groups=await self.db("WITH tagged AS MATERIALIZED ("+matching+") SELECT season_no,COUNT(DISTINCT episode_no),COUNT(*) FROM tagged "
                "GROUP BY season_no ORDER BY season_no NULLS LAST",params)
            payload["seasons"]=[{"season":-2 if number is None else int(number),"episodes":int(episodes),"files":int(files)} for number,episodes,files in groups]
        return json_response(payload)

    async def media_versions(self,acct,data,whole_season=False):
        from media_stream import eligible as file_eligible
        raw=data.get("id")
        if not isinstance(raw,str) or not re.fullmatch(r"[1-9][0-9]{0,18}",raw) or int(raw)>9223372036854775807:
            return json_response({"error":"Invalid file."},400)
        eligible="c.file_id IS NOT NULL AND c.file_id<>'' AND c.kind IN ('video','document') AND c.file_size>0"
        rows=await self.db("SELECT c.id,c.name,c.kind,c.file_size,COALESCE(w.position_seconds,0),COALESCE(w.duration_seconds,0),NULL::bigint,c.thumbnail_file_id IS NOT NULL FROM catalogue c LEFT JOIN web_watch_progress w ON w.movie_id=c.id AND w.account_id=%s AND w.source_file_id=c.file_id WHERE c.id=%s AND "+eligible,(acct["id"],int(raw)))
        if not rows:return json_response({"error":"File not found."},404)
        original=rows[0];name=original[1];key=media_variant_key(name)
        if not file_eligible(name,original[2],original[3]):return json_response({"error":"Unsupported file."},404)
        if not key:
            return json_response({"title":str(name)[:220],"items":[catalogue_item(original)],"truncated":False})
        identity=key[1];season,episode=series_tags(name)
        if whole_season and (key[0]!="episode" or episode is None):
            return json_response({"error":"Choose a numbered episode first."},400)
        if not identity or len(identity)>24:
            return json_response({"title":str(name)[:220],"items":[catalogue_item(original)],"truncated":False})
        where=eligible+"".join(" AND c.name ILIKE %s" for _ in identity[:8])
        args=[acct["id"],*("%"+word+"%" for word in identity[:8])]
        if key[0]=="episode":
            season_sql,episode_sql=series_sql_columns()
            where+=" AND "+season_sql+"=%s";args.append(season)
            if not whole_season:where+=" AND "+episode_sql+"=%s";args.append(episode)
            else:where+=" AND "+episode_sql+" IS NOT NULL"
        bound=5000 if whole_season else 500
        candidates=await self.db("SELECT c.id,c.name,c.kind,c.file_size,COALESCE(w.position_seconds,0),COALESCE(w.duration_seconds,0),NULL::bigint,c.thumbnail_file_id IS NOT NULL FROM catalogue c LEFT JOIN web_watch_progress w ON w.movie_id=c.id AND w.account_id=%s AND w.source_file_id=c.file_id WHERE "+where+" ORDER BY c.id DESC LIMIT %s",(*args,bound+1))
        found={original[0]:original}
        for row in candidates[:bound]:
            other=media_variant_key(row[1])
            matches=bool(other and (other[:3]==key[:3] if whole_season else other==key))
            if matches and file_eligible(row[1],row[2],row[3]):found[row[0]]=row
        items=[catalogue_item(row) for row in found.values()]
        items.sort(key=lambda item:(item["episode"] or 0,int((item["quality"] or "0p")[:-1]),int(item["id"])))
        return json_response({"title":" ".join(identity).title()[:160],"items":items,"truncated":len(candidates)>bound,
                              "season":season,"episode":episode})

    async def next_episode(self,acct,data):
        raw=data.get("id")
        if not isinstance(raw,str) or not re.fullmatch(r"[1-9][0-9]{0,18}",raw) or int(raw)>9223372036854775807:
            return json_response({"error":"Invalid file."},400)
        eligible="c.file_id IS NOT NULL AND c.file_id<>'' AND c.kind IN ('video','document') AND c.file_size>0"
        rows=await self.db("SELECT c.name FROM catalogue c WHERE c.id=%s AND "+eligible,(int(raw),))
        if not rows:return json_response({"item":None})
        name=rows[0][0];season,episode=series_tags(name);identity=series_identity(name)
        if episode is None or not identity or len(identity)>12 or episode>=9999:return json_response({"item":None})
        season_sql,episode_sql=series_sql_columns()
        terms=identity[:8]
        where=eligible+"".join(" AND c.name ILIKE %s" for _ in terms)
        args=tuple("%"+term+"%" for term in terms)
        candidates=await self.db("SELECT c.id,c.name,c.kind,c.file_size,COALESCE(w.position_seconds,0),COALESCE(w.duration_seconds,0),NULL::bigint,c.thumbnail_file_id IS NOT NULL "
            "FROM catalogue c LEFT JOIN web_watch_progress w ON w.movie_id=c.id AND w.account_id=%s AND w.source_file_id=c.file_id WHERE "+where+
            " AND "+season_sql+"=%s AND "+episode_sql+"=%s ORDER BY c.id DESC LIMIT 100",
            (acct["id"],*args,season,episode+1))
        from difflib import SequenceMatcher
        candidates=[r for r in candidates if series_identity(r[1])==identity and series_tags(r[1])==(season,episode+1)]
        best=max(candidates,key=lambda r:SequenceMatcher(None,str(name).casefold(),str(r[1]).casefold(),autojunk=False).ratio(),default=None)
        return json_response({"item":catalogue_item(best) if best else None})

    async def catalogue(self,acct,data,allow_smart=True):
        q=data.get("q","");mode=data.get("mode","latest");offset=data.get("offset",0);selected=data.get("series_season")
        limit=1000000 if mode=="latest" and isinstance(q,str) and q.strip() else 480
        if mode not in ("latest","trending","continue","history") or not isinstance(q,str) or len(q)>100 or type(offset) is not int or not 0<=offset<=limit:
            return json_response({"error":"Invalid search."},400)
        terms=re.findall(r"[^\W_]+",q.casefold())[:8]
        if q.strip() and not terms:return json_response({"error":"Enter a title."},400)
        if selected is not None:
            if mode!="latest" or not terms or type(selected) is not int or not -2<=selected<=999:
                return json_response({"error":"Invalid season."},400)
            return await self.series_catalogue(acct,terms,offset,selected)
        where=["c.file_id IS NOT NULL","c.file_id<>''","c.kind IN ('video','document')","c.file_size>0"]
        args=[acct["id"]];join=" LEFT JOIN web_watch_progress w ON w.movie_id=c.id AND w.account_id=%s AND w.source_file_id=c.file_id";order="c.id DESC"
        history_column="NULL::bigint"
        if mode=="trending":
            join+=" JOIN (SELECT movie_id,COUNT(*) score FROM movie_popularity WHERE day>=%s GROUP BY movie_id) p ON p.movie_id=c.id"
            args.append(int(time.time())//86400-6);order="p.score DESC,c.id DESC"
        elif mode=="continue":
            where.extend(("w.position_seconds>0","w.position_seconds<w.duration_seconds-GREATEST(1,LEAST(30,w.duration_seconds/20))"))
            order="w.updated DESC,c.id DESC"
        elif mode=="history":
            join+=" JOIN web_download_history h ON h.movie_id=c.id AND h.account_id=%s";args.append(acct["id"])
            history_column="h.last_requested";order="h.last_requested DESC,c.id DESC"
        for term in terms:where.append("c.name ILIKE %s");args.append("%"+term+"%")
        if mode=="latest":
            # Find the eligible title page first, then look up progress for only
            # those 25 rows instead of joining the entire searchable catalogue.
            rows=await self.db("WITH page AS MATERIALIZED (SELECT c.id,c.name,c.kind,c.file_size,c.file_id,c.thumbnail_file_id FROM catalogue c WHERE "+
                " AND ".join(where)+" ORDER BY c.id DESC LIMIT %s OFFSET %s) "
                "SELECT c.id,c.name,c.kind,c.file_size,COALESCE(w.position_seconds,0),COALESCE(w.duration_seconds,0),NULL::bigint,c.thumbnail_file_id IS NOT NULL "
                "FROM page c LEFT JOIN web_watch_progress w ON w.movie_id=c.id AND w.account_id=%s AND w.source_file_id=c.file_id ORDER BY c.id DESC",
                (*args[1:],25,offset,acct["id"]))
        else:
            rows=await self.db("SELECT c.id,c.name,c.kind,c.file_size,COALESCE(w.position_seconds,0),COALESCE(w.duration_seconds,0),"+history_column+",c.thumbnail_file_id IS NOT NULL FROM catalogue c"+join+" WHERE "+" AND ".join(where)+" ORDER BY "+order+" LIMIT %s OFFSET %s",(*args,25,offset))
        if rows and mode=="latest" and offset==0 and terms and any(series_tags(row[1])[0] is not None for row in rows):
            return await self.series_catalogue(acct,terms,offset)
        if not rows and allow_smart and mode=="latest" and offset==0 and terms:
            corrected,suggestions=await self.smart_search(acct,terms)
            if corrected and corrected!=" ".join(terms):
                result=await self.catalogue(acct,dict(data,q=corrected),allow_smart=False)
                payload=json.loads(result.text)
                if payload.get("items"):
                    payload["corrected_query"]=corrected
                    return json_response(payload)
            if suggestions:
                return json_response({"items":[],"more":False,"suggestions":suggestions})
        return json_response({"items":[catalogue_item(row) for row in rows[:24]],"more":len(rows)>24 and offset<limit})

    async def thumbnail(self,request):
        """Authenticated preview of an indexed, attached thumbnail only."""
        acct=await self.account(request)
        if not acct or acct["blocked"]:raise web.HTTPForbidden()
        protected,*_=await self.access(acct)
        if protected:raise web.HTTPForbidden()
        mid=request.match_info["movie"]
        if not re.fullmatch(r"[1-9][0-9]{0,18}",mid) or int(mid)>9223372036854775807:
            raise web.HTTPNotFound()
        if not self.rate(("thumb",acct["id"]),160):raise web.HTTPTooManyRequests()
        rows=await self.db("SELECT thumbnail_file_id FROM catalogue WHERE id=%s AND kind IN ('video','document') AND file_size>0 AND file_id IS NOT NULL AND file_id<>''",(int(mid),))
        if not rows or not rows[0][0]:raise web.HTTPNotFound()
        fid=rows[0][0]
        if not isinstance(fid,str) or not re.fullmatch(r"[A-Za-z0-9_-]{10,1024}",fid):raise web.HTTPNotFound()
        async with self.thumbnail_slots:
            if fid in self.thumbnail_cache:
                expires,body=self.thumbnail_cache[fid]
                if expires>time.monotonic():
                    self.thumbnail_cache.move_to_end(fid)
                    if body is None:raise web.HTTPNotFound()
                    return web.Response(body=body,content_type="image/jpeg",headers=HEADERS)
            try:
                from io import BytesIO
                from PIL import Image
                async with asyncio.timeout(15):
                    try:
                        f=await self.bot.get_file(fid)
                        if not getattr(f,"file_size",None) or f.file_size>2*1024*1024:raise ValueError()
                        raw=await f.download_as_bytearray()
                    except Exception:
                        # Historical MTProto thumbnail IDs may not resolve via Bot API.
                        # Read only the attached thumbnail, bounded to a single chunk.
                        if self.stream is None:raise
                        from contextlib import aclosing
                        client=await self.stream.get_client()
                        raw=bytearray()
                        async with aclosing(client.stream_media(fid,limit=1)) as chunks:
                            async for chunk in chunks:
                                if len(chunk)>1024*1024:raise ValueError()
                                raw.extend(chunk)
                if len(raw)>2*1024*1024:raise ValueError()
                with Image.open(BytesIO(raw)) as image:
                    if image.width*image.height>2_000_000:raise ValueError()
                    image.thumbnail((640,640))
                    out=BytesIO();image.convert("RGB").save(out,format="JPEG",quality=80)
                    body=out.getvalue()
                expiry=time.monotonic()+3600
            except Exception:
                body=None;expiry=time.monotonic()+120
            self.thumbnail_cache[fid]=(expiry,body)
            self.thumbnail_cache.move_to_end(fid)
            while len(self.thumbnail_cache)>128:self.thumbnail_cache.popitem(last=False)
            if body is None:raise web.HTTPNotFound()
        return web.Response(body=body,content_type="image/jpeg",headers=HEADERS)

    async def save_progress(self,acct,data):
        token=data.get("token");position=data.get("position");duration=data.get("duration")
        if not isinstance(token,str) or not TOKEN.fullmatch(token) or type(position) is not int or type(duration) is not int or not 0<=position<=duration<=604800 or duration<1:
            return json_response({"error":"Invalid watch progress."},400)
        now=int(time.time())
        rows=await self.db("SELECT g.movie_id,c.file_id,g.file_digest FROM web_download_grants g JOIN catalogue c ON c.id=g.movie_id "
            "WHERE g.digest=%s AND g.account_id=%s AND g.expires>%s",(digest(token),acct["id"],now))
        if not rows or not rows[0][1] or digest(rows[0][1])!=rows[0][2]:
            return json_response({"error":"Playback link expired."},403)
        mid,fid,_=rows[0]
        await self.db("INSERT INTO web_watch_progress(account_id,movie_id,source_file_id,position_seconds,duration_seconds,updated) "
            "SELECT %s,c.id,c.file_id,%s,%s,%s FROM catalogue c WHERE c.id=%s AND c.file_id=%s "
            "ON CONFLICT(account_id,movie_id) DO UPDATE SET source_file_id=EXCLUDED.source_file_id,position_seconds=EXCLUDED.position_seconds,duration_seconds=EXCLUDED.duration_seconds,updated=EXCLUDED.updated",(acct["id"],position,duration,now,mid,fid))
        return json_response({"ok":True})

    async def download(self,acct,data):
        from media_stream import eligible
        value=data.get("id")
        if not isinstance(value,str) or not re.fullmatch(r"[1-9][0-9]{0,18}",value) or int(value)>9223372036854775807:
            return json_response({"error":"Invalid file."},400)
        mid=int(value);now=int(time.time())
        rows=await self.db("SELECT name,file_id,kind,file_size FROM catalogue WHERE id=%s",(mid,))
        if not rows or not eligible(rows[0][0],rows[0][2],rows[0][3]) or not rows[0][1]:
            return json_response({"error":"This file is not supported for browser download."},404)
        name,fid,kind,size=rows[0]
        raw=secrets.token_urlsafe(32)
        # Atomic quota charge plus grant; re-read account/linked VIP and current settings inside statement.
        day=daily_quota.day(now)
        granted=await self.db(
            "WITH allowed AS (SELECT a.id,COALESCE(a.telegram_uid,-a.id) quota_uid,"
            "(ws.free_mode OR CASE WHEN a.telegram_uid IS NULL THEN a.vip_expiry>%s ELSE (COALESCE(m.expiry,0)>%s AND m.expiry<>a.vip_reset_expiry) END) vip "
            "FROM web_accounts a LEFT JOIN members m ON m.id=a.telegram_uid "
            "CROSS JOIN bot_preferences bp CROSS JOIN search_preferences sp CROSS JOIN verification_settings vs CROSS JOIN stream_settings ss CROSS JOIN web_access_settings ws "
            "JOIN catalogue c ON c.id=%s AND c.file_id=%s "
            "WHERE a.id=%s AND NOT a.disabled AND NOT EXISTS(SELECT 1 FROM banned_users b WHERE b.uid=a.telegram_uid) "
            "AND ws.id=1 AND bp.id=1 AND NOT bp.maintenance AND sp.id=1 AND sp.private_enabled AND NOT sp.protect AND vs.id=1 AND ss.id=1 AND ss.enabled "
            "AND (ws.free_mode OR NOT vs.enabled OR a.verified_until>%s OR (CASE WHEN a.telegram_uid IS NULL THEN a.vip_expiry>%s ELSE (COALESCE(m.expiry,0)>%s AND m.expiry<>a.vip_reset_expiry) END)) FOR UPDATE OF a), "
            "charged AS (INSERT INTO daily_file_quota(uid,day,used) SELECT quota_uid,%s,1 FROM allowed WHERE NOT vip "
            "ON CONFLICT(uid,day) DO UPDATE SET used=daily_file_quota.used+1 WHERE daily_file_quota.used<%s RETURNING uid), "
            "issued AS (INSERT INTO web_download_grants(digest,account_id,movie_id,file_digest,expires) "
            "SELECT %s,id,%s,%s,%s FROM allowed WHERE vip OR EXISTS(SELECT 1 FROM charged) RETURNING digest) SELECT digest FROM issued",
            (now,now,mid,fid,acct["id"],now,now,now,day,daily_quota.LIMIT,digest(raw),mid,digest(fid),now+GRANT_TTL))
        if not granted:return json_response({"code":"limit","error":"Daily limit reached or access changed. Refresh your account or get VIP."},403)
        return json_response({"url":"/webdownload/"+raw,"stream_url":"/webmedia/"+raw,"expires":now+GRANT_TTL})

    async def external_player(self,acct,data,session_digest):
        # External players cannot carry the website cookie. Issue a distinct,
        # short-lived bearer link scoped to this paid/verified grant and session.
        from media_stream import media_type,eligible,VIDEO_TYPES
        token=data.get("token")
        if not isinstance(token,str) or not TOKEN.fullmatch(token):return json_response({"error":"Invalid playback link."},400)
        if not self.rate(("external-player",acct["id"]),10):return json_response({"error":"Wait before creating another player link."},429)
        now=int(time.time());raw=secrets.token_urlsafe(32)
        rows=await self.db("SELECT c.name,c.file_id,c.kind,c.file_size,g.file_digest FROM web_download_grants g JOIN catalogue c ON c.id=g.movie_id WHERE g.digest=%s AND g.account_id=%s AND g.expires>%s",(digest(token),acct["id"],now))
        if not rows:return json_response({"error":"Playback link expired."},403)
        name,fid,kind,size,expected=rows[0]
        if not fid or digest(fid)!=expected or not eligible(name,kind,size):return json_response({"error":"File unavailable."},403)
        issued=await self.db("INSERT INTO web_external_grants(digest,parent_digest,session_digest,expires) "
            "SELECT %s,g.digest,s.digest,LEAST(g.expires,s.expires,%s) FROM web_download_grants g JOIN web_sessions s ON s.account_id=g.account_id "
            "WHERE g.digest=%s AND g.account_id=%s AND s.digest=%s AND g.expires>%s AND s.expires>%s "
            "ON CONFLICT(parent_digest,session_digest) DO UPDATE SET digest=EXCLUDED.digest,expires=EXCLUDED.expires RETURNING expires",
            (digest(raw),now+GRANT_TTL,digest(token),acct["id"],session_digest,now,now))
        if not issued:return json_response({"error":"Playback link expired."},403)
        ext=next((ext for ext,typ in VIDEO_TYPES.items() if typ==media_type(name,kind)),".mp4")
        return json_response({"url":"/externalmedia/"+raw+"/video"+ext,"expires":issued[0][0]})

    async def authorize_external(self,request):
        from media_stream import eligible
        token=request.match_info["token"]
        if not TOKEN.fullmatch(token):raise web.HTTPNotFound(text="Invalid player link.")
        now=int(time.time())
        rows=await self.db("SELECT a.id,a.username,a.telegram_uid,a.vip_expiry,a.verified_until,a.disabled,"
            "CASE WHEN m.expiry=a.vip_reset_expiry THEN 0 ELSE m.expiry END,EXISTS(SELECT 1 FROM banned_users b WHERE b.uid=a.telegram_uid),"
            "c.name,c.file_id,c.kind,c.file_size,g.file_digest FROM web_external_grants e "
            "JOIN web_download_grants g ON g.digest=e.parent_digest JOIN web_accounts a ON a.id=g.account_id "
            "JOIN web_sessions s ON s.digest=e.session_digest AND s.account_id=a.id JOIN catalogue c ON c.id=g.movie_id "
            "LEFT JOIN members m ON m.id=a.telegram_uid WHERE e.digest=%s AND e.expires>%s AND g.expires>%s AND s.expires>%s "
            "AND (s.owner_passcode_hash IS NULL OR EXISTS(SELECT 1 FROM web_owner_passcodes p WHERE p.owner_uid=a.telegram_uid AND p.password_hash=s.owner_passcode_hash))",(digest(token),now,now,now))
        if not rows:raise web.HTTPNotFound(text="Player link expired. Reopen JK Cinema.")
        acct=account_state(rows[0][:8])
        protected,verify,_,stream,free=await self.access(acct)
        name,fid,kind,size,expected=rows[0][8:]
        if acct["blocked"] or protected or not stream or (verify and acct["expiry"]<=now and acct["verified"]<=now) or not fid or digest(fid)!=expected or not eligible(name,kind,size):
            raise web.HTTPForbidden(text="Playback access expired.")
        return name,fid,kind,size

    async def external_transfer(self,request):
        if not self.stream:raise web.HTTPServiceUnavailable(text="Playback unavailable.")
        return await self.stream.transfer(request,authorize=self.authorize_external)

    async def authorize(self,request):
        from media_stream import eligible
        token=request.match_info["token"]
        if not TOKEN.fullmatch(token):raise web.HTTPNotFound(text="Invalid link.")
        acct=await self.account(request)
        if not acct:raise web.HTTPUnauthorized(text="Sign in to JK Cinema first.")
        protected,verify,_,stream,free=await self.access(acct)
        now=int(time.time())
        if protected or not stream or (verify and acct["expiry"]<=now and acct["verified"]<=now):
            raise web.HTTPForbidden(text="Access expired. Reopen JK Cinema.")
        rows=await self.db("SELECT c.name,c.file_id,c.kind,c.file_size,g.file_digest FROM web_download_grants g JOIN catalogue c ON c.id=g.movie_id WHERE g.digest=%s AND g.account_id=%s AND g.expires>%s",(digest(token),acct["id"],now))
        if not rows:raise web.HTTPNotFound(text="Link expired. Return to JK Cinema.")
        name,fid,kind,size,expected=rows[0]
        if not fid or digest(fid)!=expected or not eligible(name,kind,size):raise web.HTTPForbidden(text="File unavailable.")
        if request.method=="GET" and request.path.startswith("/webdownload/"):
            # Count an authorized download request once per grant, not every range request.
            try:
                await self.db("WITH first_request AS (UPDATE web_download_grants SET download_logged=TRUE WHERE digest=%s AND account_id=%s AND NOT download_logged AND expires>%s RETURNING movie_id) "
                    "INSERT INTO web_download_history(account_id,movie_id,last_requested,requests) SELECT %s,movie_id,%s,1 FROM first_request "
                    "ON CONFLICT(account_id,movie_id) DO UPDATE SET last_requested=EXCLUDED.last_requested,requests=web_download_history.requests+1",(digest(token),acct["id"],now,acct["id"],now))
            except Exception:
                logging.warning("Website download history unavailable")
        return name,fid,kind,size

    async def transfer(self,request):
        if not self.stream:raise web.HTTPServiceUnavailable(text="Browser downloads unavailable.")
        return await self.stream.transfer(request,authorize=self.authorize)

    async def verification_return(self,request):
        acct=await self.account(request);raw=request.match_info["token"]
        if not acct or acct["blocked"] or not TOKEN.fullmatch(raw):raise web.HTTPForbidden(text="Sign into the same JK Cinema account and retry verification.")
        now=int(time.time())
        rows=await self.db("WITH consumed AS (DELETE FROM web_verify_tokens WHERE digest=%s AND account_id=%s AND expires>%s RETURNING account_id), "
            "verified AS (UPDATE web_accounts a SET verified_until=%s+v.hours*3600 FROM consumed c,verification_settings v WHERE a.id=c.account_id AND v.id=1 AND v.enabled RETURNING a.id,v.hours,a.verified_until AS expiry), "
            "notice AS (INSERT INTO web_notices(account_id,kind,duration,created) SELECT id,'verification',hours,%s FROM verified "
            "ON CONFLICT(account_id,kind) DO UPDATE SET duration=EXCLUDED.duration,created=EXCLUDED.created RETURNING account_id), "
            +verification_log.COUNT_CTE+" SELECT account_id FROM notice",
            (digest(raw),acct["id"],now,now,now,*verification_log.count_args(acct["username"],acct["id"],now)))
        raise web.HTTPSeeOther(location="/cinema" if rows else "/cinema?verification=expired",headers=HEADERS)

    async def plans(self,acct):
        price_rows=await self.db("SELECT name,price,days FROM web_plan_prices ORDER BY days")
        prices={name:(price,days) for name,price,days in price_rows}
        orders=await self.db("SELECT id,plan,price,status FROM payment_requests WHERE web_account_id=%s ORDER BY id DESC LIMIT 8",(acct["id"],))
        free=bool(await self.db("SELECT 1 FROM web_access_settings WHERE id=1 AND free_mode"))
        return json_response({"enabled":qr_enabled() and not free,"plans":[{"id":key,"label":row[1] if prices[key][1]==row[2] else f"{prices[key][1]} days","price":prices[key][0],"days":prices[key][1]} for key,row in price_settings.BY_NAME.items() if key in prices and prices[key][0]>0 and prices[key][1]>0],
            "orders":[{"id":rid,"plan":plan,"price":price,"status":state} for rid,plan,price,state in orders]})

    async def quote(self,acct,data):
        if not qr_enabled():return json_response({"error":"Website QR payments are not configured."},503)
        key=data.get("plan")
        if not isinstance(key,str) or key not in price_settings.BY_NAME:return json_response({"error":"Invalid plan."},400)
        rows=await self.db("SELECT price,days FROM web_plan_prices WHERE name=%s AND price>0 AND days>0 AND NOT EXISTS(SELECT 1 FROM web_access_settings WHERE id=1 AND free_mode)",(key,))
        if not rows:return json_response({"error":"Plan unavailable."},404)
        price,days=rows[0]
        await self.db("INSERT INTO web_quotes(account_id,plan,price,days,expires) VALUES (%s,%s,%s,%s,%s) ON CONFLICT(account_id) DO UPDATE SET plan=EXCLUDED.plan,price=EXCLUDED.price,days=EXCLUDED.days,expires=EXCLUDED.expires",(acct["id"],key,price,days,int(time.time())+86400))
        return json_response({"price":price,"days":days,"qr":"/cinema/qr"})

    async def share_qr(self,request):
        # Public discovery URL only. No payment, private token, user ID or
        # request-supplied destination is encoded; no third-party QR service.
        url=self.base.rstrip("/")+"/cinema"
        try:
            parsed=urlparse(url)
            if parsed.scheme!="https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
                raise ValueError()
            png=await asyncio.to_thread(website_qr_png,url)
        except Exception:
            raise web.HTTPServiceUnavailable(text="Website QR is temporarily unavailable.") from None
        headers=dict(HEADERS);headers["Cache-Control"]="public, max-age=3600"
        return web.Response(body=png,content_type="image/png",headers=headers)

    async def qr(self,request):
        acct=await self.account(request)
        if not acct or acct["blocked"] or not qr_enabled():raise web.HTTPForbidden()
        if await self.db("SELECT 1 FROM web_access_settings WHERE id=1 AND free_mode"):raise web.HTTPForbidden(text="Website access is currently free.")
        fid=os.getenv("BHARATPE_QR_FILE_ID","").strip()
        if not self.qr_cache or self.qr_cache[0]!=fid:
            from io import BytesIO
            from PIL import Image
            try:
                f=await self.bot.get_file(fid)
                if getattr(f,"file_size",0) and f.file_size>2*1024*1024:raise ValueError()
                raw=await f.download_as_bytearray()
                if len(raw)>2*1024*1024:raise ValueError()
                # Decode and re-encode the merchant's original QR, not a derived payee.
                with Image.open(BytesIO(raw)) as image:
                    if image.width*image.height>5_000_000:raise ValueError()
                    dest=BytesIO();image.convert("RGB").save(dest,format="PNG")
                self.qr_cache=(fid,dest.getvalue())
            except Exception:
                raise web.HTTPServiceUnavailable(text="QR unavailable. Do not pay.") from None
        return web.Response(body=self.qr_cache[1],content_type="image/png",headers=HEADERS)

    async def receipt(self,acct,data):
        utr=data.get("utr")
        if not qr_enabled() or not isinstance(utr,str) or not re.fullmatch(r"[0-9]{12}",utr):
            return json_response({"error":"Enter the actual 12-digit UTR from your payment receipt."},400)
        if not self.rate(("receipt",acct["id"]),3):return json_response({"error":"Wait before submitting another receipt."},429)
        rows=await self.db("INSERT INTO payment_requests(uid,plan,price,days,utr,web_account_id) SELECT 0,plan,price,days,%s,account_id FROM web_quotes WHERE account_id=%s AND expires>%s ON CONFLICT(utr) DO NOTHING RETURNING id,plan,price,days",(utr,acct["id"],int(time.time())))
        if not rows:return json_response({"error":"UTR was already submitted or quote expired. Contact admin."},409)
        rid,plan,price,days=rows[0]
        try:
            from telegram import InlineKeyboardButton as B,InlineKeyboardMarkup as M
            await self.bot.send_message(int(os.environ["LOG_CHANNEL_ID"]),f"🌐 WEBSITE PAYMENT #{rid}\nAccount: {acct['username']}\nPlan: {days} days • ₹{price}\nUTR: {utr}\nVerify the actual received payment before approval.",reply_markup=M([[B("✅ Approve",callback_data=f"webpay:yes:{rid}"),B("❌ Reject",callback_data=f"webpay:no:{rid}")]]))
        except Exception:
            # Request persists for admin /webpayments even when a log notification fails.
            pass
        return json_response({"ok":True,"id":rid,"status":"pending"})

    async def link(self,acct):
        if acct["uid"]:return json_response({"error":"This website account is already linked."},409)
        raw=secrets.token_urlsafe(32)
        await self.db("DELETE FROM web_link_tokens WHERE account_id=%s",(acct["id"],))
        await self.db("INSERT INTO web_link_tokens(digest,account_id,expires) VALUES (%s,%s,%s)",(digest(raw),acct["id"],int(time.time())+600))
        username=self.bot.username
        if not re.fullmatch(r"[A-Za-z0-9_]{5,32}",str(username)):return json_response({"error":"Bot unavailable."},503)
        return json_response({"url":"https://t.me/"+username+"?start=weblink_"+raw})

    async def music_youtube(self,request):
        acct=await self.account(request)
        if not acct:return json_response({"error":"Sign in to continue."},401)
        if acct["blocked"]:return json_response({"error":"Account restricted."},403)
        key=os.getenv("YOUTUBE_API_KEY","").strip()
        if not key:return json_response({"error":"Online music is not configured. Contact the owner."},503)
        mode=request.query.get("mode","trending")
        q=" ".join(request.query.get("q","").split())
        language=request.query.get("language","").strip()
        if mode not in ("search","trending") or len(q)>100 or language not in ("","Hindi","Bhojpuri","Punjabi","Tamil","Telugu","Marathi","Bengali","English"):
            return json_response({"error":"Invalid music search."},400)
        if mode=="search" and not q and not language:return json_response({"videos":[]})
        if not self.rate(("youtube",acct["id"]),12):return json_response({"error":"Please wait before searching again."},429)
        # Only public video metadata is fetched. The official player handles playback.
        cache_key=(mode,q.casefold(),language) if mode=="search" else ("trending",)
        async with self.youtube_lock:
            now=time.monotonic()
            cached=self.youtube_cache.get(cache_key)
            if cached and cached[0]>now:
                self.youtube_cache.move_to_end(cache_key)
                return json_response({"videos":cached[1]})
            task=self.youtube_inflight.get(cache_key)
            if task is None:
                if len(self.youtube_inflight)>=12:
                    return json_response({"error":"Music search is busy. Try again shortly."},429)
                if mode=="search":
                    while self.youtube_search_times and self.youtube_search_times[0]<now-86400:self.youtube_search_times.popleft()
                    if len(self.youtube_search_times)>=90:
                        return json_response({"error":"Today's online search limit has been reached. Trending songs may still be available."},429)
                    self.youtube_search_times.append(now)
                    params={"part":"snippet","q":" ".join(x for x in (q,language,"song") if x),"type":"video","videoCategoryId":"10",
                        "videoEmbeddable":"true","videoSyndicated":"true","safeSearch":"moderate","regionCode":"IN","maxResults":"20"}
                    method="search"
                else:
                    params={"part":"snippet,status","chart":"mostPopular","regionCode":"IN","videoCategoryId":"10","maxResults":"30"}
                    method="videos"
                task=asyncio.create_task(self.fetch_youtube_metadata(cache_key,key,mode,method,params))
                self.youtube_inflight[cache_key]=task
        # Identical requests share one metadata fetch; unrelated cached queries
        # do not wait behind network latency. Cancelling one browser is safe.
        payload,status=await asyncio.shield(task)
        return json_response(payload,status)

    async def fetch_youtube_metadata(self,cache_key,key,mode,method,params):
        try:
            try:
                async with self.youtube_slots:
                    async with httpx.AsyncClient(timeout=8) as client:
                        resp=await client.get("https://www.googleapis.com/youtube/v3/"+method,params=params,headers={"x-goog-api-key":key})
                        if resp.status_code in (403,429):
                            return {"error":"YouTube API quota or access restriction. Try later or contact the owner."},503
                        resp.raise_for_status()
                        payload=resp.json()
            except Exception:
                return {"error":"YouTube music search is temporarily unavailable."},503
            if not isinstance(payload,dict) or not isinstance(payload.get("items"),list):
                return {"error":"YouTube returned an invalid response."},503
            videos=[];seen=set()
            for item in payload["items"]:
                if not isinstance(item,dict):continue
                vid=item.get("id")
                if mode=="search":vid=vid.get("videoId") if isinstance(vid,dict) else None
                elif not isinstance(item.get("status"),dict) or item["status"].get("embeddable") is not True:continue
                if not isinstance(vid,str) or not re.fullmatch(r"[A-Za-z0-9_-]{11}",vid) or vid in seen:continue
                sn=item.get("snippet",{})
                if not isinstance(sn,dict):continue
                title=sn.get("title");channel=sn.get("channelTitle")
                if not isinstance(title,str) or not isinstance(channel,str):continue
                seen.add(vid)
                entry={"id":vid,"title":html.unescape(title)[:300],"channel":html.unescape(channel)[:150]}
                thumbnails=sn.get("thumbnails")
                if isinstance(thumbnails,dict):
                    for level in ("medium","high","default"):
                        thumb=thumbnails.get(level)
                        url=thumb.get("url") if isinstance(thumb,dict) else None
                        if isinstance(url,str) and re.fullmatch(r"https://(?:i\.ytimg\.com|img\.youtube\.com)/vi(?:_webp)?/"+vid+r"/[A-Za-z0-9_-]+\.(?:jpg|webp)",url):
                            entry["thumbnail"]=url;break
                videos.append(entry)
            async with self.youtube_lock:
                self.youtube_cache[cache_key]=(time.monotonic()+(1800 if mode=="trending" else 900),videos)
                self.youtube_cache.move_to_end(cache_key)
                while len(self.youtube_cache)>200:self.youtube_cache.popitem(last=False)
            return {"videos":videos},200
        finally:
            async with self.youtube_lock:
                self.youtube_inflight.pop(cache_key,None)

    async def music_catalogue(self,request):
        acct=await self.account(request)
        if not acct:return json_response({"error":"Sign in to continue."},401)
        protected,verify,hours,stream,free=await self.access(acct)
        allowed=not protected and stream and (not verify or acct["expiry"]>int(time.time()) or acct["verified"]>int(time.time()))
        query=request.query.get("q","").strip().casefold()
        language=request.query.get("language","").strip().casefold()
        if len(query)>100 or len(language)>50:return json_response({"error":"Invalid search."},400)
        tracks=await asyncio.to_thread(music_tracks)
        languages=sorted({t["language"] for t in tracks if t["language"]})
        filtered=[{k:v for k,v in t.items() if k!="path"} for t in tracks
            if (not language or t["language"].casefold()==language)
            and all(term in " ".join(t[k] for k in ("title","artist","album","language")).casefold() for term in query.split())]
        return json_response({"tracks":filtered[:200],"total":len(tracks),"matches":len(filtered),"languages":languages,"allowed":allowed})

    async def music_media(self,request):
        acct=await self.account(request)
        if not acct:raise web.HTTPUnauthorized()
        protected,verify,hours,stream,free=await self.access(acct)
        if protected or not stream or (verify and acct["expiry"]<=int(time.time()) and acct["verified"]<=int(time.time())):
            raise web.HTTPForbidden(text="Complete verification or activate VIP in Cinema first.")
        tracks=await asyncio.to_thread(music_tracks)
        track=next((t for t in tracks if t["id"]==request.match_info["track"]),None)
        if not track:raise web.HTTPNotFound()
        download=request.query.get("download")=="1"
        if download and not track["download"]:raise web.HTTPForbidden()
        path=track["path"]
        headers=dict(HEADERS)
        if download:headers["Content-Disposition"]='attachment; filename="'+path.name+'"'
        response=web.FileResponse(path,headers=headers)
        response.content_type=MUSIC_TYPES[path.suffix.lower()]
        return response

    def attach(self,application):
        application.on_startup.append(self.push.start)
        application.on_cleanup.append(self.push.stop)
        assets={"/cinema/music":("web_music.html","text/html"),"/cinema/music.js":("web_music.js","application/javascript"),"/cinema":("web_portal.html","text/html"),"/cinema/style.css":("web_portal.css","text/css"),"/cinema/app.js":("web_portal.js","application/javascript"),"/cinema/manifest.webmanifest":("web_manifest.json","application/manifest+json"),"/cinema/sw.js":("web_sw.js","application/javascript"),"/cinema/cover-music.webp":("cover_music.webp","image/webp"),"/cinema/cinema-entry.webp":("cinema_entry.webp","image/webp"),"/cinema/royal-hero.webp":("royal_hero.webp","image/webp"),"/cinema/royal-splash-192.png":("royal_splash_192.png","image/png"),"/cinema/royal-splash-512.png":("royal_splash_512.png","image/png"),"/cinema/icon-192.png":("jk_icon_192.png","image/png"),"/cinema/icon-512.png":("jk_icon_512.png","image/png")}
        async def asset(request):
            if request.path=="/cinema/music":
                acct=await self.account(request)
                if not acct or acct["blocked"]:raise web.HTTPSeeOther(location="/cinema",headers=HEADERS)
            filename,kind=assets[request.path]
            headers=dict(HEADERS);headers["Content-Security-Policy"]="default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; media-src 'self'; img-src 'self'; manifest-src 'self'; worker-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
            if request.path=="/cinema/music":
                headers["Content-Security-Policy"]=headers["Content-Security-Policy"].replace("img-src 'self';","img-src 'self' https://i.ytimg.com https://img.youtube.com;")+"; frame-src https://www.youtube-nocookie.com https://www.youtube.com"
                headers["Referrer-Policy"]="strict-origin-when-cross-origin"
            if request.path=="/cinema/sw.js":headers["Service-Worker-Allowed"]="/cinema"
            if kind in ("image/png","image/webp"):return web.Response(body=(ROOT/filename).read_bytes(),content_type=kind,headers=headers)
            body=(ROOT/filename).read_text(encoding="utf-8")
            if request.path=="/cinema/music":
                body=body.replace("MUSIC_ACCOUNT_KEY",digest("music-state:"+str(acct["id"])))
            if request.path=="/cinema":
                headers.pop("X-Robots-Tag",None)
                canonical='<link rel="canonical" href="'+html.escape(self.base+"/cinema",quote=True)+'">'
                verification=os.getenv("GOOGLE_SITE_VERIFICATION","").strip()
                if re.fullmatch(r"[A-Za-z0-9_-]{10,200}",verification):
                    canonical+='<meta name="google-site-verification" content="'+verification+'">'
                body=body.replace("<!--CANONICAL-->",canonical)
            return web.Response(text=body,content_type=kind,headers=headers)
        async def verification_guide(request):
            return web.FileResponse(ROOT/"verification_guide.mp4",headers={**HEADERS,"Content-Type":"video/mp4"})
        async def robots(request):
            text="User-agent: *\nAllow: /cinema\nDisallow: /cinema/api\nDisallow: /cinema/auth\nDisallow: /cinema/qr\nDisallow: /cinema/verify/\nDisallow: /app\nDisallow: /webdownload/\nDisallow: /webmedia/\nDisallow: /externalmedia/\nDisallow: /download/\nDisallow: /media/\nDisallow: /watch/\nDisallow: /telegram\nSitemap: "+self.base+"/sitemap.xml\n"
            return web.Response(text=text,content_type="text/plain")
        async def sitemap(request):
            body='<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>'+html.escape(self.base+"/cinema")+'</loc></url></urlset>'
            return web.Response(text=body,content_type="application/xml")
        async def google_verification(request):
            # Exact Google-issued public ownership file; no login is required.
            return web.Response(body=(ROOT/"google30b31ce5c2f0cbaa.html").read_bytes(),content_type="text/html",headers=HEADERS)
        application.router.add_get("/google30b31ce5c2f0cbaa.html",google_verification)
        application.router.add_get("/robots.txt",robots)
        application.router.add_get("/sitemap.xml",sitemap)
        for path in assets:application.router.add_get(path,asset)
        application.router.add_get("/cinema/music/online",self.music_youtube)
        application.router.add_get("/cinema/music/library",self.music_catalogue)
        application.router.add_get("/cinema/music/media/{track}",self.music_media)
        application.router.add_post("/cinema/auth",self.auth)
        application.router.add_post("/cinema/api",self.api)
        application.router.add_get("/cinema/thumbnail/{movie}",self.thumbnail)
        application.router.add_get("/cinema/qr",self.qr)
        application.router.add_get("/cinema/share-qr.png",self.share_qr)
        application.router.add_get("/cinema/verification-guide.mp4",verification_guide)
        application.router.add_get("/cinema/verify/{token}",self.verification_return)
        application.router.add_get("/webdownload/{token}",self.transfer)
        application.router.add_get("/webmedia/{token}",self.transfer)
        application.router.add_get("/externalmedia/{token}/{filename}",self.external_transfer)

async def link_account(db,uid,raw):
    if not TOKEN.fullmatch(raw):return False
    now=int(time.time());day=daily_quota.day(now)
    rows=await db("WITH claimed AS (DELETE FROM web_link_tokens WHERE digest=%s AND expires>%s RETURNING account_id), "
        "locked AS (SELECT a.id,a.vip_expiry FROM web_accounts a JOIN claimed c ON c.account_id=a.id WHERE a.telegram_uid IS NULL AND NOT a.disabled "
        "AND NOT EXISTS(SELECT 1 FROM web_accounts x WHERE x.telegram_uid=%s) FOR UPDATE OF a), "
        "linked AS (UPDATE web_accounts a SET telegram_uid=%s,vip_expiry=0 FROM locked l WHERE a.id=l.id RETURNING a.id,l.vip_expiry), "
        "vip AS (INSERT INTO members(id,expiry) SELECT %s,vip_expiry FROM linked WHERE vip_expiry>%s ON CONFLICT(id) DO UPDATE SET expiry=GREATEST(members.expiry,%s)+(EXCLUDED.expiry-%s) RETURNING id), "
        "merged AS (INSERT INTO daily_file_quota(uid,day,used) SELECT %s,q.day,q.used FROM linked l JOIN daily_file_quota q ON q.uid=-l.id WHERE q.day=%s "
        "ON CONFLICT(uid,day) DO UPDATE SET used=LEAST(15,daily_file_quota.used+EXCLUDED.used)) SELECT id FROM linked",
        (digest(raw),now,uid,uid,uid,now,now,now,uid,day))
    return bool(rows)

async def review_payment(db,rid,approve):
    if not approve:
        return await db("UPDATE payment_requests SET status='rejected' WHERE id=%s AND web_account_id IS NOT NULL AND status='pending' RETURNING id",(rid,))
    now=int(time.time())
    return await db("WITH locked AS (SELECT p.id,p.days,p.web_account_id,a.telegram_uid FROM payment_requests p JOIN web_accounts a ON a.id=p.web_account_id "
        "WHERE p.id=%s AND p.status='pending' AND NOT a.disabled FOR UPDATE OF p,a), "
        "approved AS (UPDATE payment_requests p SET status='approved' FROM locked l WHERE p.id=l.id RETURNING l.web_account_id,l.telegram_uid,p.days), "
        "site_vip AS (UPDATE web_accounts a SET vip_expiry=GREATEST(a.vip_expiry,%s)+p.days*86400::bigint FROM approved p WHERE a.id=p.web_account_id AND p.telegram_uid IS NULL RETURNING a.id), "
        "bot_vip AS (INSERT INTO members(id,expiry) SELECT telegram_uid,%s+days*86400::bigint FROM approved WHERE telegram_uid IS NOT NULL "
        "ON CONFLICT(id) DO UPDATE SET expiry=GREATEST(members.expiry,%s)+(EXCLUDED.expiry-%s) RETURNING id), "
        "notice AS (INSERT INTO web_notices(account_id,kind,duration,created) SELECT web_account_id,'payment',days,%s FROM approved "
        "ON CONFLICT(account_id,kind) DO UPDATE SET duration=EXCLUDED.duration,created=EXCLUDED.created RETURNING account_id) SELECT web_account_id FROM approved",
        (rid,now,now,now,now,now))

async def set_web_price(db,args):
    help_text=("🌐 WEBSITE PLAN PRICES (separate from bot)\n\n"
        "/setwebprice WEEK 1MONTH 2MONTH 3MONTH 6MONTH 12MONTH\n"
        "Example: /setwebprice 21 41 81 149 349 599\n"
        "Order: 7, 30, 60, 90, 180, 365 days (default durations).\n\n"
        "One plan: /setwebprice month 99\n"
        "Custom duration: /setwebprice month 99 30\n"
        "Price 0 disables a plan. Bot prices remain unchanged.")
    if not args:
        rows=await db("SELECT name,price,days FROM web_plan_prices ORDER BY days")
        return help_text+"\n\nCurrent website prices:\n"+"\n".join(f"{key}: ₹{price} • {days} days" for key,price,days in rows)
    if len(args)==6:
        try:
            changes=price_settings.parse_changes(args)
        except ValueError:
            return "Invalid price format.\n\n"+help_text
        params=[]
        for key,amount in changes.items():
            params.extend((key,amount,price_settings.BY_NAME[key][2]))
        placeholders=",".join(["(%s,%s,%s)"]*len(changes))
        rows=await db("INSERT INTO web_plan_prices(name,price,days) VALUES "+placeholders+
            " ON CONFLICT(name) DO UPDATE SET price=EXCLUDED.price RETURNING name,price,days",tuple(params))
        current={key:(price,days) for key,price,days in rows}
        return "✅ Website plan prices updated. Bot prices unchanged.\n"+"\n".join(
            f"• {label}: ₹{current[key][0]} • {current[key][1]} days"
            for key,label,*_ in price_settings.PLANS if key in current)
    if len(args) not in (2,3):
        return "Invalid price format.\n\n"+help_text
    key=price_settings.normalize(args[0])
    if key not in price_settings.BY_NAME or not all(v.isascii() and v.isdecimal() and len(v)<=7 for v in args[1:]):
        return "Invalid plan. Use week, month, 2month, quarter, 6month or year and a whole rupee amount."
    amount=int(args[1]);duration=int(args[2]) if len(args)==3 else None
    if amount>1000000 or (duration is not None and not 1<=duration<=3650):
        return "Price must be 0–1000000 and duration 1–3650 days."
    if duration is None:
        rows=await db("UPDATE web_plan_prices SET price=%s WHERE name=%s RETURNING price,days",(amount,key))
    else:
        rows=await db("UPDATE web_plan_prices SET price=%s,days=%s WHERE name=%s RETURNING price,days",(amount,duration,key))
    if not rows:return "Website plan not found."
    price,days=rows[0]
    return f"✅ Website {key}: ₹{price} • {days} days. Bot prices unchanged."

async def set_free_mode(db,mode=None):
    if mode is None:
        rows=await db("SELECT free_mode FROM web_access_settings WHERE id=1")
    else:
        # Revoke website grants on switching from unlimited to normal access.
        rows=await db("WITH changed AS (UPDATE web_access_settings SET free_mode=%s WHERE id=1 AND free_mode<>%s RETURNING free_mode), revoked AS (DELETE FROM web_download_grants WHERE EXISTS(SELECT 1 FROM changed WHERE NOT free_mode)) SELECT free_mode FROM changed UNION ALL SELECT free_mode FROM web_access_settings WHERE id=1 AND NOT EXISTS(SELECT 1 FROM changed)",(mode,mode))
    return bool(rows and rows[0][0])

async def premium_reset_preview(db):
    now=int(time.time())
    rows=await db("SELECT COUNT(*) FILTER (WHERE a.telegram_uid IS NULL AND a.vip_expiry>%s),"
        "COUNT(*) FILTER (WHERE a.telegram_uid IS NOT NULL AND m.expiry>%s AND m.expiry<>a.vip_reset_expiry) "
        "FROM web_accounts a LEFT JOIN members m ON m.id=a.telegram_uid",(now,now))
    return tuple(rows[0]) if rows else (0,0)

async def reset_all_website_premium(db):
    """Reset current website VIP only, including linked accounts. Bot VIP is read-only."""
    now=int(time.time())
    rows=await db(
        "WITH accounts AS MATERIALIZED (SELECT a.id,a.telegram_uid,a.vip_expiry,a.vip_reset_expiry,m.expiry AS bot_expiry "
        "FROM web_accounts a LEFT JOIN members m ON m.id=a.telegram_uid ORDER BY a.id FOR UPDATE OF a), "
        "reset AS (UPDATE web_accounts a SET vip_expiry=0,vip_reset_expiry=CASE WHEN x.telegram_uid IS NULL THEN 0 ELSE x.bot_expiry END "
        "FROM accounts x WHERE a.id=x.id AND ((x.telegram_uid IS NULL AND x.vip_expiry>%s) OR "
        "(x.telegram_uid IS NOT NULL AND x.bot_expiry>%s AND x.bot_expiry<>x.vip_reset_expiry)) "
        "RETURNING a.id,a.telegram_uid), "
        "revoked AS (DELETE FROM web_download_grants g USING reset a WHERE g.account_id=a.id RETURNING g.digest) "
        "SELECT (SELECT COUNT(*) FROM reset WHERE telegram_uid IS NULL),(SELECT COUNT(*) FROM reset WHERE telegram_uid IS NOT NULL),(SELECT COUNT(*) FROM revoked)",
        (now,now))
    return tuple(rows[0]) if rows else (0,0,0)

def valid_owner_passcode(code):
    return (isinstance(code,str) and OWNER_CODE_MIN<=len(code)<=OWNER_CODE_MAX
        and code.isascii() and all(33<=ord(c)<=126 for c in code)
        and any(c.isalpha() for c in code) and any(c.isdigit() for c in code)
        and len(set(code))>=6)

async def set_owner_passcode(db,owner_uid,code):
    if not isinstance(owner_uid,int) or owner_uid<=0 or not valid_owner_passcode(code):
        raise ValueError("Invalid owner passcode")
    encoded=await asyncio.to_thread(password_hash,code)
    # Rotation invalidates previous passcode and existing linked owner sessions.
    await db("WITH saved AS (INSERT INTO web_owner_passcodes(owner_uid,password_hash) VALUES (%s,%s) "
        "ON CONFLICT(owner_uid) DO UPDATE SET password_hash=EXCLUDED.password_hash RETURNING owner_uid) "
        "DELETE FROM web_sessions s USING web_accounts a,saved x WHERE s.account_id=a.id AND a.telegram_uid=x.owner_uid",
        (owner_uid,encoded))


