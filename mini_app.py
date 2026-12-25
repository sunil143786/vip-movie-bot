"""Authenticated, read-only Telegram Mini App for the existing media catalogue."""
import asyncio
import hashlib
import hmac
import json
import os
import re
import time
from collections import OrderedDict, deque
from pathlib import Path
from urllib.parse import parse_qsl

from aiohttp import web
import daily_quota

ROOT=Path(__file__).resolve().parent
PAGE=24
MAX_OFFSET=480
AUTH_TTL=3600
HEADERS={"Cache-Control":"private, no-store","X-Content-Type-Options":"nosniff",
         "Referrer-Policy":"no-referrer","X-Robots-Tag":"noindex, nofollow"}

def configured(base):
    return bool(base and os.getenv("WEBHOOK_SECRET","").strip()
                and os.getenv("MINI_APP_ENABLED","1").strip().lower() not in ("0","false","off","no"))

def url(base):
    return base+"/app" if configured(base) else None

def button(base_url):
    from telegram import InlineKeyboardButton, WebAppInfo
    return InlineKeyboardButton("🎬 JK CINEMA APP",web_app=WebAppInfo(url=base_url),style="success")

def authenticate(raw,token,now=None):
    """Accept only a fresh signed Telegram user, never initDataUnsafe."""
    if not isinstance(raw,str) or not 1<=len(raw)<=8000 or not token:
        return None
    try:
        pairs=parse_qsl(raw,keep_blank_values=True,strict_parsing=True,max_num_fields=32,errors="strict")
        fields=dict(pairs)
        if len(pairs)!=len(fields):
            return None
        supplied=fields.pop("hash","")
        if not re.fullmatch(r"[a-fA-F0-9]{64}",supplied):
            return None
        check="\n".join(k+"="+v for k,v in sorted(fields.items()))
        secret=hmac.new(b"WebAppData",token.encode(),hashlib.sha256).digest()
        expected=hmac.new(secret,check.encode(),hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected,supplied.lower()):
            return None
        auth=int(fields["auth_date"])
        now=int(time.time()) if now is None else now
        if auth>now+30 or now-auth>AUTH_TTL:
            return None
        user=json.loads(fields["user"])
        uid=user.get("id")
        if type(uid) is not int or not 0<uid<2**63:
            return None
        return uid
    except (ValueError,KeyError,TypeError,AttributeError,UnicodeError):
        return None

def response(payload,status=200):
    return web.json_response(payload,status=status,headers=HEADERS)

class Catalogue:
    def __init__(self,bot,db,admins,token):
        self.bot=bot
        self.db=db
        self.admins=frozenset((admins,) if isinstance(admins,int) else admins)
        self.token=token
        self.requests=OrderedDict()
        self.slots=asyncio.Semaphore(4)

    def allow(self,uid):
        now=time.monotonic()
        record=self.requests.setdefault(uid,deque())
        self.requests.move_to_end(uid)
        while record and record[0]<now-60:
            record.popleft()
        while len(self.requests)>4096:
            self.requests.popitem(last=False)
        if len(record)>=25:
            return False
        record.append(now)
        return True

    async def page(self,request):
        if request.content_length is not None and request.content_length>12000:
            return response({"error":"Request too large."},413)
        try:
            payload=await request.json()
        except Exception:
            return response({"error":"Invalid request."},400)
        if not isinstance(payload,dict):
            return response({"error":"Invalid request."},400)
        uid=authenticate(payload.get("initData"),self.token)
        if uid is None:
            return response({"error":"Open or reopen the app from the Telegram bot."},401)
        mode=payload.get("mode","latest"); q=payload.get("q",""); offset=payload.get("offset",0)
        if mode not in ("latest","trending","saved") or not isinstance(q,str) or len(q)>100 or type(offset) is not int or not 0<=offset<=MAX_OFFSET:
            return response({"error":"Invalid search."},400)
        if not self.allow(uid) or self.slots.locked():
            return response({"error":"Please wait a few seconds and try again."},429)
        async with self.slots:
            now=int(time.time())
            status=await self.db(
                "SELECT EXISTS(SELECT 1 FROM banned_users WHERE uid=%s),bp.maintenance,sp.private_enabled,"
                "EXISTS(SELECT 1 FROM members WHERE id=%s AND expiry>%s) "
                "FROM bot_preferences bp CROSS JOIN search_preferences sp WHERE bp.id=1 AND sp.id=1",(uid,uid,now))
            if not status:
                return response({"error":"Catalogue temporarily unavailable."},503)
            banned,maintenance,private_enabled,vip=status[0]
            if uid not in self.admins and (banned or maintenance or not private_enabled):
                return response({"error":"Catalogue access is currently restricted."},403)
            unlimited=bool(vip or uid in self.admins)
            remaining=None if unlimited else await daily_quota.remaining(self.db,uid)
            terms=re.findall(r"[^\W_]+",q.casefold())[:8]
            if q.strip() and not terms:
                return response({"error":"Enter a title to search."},400)
            where=["c.file_id IS NOT NULL","c.file_id<>''","c.kind IN ('video','document')"]
            args=[]
            for term in terms:
                where.append("c.name ILIKE %s")
                args.append("%"+term+"%")
            join=""
            order="c.id DESC"
            if mode=="saved":
                join=" JOIN vip_watchlist w ON w.movie_id=c.id AND w.uid=%s"
                args.insert(0,uid)
                order="w.saved_at DESC,c.id DESC"
            elif mode=="trending":
                join=" JOIN (SELECT movie_id,COUNT(*) score FROM movie_popularity WHERE day>=%s GROUP BY movie_id) p ON p.movie_id=c.id"
                args.insert(0,now//86400-6)
                order="p.score DESC,c.id DESC"
            rows=await self.db("SELECT c.id,c.name,c.kind,c.file_size FROM catalogue c"+join+
                               " WHERE "+" AND ".join(where)+" ORDER BY "+order+" LIMIT %s OFFSET %s",
                               (*args,PAGE+1,offset))
            username=self.bot.username
            if not re.fullmatch(r"[A-Za-z0-9_]{5,32}",str(username)):
                return response({"error":"Bot temporarily unavailable."},503)
            items=[{"id":str(mid),"title":str(name or "Untitled")[:220],"kind":kind,
                    "size":size if type(size) is int and size>0 else None} for mid,name,kind,size in rows[:PAGE]]
            return response({"items":items,"more":len(rows)>PAGE and offset<MAX_OFFSET,"bot":username,
                             "vip":bool(vip),"unlimited":unlimited,"remaining":remaining,"limit":daily_quota.LIMIT})

    def attach(self,webapp):
        async def asset(request):
            path,mime=assets[request.path]
            body=(ROOT/path).read_text(encoding="utf-8")
            headers=dict(HEADERS)
            headers["Content-Security-Policy"]="default-src 'none'; script-src 'self' https://telegram.org; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; object-src 'none'; form-action 'none'"
            return web.Response(text=body,content_type=mime,headers=headers)
        assets={"/app":("mini_app.html","text/html"),"/app/style.css":("mini_app.css","text/css"),
                "/app/app.js":("mini_app.js","application/javascript")}
        for route in assets:
            webapp.router.add_get(route,asset)
        webapp.router.add_post("/app/api/catalogue",self.page)
