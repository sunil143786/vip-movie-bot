"""Mongo-only cinema portal. No PostgreSQL or legacy account access."""
import asyncio
import os
import mongo_features as mf
import mongo_stream
import hashlib
import hmac
import html
import re
import secrets
import time
from collections import OrderedDict
from urllib.parse import urlencode
from mongo_catalog import is_mongo_id, mongo_filter

PAGE=12
MAX_THUMB=512*1024
SESSION_AGE=7*86400
USERNAME=re.compile(r"[a-z0-9_]{3,32}")
def esc(value):return html.escape(str(value),quote=True)
def digest(value):return hashlib.sha256(value.encode()).hexdigest()
def password_hash(password,salt):
    return hashlib.scrypt(password.encode(),salt=bytes.fromhex(salt),n=16384,r=8,p=1,dklen=32).hex()
def image_type(data):
    if len(data)>MAX_THUMB:return None
    if data.startswith(b"\xff\xd8\xff"):return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):return "image/png"
    if data[:4]==b"RIFF" and data[8:12]==b"WEBP":return "image/webp"
    return None

CSS="""
*{box-sizing:border-box}body{margin:0;background:#10111a;color:#f5f4ff;font:16px system-ui,sans-serif}a{color:inherit;text-decoration:none}header{border-bottom:1px solid #303040;display:flex;align-items:center;justify-content:space-between;padding:18px 5%;gap:12px}header b{font-size:20px}header span{color:#a899ff}main{max-width:1050px;margin:auto;padding:28px 18px}h1{font-size:clamp(28px,5vw,42px);margin:0 0 12px}p{color:#b5b3c9;line-height:1.5}.notice{border:1px solid #6655a3;background:#20203a;padding:15px;border-radius:12px;margin:15px 0 24px}form{display:flex;gap:10px;flex-wrap:wrap}input{min-width:0;flex:1;background:#1c1d2a;color:white;border:1px solid #44445b;padding:13px;border-radius:9px;font:inherit}button,.button{border:0;border-radius:9px;background:#7861e9;color:white;font:inherit;font-weight:650;padding:13px 16px;display:inline-block;cursor:pointer}.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:15px;margin-top:24px}.item{background:#1b1c29;border:1px solid #303144;border-radius:13px;overflow:hidden;min-width:0}.art{aspect-ratio:16/10;background:linear-gradient(135deg,#29253b,#131a2e);display:grid;place-items:center;overflow:hidden;color:#a99bc6;font-size:36px;position:relative}.art img[hidden]{display:none}.art img{width:100%;height:100%;object-fit:cover;position:absolute;inset:0}.details{padding:12px}.name{font-size:14px;font-weight:650;overflow-wrap:anywhere;min-height:42px}.tag{font-size:12px;color:#b6a9ff;display:block;margin:8px 0}.item .button{font-size:13px;padding:10px;text-align:center;width:100%}.auth{max-width:440px;margin:35px auto;background:#1a1b29;border:1px solid #33344a;border-radius:16px;padding:22px}.auth form{display:grid}.auth label{font-size:14px;color:#d7d3e9}.auth input{width:100%}.nav{display:flex;justify-content:space-between;gap:10px;margin-top:25px}.error{color:#ffb6ba}footer{text-align:center;color:#9793aa;padding:25px;font-size:13px}.small{font-size:13px}@media(max-width:420px){.grid{grid-template-columns:repeat(2,minmax(0,1fr))}.details{padding:10px}header{padding:14px}}
"""
NOTICE="Database update: old website accounts are not connected to this version. Please create a new account with a new username. Your old records have not been deleted. New website accounts do not transfer old VIP access."
def page(body,user=None):
    right='<a href="/cinema/login">Login</a> &nbsp; <a href="/cinema/signup">Sign up</a>' if not user else f'<span>{esc(user)}</span> &nbsp; <form method="post" action="/cinema/logout" style="display:inline"><button type="submit">Logout</button></form>'
    return '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>JK Cinema Club</title><style>'+CSS+'</style><header><a href="/cinema"><b>JK <span>Cinema Club</span></b></a><div>'+right+'</div></header><main>'+body+'</main><footer>JK CINEMA CLUB · Authorized content only</footer></html>'
