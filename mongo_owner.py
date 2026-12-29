"""Separate, passcode-protected owner portal for the Mongo cinema website."""
import asyncio
import hashlib
import hmac
import os
import re
import secrets
from datetime import datetime,timezone,timedelta
from html import escape
from urllib.parse import urlsplit
import mongo_features as mf

COOKIE="jk_cinema_owner"
CREDENTIAL="owner:credential"
LOGIN_CSRF="jk_owner_login_csrf"
def hash_code(value,salt):
    return hashlib.scrypt(value.encode(),salt=bytes.fromhex(salt),n=16384,r=8,p=1,dklen=32).hex()
def set_code(store,code):
    if not re.fullmatch(r"[0-9]{8}",code):raise ValueError("Use an 8-digit passcode")
    salt=secrets.token_hex(16)
    store.state.replace_one({"_id":CREDENTIAL},{"_id":CREDENTIAL,"salt":salt,"hash":hash_code(code,salt),"version":secrets.token_hex(16)},upsert=True)
def web_account_collection(store):
    return store.db["web_accounts_"+store.files.name.removeprefix("files_")]
def grant_web(store,name,days):
    if not 1<=days<=3650:raise ValueError("Invalid days")
    return bool(web_account_collection(store).update_one({"_id":name},[{"$set":{"vip_expiry":{"$add":[{"$max":[{"$ifNull":["$vip_expiry",0]},mf.now()]},days*86400]}}}]).matched_count)
def check_origin(req,base):
    # Mobile webviews may omit Origin or send null. Both POST routes still require
    # an unpredictable CSRF token, and explicit cross-origin requests are denied.
    if req.headers.get("Sec-Fetch-Site")=="cross-site":return False
    origin=req.headers.get("Origin")
    if not origin or origin=="null":return True
    try:
        supplied=urlsplit(origin)
        configured=[base,os.getenv("KOYEB_PUBLIC_DOMAIN","")]
        allowed=set()
        for value in configured:
            if not value:continue
            parsed=urlsplit(value if "://" in value else "https://"+value)
            if parsed.scheme=="https" and parsed.netloc:allowed.add((parsed.scheme,parsed.netloc))
        return (supplied.scheme,supplied.netloc) in allowed and supplied.path in ("","/") and not supplied.query and not supplied.fragment
    except ValueError:return False
def login_csrf_valid(req,form):
    token=req.cookies.get(LOGIN_CSRF,"")
    supplied=form.get("csrf","")
    return bool(isinstance(supplied,str) and re.fullmatch(r"[a-f0-9]{64}",token) and hmac.compare_digest(token,supplied))
