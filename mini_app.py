"""Authenticated, read-only Telegram Mini App for the existing media catalogue."""
import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import httpx
import price_settings
from collections import OrderedDict, deque
from pathlib import Path
from urllib.parse import parse_qsl,urlparse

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
    def __init__(self,bot,db,admins,token,base=None,stream=None):
        self.bot=bot
        self.db=db
        self.admins=frozenset((admins,) if isinstance(admins,int) else admins)
        self.token=token
        self.base=base
        self.stream=stream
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

    async def action(self,request):
        try:
            data=await request.json()
            if not isinstance(data,dict):raise ValueError()
            uid=authenticate(data.get("initData"),self.token)
        except Exception:
            return response({"error":"Invalid request."},400)
        if uid is None:return response({"error":"Reopen the app in Telegram."},401)
        if not self.allow(uid) or self.slots.locked():return response({"error":"Wait a few seconds."},429)
        async with self.slots:
            now=int(time.time());admin=uid in self.admins
            rows=await self.db("SELECT EXISTS(SELECT 1 FROM banned_users WHERE uid=%s),bp.maintenance,sp.private_enabled,sp.protect,vs.enabled,vs.hours,"
                "EXISTS(SELECT 1 FROM members WHERE id=%s AND expiry>%s),EXISTS(SELECT 1 FROM verified_users WHERE uid=%s AND expiry>%s),fs.enabled,ss.enabled "
                "FROM bot_preferences bp CROSS JOIN search_preferences sp CROSS JOIN verification_settings vs CROSS JOIN fsub_settings fs CROSS JOIN stream_settings ss "
                "WHERE bp.id=1 AND sp.id=1 AND vs.id=1 AND fs.id=1 AND ss.id=1",(uid,uid,now,uid,now))
            if not rows:return response({"error":"Service unavailable."},503)
            banned,maintenance,private,protected,verify,hours,vip,verified,fsub,stream=rows[0]
            if not admin and (banned or maintenance or not private):return response({"error":"Access currently restricted."},403)
            action=data.get("action")
            if action=="plans":
                plans=await price_settings.stars_plans(self.db)
                return response({"plans":[{"id":key,"label":price_settings.BY_NAME[key][1],"price":price,"days":days} for key,(price,days) in plans.items()],"vip":vip})
            if action=="invoice":
                plan=data.get("plan")
                plans=await price_settings.stars_plans(self.db)
                if not isinstance(plan,str) or plan not in plans:return response({"error":"Plan unavailable."},400)
                price,days=plans[plan];payload=secrets.token_urlsafe(24)
                await self.db("INSERT INTO stars_orders(payload,uid,price,days) VALUES (%s,%s,%s,%s)",(payload,uid,price,days))
                try:
                    from telegram import LabeledPrice
                    link=await self.bot.create_invoice_link(title="JK Cinema VIP",description=f"{days} days VIP • one-time payment",payload=payload,provider_token="",currency="XTR",prices=[LabeledPrice("VIP membership",price)])
                    parsed=urlparse(link)
                    if parsed.scheme!="https" or parsed.netloc!="t.me":raise ValueError()
                except Exception:
                    return response({"error":"Could not create the Telegram Stars invoice."},503)
                return response({"invoice":link})
            if action=="verify":
                if vip or not verify or verified:return response({"ok":True})
                key=os.getenv("SOFTURL_API","").strip()
                if not key:return response({"error":"Verification link unavailable."},503)
                raw=secrets.token_urlsafe(24)
                try:
                    async with httpx.AsyncClient(timeout=15) as client:
                        r=await client.get("https://softurl.in/api",params={"api":key,"url":f"https://t.me/{self.bot.username}?start=verify_{raw}"})
                        r.raise_for_status();body=r.json();link=body.get("shortenedUrl","");parsed=urlparse(link)
                        if str(body.get("status","")).casefold()!="success" or parsed.scheme!="https" or parsed.netloc.lower() not in ("softurl.in","www.softurl.in") or not parsed.path.strip("/"):raise ValueError()
                except Exception:
                    return response({"error":"Verification link unavailable."},503)
                await self.db("DELETE FROM verification_tokens WHERE expiry<=%s OR uid=%s",(now,uid))
                await self.db("INSERT INTO verification_tokens(digest,uid,expiry,stage,movie_id,batch_key) VALUES (%s,%s,%s,1,NULL,NULL)",(hashlib.sha256(raw.encode()).hexdigest(),uid,now+1800))
                return response({"url":link})
            if action!="download":return response({"error":"Invalid action."},400)
            if not self.base or not self.stream or protected or not stream:
                return response({"error":"Browser download is unavailable or disabled by file protection."},503)
            if verify and not vip and not verified:return response({"code":"verify","error":"Complete verification or activate VIP."},403)
            if fsub and not admin:
                channels=await self.db("SELECT c.id,c.link,EXISTS(SELECT 1 FROM fsub_requests r WHERE r.channel=c.id AND r.uid=%s) FROM fsub_channels c ORDER BY c.id",(uid,))
                missing=[]
                try:
                    import force_subscribe
                    for cid,link,requested in channels:
                        member=await self.bot.get_chat_member(cid,uid)
                        if requested and member.status=="left":continue
                        if member.status not in ("creator","administrator","member") and not (member.status=="restricted" and member.is_member):
                            missing.append(force_subscribe.join_link(link))
                except Exception:
                    return response({"error":"Channel membership check unavailable."},503)
                if missing:return response({"code":"join","links":missing,"error":"Join the required channels and retry."},403)
            value=data.get("id")
            if not isinstance(value,str) or not re.fullmatch(r"[1-9][0-9]{0,18}",value) or int(value)>9223372036854775807:return response({"error":"Invalid file."},400)
            from media_stream import eligible,digest
            mid=int(value);file_rows=await self.db("SELECT name,file_id,kind,file_size FROM catalogue WHERE id=%s",(mid,))
            if not file_rows or not file_rows[0][1] or not eligible(file_rows[0][0],file_rows[0][2],file_rows[0][3]):
                return response({"error":"This file cannot be downloaded in a browser."},404)
            fid=file_rows[0][1];raw=secrets.token_urlsafe(32);day=daily_quota.day(now)
            issued=await self.db(
                "WITH allowed AS (SELECT (%s OR EXISTS(SELECT 1 FROM members WHERE id=%s AND expiry>%s)) unlimited "
                "FROM catalogue c CROSS JOIN bot_preferences bp CROSS JOIN search_preferences sp CROSS JOIN verification_settings vs CROSS JOIN stream_settings ss "
                "WHERE c.id=%s AND c.file_id=%s AND bp.id=1 AND sp.id=1 AND vs.id=1 AND ss.id=1 AND ss.enabled AND NOT sp.protect "
                "AND (%s OR (NOT bp.maintenance AND sp.private_enabled AND NOT EXISTS(SELECT 1 FROM banned_users WHERE uid=%s))) "
                "AND (NOT vs.enabled OR EXISTS(SELECT 1 FROM members WHERE id=%s AND expiry>%s) OR EXISTS(SELECT 1 FROM verified_users WHERE uid=%s AND expiry>%s))), "
                "charged AS (INSERT INTO daily_file_quota(uid,day,used) SELECT %s,%s,1 FROM allowed WHERE NOT unlimited "
                "ON CONFLICT(uid,day) DO UPDATE SET used=daily_file_quota.used+1 WHERE daily_file_quota.used<%s RETURNING uid), "
                "issued AS (INSERT INTO stream_grants(digest,uid,movie_id,expiry,file_digest,mini_app) SELECT %s,%s,%s,%s,%s,TRUE FROM allowed WHERE unlimited OR EXISTS(SELECT 1 FROM charged) RETURNING digest) SELECT digest FROM issued",
                (admin,uid,now,mid,fid,admin,uid,uid,now,uid,now,uid,day,daily_quota.LIMIT,digest(raw),uid,mid,now+3600,digest(fid)))
            if not issued:return response({"code":"limit","error":"Free daily limit reached or access changed."},403)
            return response({"url":self.base+"/download/"+raw})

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
        webapp.router.add_post("/app/api/action",self.action)