def card(row,botname,stream=False):
    ident=row["_id"]
    name=esc(row.get("name","Untitled"))
    thumb=f'<img src="/cinema/thumb/{ident}" loading="lazy" alt="" onerror="this.hidden=true">' if row.get("thumbnail_file_id") else ""
    # An unavailable image must not obscure the fallback.
    watch=f'<a class="button" href="/cinema/watch/{ident}">▶ Watch / Download</a>' if stream and mongo_stream.eligible(row.get("name"),row.get("kind"),row.get("file_size")) else ""
    return f'<article class="item"><div class="art"><span aria-hidden="true">🎞</span>{thumb}</div><div class="details"><div class="name">{name}</div><span class="tag">{"VIP" if row.get("access")=="vip" else "Free"}</span><a class="button" href="https://t.me/{esc(botname)}?start=f_{ident}" rel="noopener noreferrer">Open in Telegram</a>{watch}</div></article>'
def setup(store):
    token=store.files.name.removeprefix("files_")
    accounts=store.db["web_accounts_"+token]
    sessions=store.db["web_sessions_"+token]
    sessions.create_index("expires",expireAfterSeconds=0)
    return accounts,sessions

def register_routes(server,store,bot,base,stream=None):
    from aiohttp import web
    from datetime import datetime,timezone,timedelta
    from pymongo.errors import DuplicateKeyError
    accounts,sessions=setup(store)
    # Use distinct cookie names; old website cookies never grant access.
    sid="jk_cinema_new_session"; csrf="jk_cinema_new_csrf"
    cache=OrderedDict()
    limits=OrderedDict()
    dbslots=asyncio.Semaphore(3)
    thumbslots=asyncio.Semaphore(2)
    authslots=asyncio.Semaphore(2)
    async def db(fn,*args,**kwargs):
        try:await asyncio.wait_for(dbslots.acquire(),timeout=5)
        except TimeoutError:raise web.HTTPServiceUnavailable(text="Busy. Try again shortly.") from None
        try:return await asyncio.to_thread(fn,*args,**kwargs)
        finally:dbslots.release()
    def response(body,user=None,status=200):
        return web.Response(text=page(body,user),content_type="text/html",status=status,headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff","Referrer-Policy":"no-referrer","X-Frame-Options":"DENY"})
    async def user_of(req):
        raw=req.cookies.get(sid,"")
        if not re.fullmatch(r"[a-f0-9]{64}",raw):return None
        row=await db(sessions.find_one,{"_id":digest(raw),"expires":{"$gt":datetime.now(timezone.utc)}},{"user":1},max_time_ms=3000)
        return row.get("user") if row else None
    def cookie(res,key,value,age):
        res.set_cookie(key,value,max_age=age,httponly=True,secure=True,samesite="Lax",path="/cinema")
    def form(signup,error="",token=None):
        token=token or secrets.token_hex(32)
        mode="signup" if signup else "login"
        title="Create new account" if signup else "Login"
        alternative='<a href="/cinema/login">Already registered? Login</a>' if signup else '<a href="/cinema/signup">Create new account</a>'
        body=f'<section class="auth"><h1>{title}</h1><div class="notice">{esc(NOTICE)}</div><p class="error">{esc(error)}</p><form method="post" action="/cinema/{mode}"><input type="hidden" name="csrf" value="{token}"><label for="username">Username</label><input id="username" name="username" autocomplete="username" required minlength="3" maxlength="32" placeholder="e.g. jkfan2026"><label for="password">Password</label><input id="password" name="password" type="password" autocomplete="{"new-password" if signup else "current-password"}" required minlength="10" maxlength="128"><button>{title}</button></form><p>{alternative}</p></section>'
        res=response(body,status=400 if error else 200)
        cookie(res,csrf,token,1800)
        return res
    def permit(key,maximum=8):
        now=time.monotonic()
        while limits and next(iter(limits.values()))[0]<now-600:limits.popitem(last=False)
        start,count=limits.get(key,(now,0))
        if now-start>600:start,count=now,0
        if count>=maximum:return False
        if key not in limits and len(limits)>=2048:return False
        limits[key]=(start,count+1);limits.move_to_end(key)
        return True
    async def auth(req):
        signup=req.path.endswith("signup")
        if req.method=="GET":return form(signup)
        if req.content_length is None or req.content_length>4096:raise web.HTTPBadRequest()
        data=await req.post()
        token=req.cookies.get(csrf,"")
        supplied=data.get("csrf","")
        if not isinstance(supplied,str) or not re.fullmatch(r"[a-f0-9]{64}",token) or not hmac.compare_digest(token,supplied):raise web.HTTPForbidden()
        origin=req.headers.get("Origin")
        if origin and origin.rstrip("/")!=base.rstrip("/"):raise web.HTTPForbidden()
        name=str(data.get("username","")).strip().lower()
        password=str(data.get("password",""))
        if not USERNAME.fullmatch(name) or not 10<=len(password)<=128:return form(signup,"Use 3–32 letters/numbers/underscores and a password of 10–128 characters.")
        if not permit("user:"+name) or not permit("ip:"+str(req.remote),120) or authslots.locked():raise web.HTTPTooManyRequests(text="Too many attempts. Try again later.")
        async with authslots:
            if signup:
                salt=secrets.token_hex(16)
                ph=await asyncio.to_thread(password_hash,password,salt)
                try:await db(accounts.insert_one,{"_id":name,"salt":salt,"password_hash":ph,"created":datetime.now(timezone.utc)})
                except DuplicateKeyError:return form(signup,"Username already taken. Choose another.")
            else:
                row=await db(accounts.find_one,{"_id":name},max_time_ms=3000)
                salt=row["salt"] if row else "0"*32
                ph=await asyncio.to_thread(password_hash,password,salt)
                if not row or not hmac.compare_digest(ph,row["password_hash"]):return form(signup,"Incorrect username or password.")
        raw=secrets.token_hex(32)
        old=req.cookies.get(sid,"")
        if re.fullmatch(r"[a-f0-9]{64}",old):await db(sessions.delete_one,{"_id":digest(old)})
        await db(sessions.insert_one,{"_id":digest(raw),"user":name,"expires":datetime.now(timezone.utc)+timedelta(seconds=SESSION_AGE)})
        res=web.HTTPSeeOther("/cinema")
        cookie(res,sid,raw,SESSION_AGE)
        res.del_cookie(csrf,path="/cinema")
        return res
    async def logout(req):
        if req.headers.get("Origin","").rstrip("/")!=base.rstrip("/"):raise web.HTTPForbidden()
        raw=req.cookies.get(sid,"")
        if re.fullmatch(r"[a-f0-9]{64}",raw):await db(sessions.delete_one,{"_id":digest(raw)})
        res=web.HTTPSeeOther("/cinema/login")
        res.del_cookie(sid,path="/cinema")
        return res
    async def catalog(req):
        user,_=await account(req)
        query=req.query.get("q","").strip()[:150]
        try:p=max(1,min(1000,int(req.query.get("p","1"))))
        except ValueError:p=1
        match=mongo_filter("all",query,{},True)
        def fetch():
            return list(store.files.find(match,{"name":1,"access":1,"thumbnail_file_id":1,"kind":1,"file_size":1}).sort("_id",-1).skip((p-1)*PAGE).limit(PAGE+1).max_time_ms(3000))
        rows=await db(fetch)
        body=f'<h1>Movies &amp; series</h1><p>Explore the newly indexed catalogue.</p><form action="/cinema"><input name="q" value="{esc(query)}" placeholder="Search movies or series" aria-label="Search"><button>Search</button></form><p class="small"><a class="button" href="/cinema/vip">💎 Get VIP</a> &nbsp; <a class="button" href="/cinema/verify">🔐 Verify</a></p>'
        body+='<div class="grid">'+''.join(card(r,bot.username,bool(stream and mongo_stream.mtproto_configured())) for r in rows[:PAGE])+'</div>' if rows else '<div class="notice">No results yet. Newly indexed files will appear here automatically.</div>'
        path=lambda n:"/cinema?"+urlencode({"q":query,"p":n})
        body+='<nav class="nav">'+(f'<a class="button" href="{esc(path(p-1))}">Previous</a>' if p>1 else '<span></span>')+(f'<a class="button" href="{esc(path(p+1))}">Next</a>' if len(rows)>PAGE and p<1000 else '')+'</nav>'
        return response(body,user)
    async def thumbnail(req):
        await account(req)
        ident=req.match_info["ident"]
        if not re.fullmatch(r"[0-9]{18}",ident) or not is_mongo_id(int(ident)):raise web.HTTPNotFound()
        key=int(ident)
        now=time.monotonic()
        item=cache.get(key)
        if item and item[0]>now:
            cache.move_to_end(key)
            return web.Response(body=item[1],content_type=item[2],headers={"Cache-Control":"private,max-age=300","X-Content-Type-Options":"nosniff"})
        try:await asyncio.wait_for(thumbslots.acquire(),timeout=25)
        except TimeoutError:raise web.HTTPServiceUnavailable() from None
        try:
            row=await db(store.files.find_one,{"_id":key},{"thumbnail_file_id":1,"file_id":1},max_time_ms=3000)
            fid=row.get("thumbnail_file_id") if row else None
            if not isinstance(fid,str) or not re.fullmatch(r"[A-Za-z0-9_-]{10,1024}",fid) or fid==row.get("file_id"):raise web.HTTPNotFound()
            try:
                f=await asyncio.wait_for(bot.get_file(fid),timeout=8)
                if f.file_size is None or not 0<f.file_size<=MAX_THUMB:raise ValueError()
                data=bytes(await asyncio.wait_for(f.download_as_bytearray(),timeout=8))
                mime=image_type(data)
                if not mime:raise ValueError()
            except Exception:raise web.HTTPNotFound() from None
            cache[key]=(now+300,data,mime);cache.move_to_end(key)
            while len(cache)>24:cache.popitem(last=False)
        finally:thumbslots.release()
        return web.Response(body=data,content_type=mime,headers={"Cache-Control":"private,max-age=300","X-Content-Type-Options":"nosniff"})

    async def account(req):
        user=await user_of(req)
        if not user:raise web.HTTPSeeOther("/cinema/login")
        row=await db(accounts.find_one,{"_id":user},{"vip_expiry":1,"verified_until":1,"banned":1},max_time_ms=3000)
        if not row:raise web.HTTPUnauthorized()
        if row.get("banned"):raise web.HTTPForbidden()
        return user,row
    async def website_media(req,screen=False):
        user,row=await account(req)
        ident=req.match_info["ident"]
        if not re.fullmatch(r"[0-9]{18}",ident):raise web.HTTPNotFound()
        doc=await db(store.get_file,int(ident))
        if not doc or not mongo_stream.eligible(doc["name"],doc["kind"],doc.get("file_size")):raise web.HTTPNotFound()
        policy=await db(mf.settings,store)
        vip=row.get("vip_expiry",0)>mf.now()
        if policy.get("maintenance"):raise web.HTTPServiceUnavailable()
        reason="vip" if doc.get("access")=="vip" and not vip else ("verify" if policy.get("verify_enabled") and not vip and row.get("verified_until",0)<=mf.now() else None)
        if reason:
            if screen:raise web.HTTPSeeOther("/cinema/"+reason)
            raise web.HTTPForbidden(text="VIP or verification required.")
        return user,doc
    async def watch(req):
        if not stream or not mongo_stream.mtproto_configured():raise web.HTTPServiceUnavailable(text="Browser media not configured")
        user,doc=await website_media(req,screen=True)
        ident=doc["_id"]
        body=f'<h1>{esc(doc["name"])}</h1><video controls playsinline preload="metadata" style="width:100%;max-height:70vh;background:#000" src="/cinema/media/{ident}"></video><p><a class="button" href="/cinema/download/{ident}">Download file</a> <a class="button" href="/cinema">Back</a></p><p>Some formats require a compatible player.</p>'
        return response(body,user)
    async def stream_file(req):
        if not stream or not mongo_stream.mtproto_configured():raise web.HTTPServiceUnavailable()
        async def authorize(r):
            _,doc=await website_media(r)
            return doc["name"],doc["file_id"],doc["kind"],doc["file_size"]
        return await stream.transfer(req,authorize)
    async def vip_page(req):
        user,row=await account(req)
        active=row.get("vip_expiry",0)>mf.now()
        qr,enabled=await db(mf.website_qr,store)
        if req.method=="POST":
            if not enabled:raise web.HTTPForbidden()
            if req.headers.get("Origin","").rstrip("/")!=base.rstrip("/"):raise web.HTTPForbidden()
            if req.content_length is None or req.content_length>4096:raise web.HTTPBadRequest()
            data=await req.post()
            key=await db(mf.submit_utr,store,str(data.get("utr","")),web_user=user)
            if not key:return response("<h1>Invalid or previously submitted receipt.</h1><a href='/cinema/vip'>Back</a>",user,400)
            # Notify the owner; if delivery fails /payments still lists it.
            try:
                from telegram import InlineKeyboardMarkup,InlineKeyboardButton
                await bot.send_message(int(os.environ["ADMIN_ID"]),f"🧾 Website payment request • ₹99\nAccount: {user}\nUTR: {data['utr']}\nVerify actual funds before approval.",reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Approve",callback_data="pay:approve:"+key,style="success"),InlineKeyboardButton("Reject",callback_data="pay:reject:"+key,style="danger")]]))
            except Exception:pass
            return response("<h1>Receipt submitted</h1><p>VIP activates only after the owner checks actual payment.</p><a class='button' href='/cinema'>Back</a>",user)
        from zoneinfo import ZoneInfo
        expiry=datetime.fromtimestamp(row["vip_expiry"],ZoneInfo("Asia/Kolkata")).strftime("%d %b %Y, %I:%M %p IST") if active else ""
        body=f'<h1>💎 JK Cinema VIP</h1><div class="notice"><h2>30 days • ₹99</h2><p>{"Active until "+esc(expiry) if active else "Not active"}</p><p>Skip verification • One-time purchase</p></div>' 
        if enabled:
            body+='<h2>📲 BharatPe QR • Manual approval</h2><img style="max-width:240px;width:100%;background:white;border:8px solid white;border-radius:10px" src="/cinema/paymentqr" alt="Payment QR unavailable" onerror="this.hidden=true;this.nextElementSibling.hidden=false"><p hidden class="error">QR unavailable. Do not pay until the owner restores the correct QR.</p><p>Check the displayed recipient and exact ₹99 amount before paying. Enter the actual 12-digit UTR. Never share your UPI PIN or OTP.</p><form method="post"><input name="utr" pattern="[0-9]{12}" inputmode="numeric" minlength="12" maxlength="12" required placeholder="12-digit UTR"><button>Submit for approval</button></form>'
        else:body+='<p>Website checkout is currently unavailable. Contact support.</p>'
        receipts=await db(lambda:list(store.state.find({"_id":{"$regex":"^utr:"},"web_user":user},{"status":1,"created":1,"days":1,"price":1}).sort("created",-1).limit(5)))
        if receipts:
            body+="<h2>Payment status</h2>"+"".join(f'<div class="notice">₹{r["price"]} · {r["days"]} days · {esc(r["status"].upper())}</div>' for r in receipts)
        body+='<p><a class="button" href="https://t.me/Mr_JkDev" rel="noopener noreferrer">Payment support</a></p>'
        return response(body+"<p><a class='button' href='/cinema'>Back</a></p>",user)
    async def paymentqr(req):
        await account(req)
        fid,enabled=await db(mf.website_qr,store)
        if not enabled:raise web.HTTPNotFound()
        try:
            f=await asyncio.wait_for(bot.get_file(fid),timeout=8)
            if not f.file_size or f.file_size>MAX_THUMB:raise ValueError()
            data=bytes(await asyncio.wait_for(f.download_as_bytearray(),timeout=8))
            mime=image_type(data)
            if not mime:raise ValueError()
        except Exception:raise web.HTTPNotFound() from None
        return web.Response(body=data,content_type=mime,headers={"Cache-Control":"private,max-age=300","X-Content-Type-Options":"nosniff"})
    verify_slots=asyncio.Semaphore(2)
    async def verify_page(req):
        user,row=await account(req)
        enabled,hours=await db(mf.verification_policy,store)
        if not enabled or row.get("vip_expiry",0)>mf.now() or row.get("verified_until",0)>mf.now():
            return response("<h1>✅ Access active</h1><a class='button' href='/cinema'>Continue</a>",user)
        if req.method=="GET":
            return response(f'<h1>🔐 Verification</h1><p>Free access for {hours} hours. Complete the verification to continue. Never install unknown apps or enter passwords or OTPs.</p><form method="post"><button>Verify now</button></form><p><a href="/cinema/vip">Get VIP</a></p>',user)
        if req.headers.get("Origin","").rstrip("/")!=base.rstrip("/"):raise web.HTTPForbidden()
        api=os.getenv("SOFTURL_API","").strip()
        if not api or verify_slots.locked():raise web.HTTPServiceUnavailable()
        token=secrets.token_urlsafe(24)
        import aiohttp
        from urllib.parse import urlparse
        async with verify_slots:
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as client:
                    async with client.get("https://softurl.in/api",params={"api":api,"url":base+"/cinema/verifyreturn/"+token},allow_redirects=False) as r:
                        if r.status!=200:raise ValueError()
                        data=await r.json(content_type=None)
                link=data.get("shortenedUrl","")
                parsed=urlparse(link)
                if str(data.get("status","")).lower()!="success" or parsed.scheme!="https" or parsed.netloc.lower() not in ("softurl.in","www.softurl.in") or not parsed.path.strip("/"):raise ValueError()
                await db(accounts.update_one,{"_id":user},{"$set":{"verification":{"digest":digest(token),"expiry":mf.now()+1800}}})
            except Exception:raise web.HTTPServiceUnavailable(text="Verification unavailable. Retry shortly.") from None
        raise web.HTTPSeeOther(link)
    async def verify_return(req):
        user,_=await account(req)
        token=req.match_info["token"]
        if not re.fullmatch(r"[A-Za-z0-9_-]{32}",token):raise web.HTTPNotFound()
        enabled,hours=await db(mf.verification_policy,store)
        if enabled:
            result=await db(accounts.update_one,{"_id":user,"verification.digest":digest(token),"verification.expiry":{"$gt":mf.now()}},{"$max":{"verified_until":mf.now()+hours*3600},"$unset":{"verification":""}})
            if not result.modified_count:raise web.HTTPForbidden(text="Verification expired.")
        return response("<h1>✅ Verification complete</h1><a class='button' href='/cinema'>Continue</a>",user)
    server.router.add_get("/cinema/watch/{ident}",watch)
    server.router.add_get("/cinema/media/{ident}",stream_file)
    server.router.add_get("/cinema/download/{ident}",stream_file)
    server.router.add_get("/cinema/vip",vip_page)
    server.router.add_post("/cinema/vip",vip_page)
    server.router.add_get("/cinema/paymentqr",paymentqr)
    server.router.add_get("/cinema/verify",verify_page)
    server.router.add_post("/cinema/verify",verify_page)
    server.router.add_get("/cinema/verifyreturn/{token}",verify_return)
    server.router.add_get("/cinema",catalog)
    server.router.add_get("/cinema/",catalog)
    for path in ("/cinema/login","/cinema/signup"):
        server.router.add_get(path,auth);server.router.add_post(path,auth)
    server.router.add_post("/cinema/logout",logout)
    server.router.add_get("/cinema/thumb/{ident}",thumbnail)
    from mongo_owner import register
    register(server,store,base,response,db)