def register(server,store,base,response,db,bot=None):
    from aiohttp import web
    accounts=web_account_collection(store)
    authslot=asyncio.Semaphore(1)
    async def session(req):
        raw=req.cookies.get(COOKIE,"")
        if not re.fullmatch(r"[a-f0-9]{64}",raw):return None
        row=await db(store.state.find_one,{"_id":"ownersession:"+mf.digest(raw),"expire_at":{"$gt":datetime.now(timezone.utc)}},max_time_ms=3000)
        if not row:return None
        credential=await db(store.state.find_one,{"_id":CREDENTIAL,"version":row["version"]},{"_id":1},max_time_ms=3000)
        return row if credential else None
    def login_page(message="",status=200):
        token=secrets.token_hex(32)
        res=response(f'<div class="auth"><h1>🔒 Private owner login</h1><p>{escape(message)}</p><form method="post" action="/cinema/owner/login"><input type="hidden" name="csrf" value="{token}"><input type="password" inputmode="numeric" name="code" pattern="[0-9]{{8}}" minlength="8" maxlength="8" placeholder="8-digit owner passcode" required><button>Login</button></form><p>Configure or rotate the owner passcode privately in the bot.</p></div>',status=status)
        res.set_cookie(LOGIN_CSRF,token,secure=True,httponly=True,samesite="Strict",path="/cinema/owner",max_age=1800)
        return res
    async def login(req):
        if req.method=="GET":return login_page()
        if not check_origin(req,base) or req.content_length is None or req.content_length>2048:return login_page("Login request blocked. Open the owner page directly and try again.",403)
        form=await req.post()
        if not login_csrf_valid(req,form):return login_page("Login form expired or cookies disabled. Please try again.",403)
        if authslot.locked():raise web.HTTPTooManyRequests()
        from pymongo import ReturnDocument
        async with authslot:
            bucket=mf.now()//600
            attempts=await db(store.state.find_one_and_update,{"_id":"ownerattempt:"+str(bucket)},{"$inc":{"count":1},"$setOnInsert":{"expire_at":datetime.now(timezone.utc)+timedelta(minutes=20)}},upsert=True,return_document=ReturnDocument.AFTER)
            if attempts["count"]>8:raise web.HTTPTooManyRequests(text="Try again in 10 minutes.")
            code=str(form.get("code",""))
            cred=await db(store.state.find_one,{"_id":CREDENTIAL},max_time_ms=3000)
            if not cred or not re.fullmatch(r"[0-9]{8}",code):
                return login_page("Passcode unavailable or invalid.")
            value=await asyncio.to_thread(hash_code,code,cred["salt"])
            if not hmac.compare_digest(value,cred["hash"]):return login_page("Invalid passcode.")
            raw=secrets.token_hex(32)
            await db(store.state.insert_one,{"_id":"ownersession:"+mf.digest(raw),"version":cred["version"],"csrf":secrets.token_hex(32),"expire_at":datetime.now(timezone.utc)+timedelta(hours=4)})
            res=web.HTTPSeeOther("/cinema/owner")
            res.set_cookie(COOKIE,raw,secure=True,httponly=True,samesite="Strict",path="/cinema/owner",max_age=14400)
            res.del_cookie(LOGIN_CSRF,path="/cinema/owner")
            return res
    async def dashboard(req):
        state=await session(req)
        if not state:raise web.HTTPSeeOther("/cinema/owner/login")
        csrf=state["csrf"]
        if req.method=="POST":
            if not check_origin(req,base) or req.content_length is None or req.content_length>4096:raise web.HTTPForbidden()
            data=await req.post()
            if not hmac.compare_digest(str(data.get("csrf","")),csrf):raise web.HTTPForbidden()
            action=str(data.get("action",""));name=str(data.get("name",""));receipt=str(data.get("receipt",""))
            if action in ("approve","reject") and re.fullmatch(r"utr:[a-f0-9]{24}",receipt):
                ok=await db(mf.approve_utr if action=="approve" else mf.reject_utr,store,receipt,True)
                if ok and bot:await mf.event_log(bot,"💎 WEBSITE VIP • #Premium\nReceipt: "+receipt[-8:]+"\nOwner action: "+action+"\n"+mf.log_stamp())
            elif action=="vip" and re.fullmatch(r"[a-z0-9_]{3,32}",name):
                try:days=int(data.get("days",0))
                except ValueError:raise web.HTTPBadRequest() from None
                if not 1<=days<=3650:raise web.HTTPBadRequest()
                await db(grant_web,store,name,days)
            elif action in ("remove","ban","unban") and re.fullmatch(r"[a-z0-9_]{3,32}",name):
                changes={"vip_expiry":0} if action=="remove" else {"banned":action=="ban"}
                await db(accounts.update_one,{"_id":name},{"$set":changes})
            elif action in ("webfree_on","webfree_off"):
                await db(mf.set_pref,store,{"web_free_mode":action=="webfree_on"})
            elif action=="logout":
                await db(store.state.delete_one,{"_id":state["_id"]})
                res=web.HTTPSeeOther("/cinema/owner/login")
                res.del_cookie(COOKIE,path="/cinema/owner");return res
            else:raise web.HTTPBadRequest()
            raise web.HTTPSeeOther("/cinema/owner")
        q=req.query.get("q","").strip().lower()[:32]
        query={"_id":{"$regex":re.escape(q)}} if q else {}
        try:p=max(1,min(10000,int(req.query.get("p",1))))
        except ValueError:p=1
        files=await db(store.files.estimated_document_count)
        count=await db(accounts.estimated_document_count)
        premium=await db(accounts.count_documents,{"vip_expiry":{"$gt":mf.now()}},maxTimeMS=5000)
        policy=await db(mf.settings,store)
        pending=await db(lambda:list(store.state.find({"_id":{"$regex":"^utr:"},"status":"pending",**mf.receipt_scope(True)}).sort("created",-1).limit(20)))
        rows=await db(lambda:list(accounts.find(query,{"_id":1,"vip_expiry":1,"banned":1}).sort("_id",1).skip((p-1)*30).limit(31).max_time_ms(5000)))
        def form(action,fields,label):
            return f'<form method="post" style="display:inline-flex;gap:6px"><input type="hidden" name="csrf" value="{csrf}"><input type="hidden" name="action" value="{action}">{fields}<button>{label}</button></form>'
        out=f'<h1>👑 Owner control panel</h1><div class="grid"><div class="details item"><h2>{files:,}</h2>Indexed files</div><div class="details item"><h2>{count:,}</h2>Website members</div><div class="details item"><h2>{premium:,}</h2>Active VIP</div></div><h2>Payment approvals</h2><p>Confirm actual funds and recipient before approving each receipt.</p>'
        free=bool(policy.get("web_free_mode",False))
        out+='<h2>Website access</h2><div class="notice">'+("FREE mode — purchase not required" if free else "VIP / verification rules active")+'<br>'+form("webfree_off" if free else "webfree_on","","Restore VIP rules" if free else "Enable free access")+'</div>'
        for r in pending:
            key=escape(r["_id"],quote=True)
            fields=f'<input type="hidden" name="receipt" value="{key}">'
            out+=f'<div class="notice">{escape(str(r.get("web_user",r.get("uid"))))} · ₹{r["price"]} · {r["days"]} days · UTR: {escape(r["utr"])}<br>'+form("approve",fields,"Approve")+form("reject",fields,"Reject")+'</div>'
        if not pending:out+='<p>No pending receipts.</p>'
        out+='<h2>Website members</h2><form method="get"><input name="q" placeholder="Search username" value="'+escape(q,quote=True)+'"><button>Search</button></form>'
        for r in rows[:30]:
            name=escape(r["_id"],quote=True);fields=f'<input type="hidden" name="name" value="{name}">'
            expiry=r.get("vip_expiry",0)
            status="Banned" if r.get("banned") else ("VIP until "+datetime.fromtimestamp(expiry,timezone.utc).strftime("%d %b %Y %H:%M UTC") if expiry>mf.now() else "Free")
            out+=f'<div class="notice"><b>{name}</b> · {status}<br>'+form("vip",fields+'<input name="days" type="number" min="1" max="3650" value="30" required style="width:80px">',"Grant VIP")+form("remove",fields,"Remove VIP")+form("unban" if r.get("banned") else "ban",fields,"Unban" if r.get("banned") else "Ban")+"</div>"
        from urllib.parse import urlencode
        if p>1:out+=f'<p><a href="/cinema/owner?{escape(urlencode({"q":q,"p":p-1}),quote=True)}">Previous</a></p>'
        if len(rows)>30:out+=f'<p><a href="/cinema/owner?{escape(urlencode({"q":q,"p":p+1}),quote=True)}">Next</a></p>'
        out+=form("logout","","Logout")
        return response(out)
    server.router.add_get("/cinema/owner/login",login)
    server.router.add_post("/cinema/owner/login",login)
    server.router.add_get("/cinema/owner",dashboard)
    server.router.add_post("/cinema/owner",dashboard)
