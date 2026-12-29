"""Separate, passcode-protected owner portal for the Mongo cinema website."""
import asyncio
import hashlib
import hmac
import os
import re
import secrets
from datetime import datetime,timezone,timedelta
from html import escape
from urllib.parse import urlsplit, urlencode
from zoneinfo import ZoneInfo
import mongo_features as mf

COOKIE="jk_cinema_owner_home"
OLD_COOKIE="jk_cinema_owner"
OWNER_ID="owner:private-profile"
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
def owner_entitlement(store):
    return store.state.find_one({"_id":OWNER_ID},{"vip_expiry":1,"verified_until":1},max_time_ms=3000) or {}

def grant_owner_vip(store,days):
    if type(days) is not int or not 1<=days<=3650:raise ValueError("Invalid days")
    return store.state.update_one({"_id":OWNER_ID},[{"$set":{"vip_expiry":{"$add":[{"$max":[{"$ifNull":["$vip_expiry",0]},mf.now()]},days*86400]}}}],upsert=True)

def remove_owner_vip(store):
    return store.state.update_one({"_id":OWNER_ID},{"$set":{"vip_expiry":0}},upsert=True)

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
async def owner_session(req,store,db):
    raw=req.cookies.get(COOKIE,"")
    if not re.fullmatch(r"[a-f0-9]{64}",raw):return None
    row=await db(store.state.find_one,{"_id":"ownersession:"+mf.digest(raw),"expire_at":{"$gt":datetime.now(timezone.utc)}},max_time_ms=3000)
    if not row:return None
    credential=await db(store.state.find_one,{"_id":CREDENTIAL,"version":row["version"]},{"_id":1},max_time_ms=3000)
    return row if credential else None

def register(server,store,base,response,db,bot=None):
    from aiohttp import web
    accounts=web_account_collection(store)
    authslot=asyncio.Semaphore(1)
    def login_page(message="",status=200):
        token=secrets.token_hex(32)
        res=response(f'<section class="login-panel cinema-entry"><header class="cinema-entry-banner"><span class="brand-mark">JK</span><div class="cinema-entry-name">JK CINEMA CLUB</div></header><div class="cinema-entry-body"><p class="eyebrow">PRIVATE OWNER</p><h1>Owner <em>Login.</em></h1><p>Enter your private 8-digit owner passcode.</p><form id="auth" method="post" action="/cinema/owner/login"><input type="hidden" name="csrf" value="{token}"><label>Owner passcode<input type="password" inputmode="numeric" autocomplete="current-password" name="code" pattern="[0-9]{{8}}" minlength="8" maxlength="8" placeholder="8-digit owner passcode" required></label><button class="primary">OWNER LOGIN →</button></form><p class="error" role="status">{escape(message)}</p><a class="secondary auth-switch" href="/cinema/login">← MEMBER LOGIN</a></div></section>',status=status)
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
            res=web.HTTPSeeOther("/cinema")
            res.set_cookie(COOKIE,raw,secure=True,httponly=True,samesite="Lax",path="/cinema",max_age=14400)
            res.del_cookie(OLD_COOKIE,path="/cinema/owner")
            res.del_cookie(LOGIN_CSRF,path="/cinema/owner")
            return res
    def owner_url(**args):
        return "/cinema/owner"+("?" + escape(urlencode(args),quote=True) if args else "")
    def date(value):
        return datetime.fromtimestamp(value,ZoneInfo("Asia/Kolkata")).strftime("%d %b %Y, %I:%M %p IST") if value else "—"
    async def aggregate_value(collection,pipeline,key):
        rows=await db(lambda:list(collection.aggregate(pipeline,maxTimeMS=4000)))
        return rows[0].get(key,0) if rows else 0
    async def dashboard(req):
        state=await owner_session(req,store,db)
        if not state:raise web.HTTPSeeOther("/cinema/owner/login")
        csrf=state["csrf"]
        view=req.query.get("view","overview")
        if view not in ("overview","members","payments","support"):view="overview"
        selected=req.query.get("member","")
        if not re.fullmatch(r"[a-z0-9_]{3,32}",selected):selected=""
        payment_status=req.query.get("status","pending")
        if payment_status not in ("pending","approved","rejected"):payment_status="pending"
        q=req.query.get("q","").strip().lower()[:32]
        try:p=max(1,min(10000,int(req.query.get("p",1))))
        except ValueError:p=1
        if req.method=="POST":
            if not check_origin(req,base) or req.content_length is None or req.content_length>4096:raise web.HTTPForbidden()
            data=await req.post()
            if not hmac.compare_digest(str(data.get("csrf","")),csrf):raise web.HTTPForbidden()
            action=str(data.get("action",""));name=str(data.get("name",""));receipt=str(data.get("receipt",""))
            target="/cinema/owner"
            if action in ("approve","reject") and re.fullmatch(r"utr:[a-f0-9]{24}",receipt):
                if action=="approve" and data.get("verified")!="yes":raise web.HTTPBadRequest(text="Verify actual received funds and UTR before approval.")
                ok=await db(mf.approve_utr if action=="approve" else mf.reject_utr,store,receipt,True)
                if ok and bot:await mf.event_log(bot,"💎 WEBSITE VIP • #Premium\nReceipt: "+receipt[-8:]+"\nOwner action: "+action+"\n"+mf.log_stamp())
                target+="?view=payments&result="+("saved" if ok else "unavailable")
            elif action=="vip" and re.fullmatch(r"[a-z0-9_]{3,32}",name):
                try:days=int(data.get("days",0))
                except ValueError:raise web.HTTPBadRequest() from None
                if not 1<=days<=3650:raise web.HTTPBadRequest()
                await db(grant_web,store,name,days)
                target+="?"+urlencode({"view":"members","member":name})
            elif action in ("remove","ban","unban") and re.fullmatch(r"[a-z0-9_]{3,32}",name):
                changes={"vip_expiry":0} if action=="remove" else {"banned":action=="ban"}
                await db(accounts.update_one,{"_id":name},{"$set":changes})
                target+="?"+urlencode({"view":"members","member":name})
            elif action in ("owner_vip_add","owner_vip_remove"):
                if action=="owner_vip_add":
                    try:days=int(data.get("days",0))
                    except (ValueError,TypeError):raise web.HTTPBadRequest() from None
                    if not 1<=days<=3650:raise web.HTTPBadRequest()
                    await db(grant_owner_vip,store,days)
                else:await db(remove_owner_vip,store)
                target+="#my-vip"
            elif action in ("webfree_on","webfree_off"):
                await db(mf.set_pref,store,{"web_free_mode":action=="webfree_on"})
            elif action=="reply" and re.fullmatch(r"[a-z0-9_]{3,32}",name):
                message=str(data.get("message","")).strip()
                if not 1<=len(message)<=1500:raise web.HTTPBadRequest()
                result=await db(store.state.update_one,{"_id":"websupport:"+name},{"$push":{"messages":{"$each":[{"from_owner":True,"message":message,"created":mf.now()}],"$slice":-100}},"$set":{"updated":mf.now(),"unread":False}})
                if not result.matched_count:raise web.HTTPNotFound()
                target+="?"+urlencode({"view":"support","member":name})
            elif action=="logout":
                await db(store.state.delete_one,{"_id":state["_id"]})
                res=web.HTTPSeeOther("/cinema/owner/login")
                res.del_cookie(COOKIE,path="/cinema");res.del_cookie(OLD_COOKIE,path="/cinema/owner");return res
            else:raise web.HTTPBadRequest()
            raise web.HTTPSeeOther(target)
        def form(action,fields,label,kind="secondary"):
            return f'<form method="post" class="owner-action"><input type="hidden" name="csrf" value="{csrf}"><input type="hidden" name="action" value="{action}">{fields}<button class="{kind}">{label}</button></form>'
        def link(label,kind="secondary",**args):
            return f'<a class="{kind}" href="{owner_url(**args)}">{label}</a>'
        def grid(values):
            return '<div class="owner-grid">'+''.join(f'<div><strong>{escape(str(value))}</strong><small>{escape(label)}</small></div>' for label,value in values)+'</div>'
        def number(value):
            return f"{value:,}" if isinstance(value,int) else str(value)
        async def metric(fn,*args,**kwargs):
            try:return number(await db(fn,*args,**kwargs))
            except Exception:return "Unavailable"
        def nav(more,**args):
            return '<div class="nav">'+(link("← Previous",p=p-1,**args) if p>1 else "")+(link("Next →",p=p+1,**args) if more else "")+'</div>'
        out='<a class="secondary" href="/cinema/profile">← BACK TO PROFILE</a><section class="owner-shell"><div class="owner-heading"><div><p class="eyebrow">◆ OWNER</p><h1>Private owner</h1></div>'+form("logout","","LOG OUT")+'</div><nav class="owner-nav">'+link("OVERVIEW","primary" if view=="overview" else "secondary")+link("◆ MANAGE MEMBERS","primary" if view=="members" else "secondary",view="members")+link("₹ PAYMENT APPROVALS","primary" if view=="payments" else "secondary",view="payments")+link("LIVE CHAT INBOX","primary" if view=="support" else "secondary",view="support")+'</nav>'
        if view=="overview":
            policy=await db(mf.settings,store)
            free=bool(policy.get("web_free_mode",False));now=mf.now()
            out+='<div class="notice"><strong>Website access · '+("FREE" if free else "VIP / verification")+'</strong>'+form("webfree_off" if free else "webfree_on","","RESTORE VIP RULES" if free else "ENABLE FREE ACCESS")+'</div>'
            own=await db(owner_entitlement,store)
            expiry=own.get("vip_expiry",0)
            active=expiry>now
            out+='<section class="notice" id="my-vip"><h2>My website VIP</h2><p>'+("VIP active until "+date(expiry) if active else "No active VIP")+'</p><p class="note">Owner administration is independent of VIP. Grant your own VIP explicitly to skip verification and access VIP files.</p>'+form("owner_vip_add",'<label>VIP days <input name="days" type="number" min="1" max="3650" value="30" required></label>',"ADD MY VIP","primary")+(form("owner_vip_remove","","REMOVE MY VIP") if active else "")+'</section>'
            scope={"_id":{"$regex":"^utr:"},**mf.receipt_scope(True)}
            registered=await metric(accounts.estimated_document_count)
            vip=await metric(accounts.count_documents,{"vip_expiry":{"$gt":now},"banned":{"$ne":True}},maxTimeMS=5000)
            pending=await metric(store.state.count_documents,{**scope,"status":"pending"},maxTimeMS=5000)
            approved=await metric(store.state.count_documents,{**scope,"status":"approved"},maxTimeMS=5000)
            try:amount="₹"+number(await aggregate_value(store.state,[{"$match":{**scope,"status":"approved"}},{"$group":{"_id":None,"total":{"$sum":"$price"}}}],"total"))
            except Exception:amount="Unavailable"
            sessions=store.db["web_sessions_"+store.files.name.removeprefix("files_")]
            async def session_count(extra):
                try:return number(await aggregate_value(sessions,[{"$match":{"expires":{"$gt":datetime.now(timezone.utc)},**extra}},{"$group":{"_id":"$user"}},{"$count":"total"}],"total"))
                except Exception:return "Unavailable"
            signed=await session_count({})
            online=await session_count({"last_seen":{"$gt":now-300}})
            try:
                history=await db(lambda:list(accounts.aggregate([{"$group":{"_id":None,"downloads":{"$sum":{"$size":{"$ifNull":["$download_history",[]]}}},"watched":{"$sum":{"$size":{"$ifNull":["$watch_history",[]]}}}}}],maxTimeMS=4000)))
                downloads=number(history[0]["downloads"] if history else 0);watched=number(history[0]["watched"] if history else 0)
            except Exception:downloads=watched="Unavailable"
            verified=await metric(accounts.count_documents,{"verified_until":{"$gt":now}},maxTimeMS=5000)
            latest=await db(lambda:list(accounts.find({"verified_until":{"$gt":now}},{"_id":1,"verified_until":1,"verified_at":1}).sort("verified_at",-1).limit(1).max_time_ms(3000)))
            last=(escape(str(latest[0]["_id"]))+" · valid until "+date(latest[0]["verified_until"])) if latest else "No active verified members"
            out+='<section class="live-verification"><div class="verification-head"><h3>🔐 Live verification</h3><span class="verification-badge">● '+("ON" if policy.get("verify_enabled") else "OFF")+'</span></div>'+grid([("Verified access active",verified)])+'<p class="note">'+last+'</p>'+link("↻ REFRESH")+'</section>'
            out+=grid([("Registered",registered),("Signed in",signed),("Active 5 min",online),("Active VIP",vip),("Pending payments",pending),("Approved payments",approved),("Approved amount",amount),("Recent download titles",downloads),("Recent watched titles",watched),("Catalogue files",await metric(store.files.estimated_document_count))])
            out+='<p class="note">Website-only statistics. Watch/download history is limited to the last 30 distinct titles per member, not completed transfers. Activity tracking begins with this update.</p>'
        elif view=="members":
            out+='<h2>Manage members</h2><form class="member-search" method="get"><input type="hidden" name="view" value="members"><input name="q" placeholder="Search username" value="'+escape(q,quote=True)+'"><button>SEARCH</button></form>'
            if selected:
                r=await db(accounts.find_one,{"_id":selected},{"_id":1,"vip_expiry":1,"banned":1,"verified_until":1},max_time_ms=3000)
                if r:
                    fields=f'<input type="hidden" name="name" value="{escape(selected,quote=True)}">'
                    expiry=r.get("vip_expiry",0)
                    out+=f'<section class="member-row"><h3>{escape(selected)}</h3><p>VIP expiry: {date(expiry)} · {"Banned" if r.get("banned") else "Active account"}</p><p>Verification until: {date(r.get("verified_until",0))}</p>'+form("vip",fields+'<label>VIP days <input name="days" type="number" min="1" max="3650" value="30" required></label>',"GRANT VIP","primary")+form("remove",fields,"REMOVE VIP")+form("unban" if r.get("banned") else "ban",fields,"UNBAN" if r.get("banned") else "BAN")+'</section>'
            query={"_id":{"$regex":re.escape(q)}} if q else {}
            rows=await db(lambda:list(accounts.find(query,{"_id":1,"vip_expiry":1,"banned":1}).sort("_id",1).skip((p-1)*30).limit(31).max_time_ms(5000)))
            out+='<div class="member-list">'
            for r in rows[:30]:
                name=str(r["_id"]);expiry=r.get("vip_expiry",0);label="BANNED" if r.get("banned") else "VIP · "+date(expiry) if expiry>mf.now() else "FREE"
                out+=f'<div class="member-row"><div class="member-row-top"><div><strong>{escape(name)}</strong><small>{escape(label)}</small></div>'+link("MANAGE",view="members",member=name,q=q,p=p)+'</div></div>'
            if not rows:out+='<p>No matching website members.</p>'
            out+='</div>'+nav(len(rows)>30,view="members",q=q)
        elif view=="payments":
            out+='<h2>Payment approvals</h2><div class="payment-tabs">'+''.join(link(label,"primary" if status==payment_status else "secondary",view="payments",status=status) for status,label in (("pending","Pending"),("approved","Approved"),("rejected","Rejected")))+'</div>'+link("↻ REFRESH",view="payments",status=payment_status,p=p)
            result=req.query.get("result")
            if result in ("saved","unavailable"):out+='<p class="notice">'+("Payment decision saved." if result=="saved" else "Receipt already processed or unavailable.")+'</p>'
            if payment_status=="pending":out+='<p class="note">Verify that you received the exact BharatPe amount and UTR before approval. A submitted UTR alone is not proof of payment.</p>'
            rows=await db(lambda:list(store.state.find({"_id":{"$regex":"^utr:"},"status":payment_status,**mf.receipt_scope(True)}).sort("created",-1).skip((p-1)*30).limit(31).max_time_ms(5000)))
            for r in rows[:30]:
                key=escape(r["_id"],quote=True);fields=f'<input type="hidden" name="receipt" value="{key}">'
                out+=f'<article class="member-row"><div class="member-row-top"><strong>{escape(str(r.get("web_user","")))}</strong><span class="member-link">{payment_status.upper()}</span></div><h3>₹{r["price"]} · {r["days"]} days</h3><p>UTR: {escape(str(r["utr"]))}</p>'
                if payment_status=="pending":out+=form("approve",fields+'<label class="owner-check"><input type="checkbox" name="verified" value="yes" required> Payment received and verified</label>',"✓ APPROVE","primary")+form("reject",fields,"✕ REJECT")
                out+='</article>'
            if not rows:out+='<p>No '+payment_status+' website payments.</p>'
            out+=nav(len(rows)>30,view="payments",status=payment_status)
        else:
            out+='<h2>Live chat inbox</h2>'+link("↻ REFRESH",view="support",member=selected,p=p)
            if selected:
                thread=await db(store.state.find_one,{"_id":"websupport:"+selected},max_time_ms=3000)
                if thread:
                    out+=f'<h3>{escape(selected)}</h3><div class="support-messages">'
                    for item in thread.get("messages",[])[-100:]:
                        out+='<div class="support-bubble'+(" mine" if item.get("from_owner") else "")+'"><small>'+("Owner" if item.get("from_owner") else "Member")+' · '+date(item.get("created",0))+'</small><p>'+escape(str(item.get("message","")))+'</p></div>'
                    out+='</div>'+form("reply",f'<input type="hidden" name="name" value="{escape(selected,quote=True)}"><textarea name="message" maxlength="1500" rows="3" required placeholder="Reply to member"></textarea>',"SEND →","primary")
            threads=await db(lambda:list(store.state.find({"_id":{"$regex":"^websupport:"}},{"_id":1,"updated":1,"unread":1}).sort("updated",-1).skip((p-1)*30).limit(31).max_time_ms(5000)))
            for thread in threads[:30]:
                name=thread["_id"].removeprefix("websupport:")
                out+=f'<article class="member-row"><strong>{escape(name)}</strong> · '+("New message" if thread.get("unread") else "Replied")+link("OPEN CHAT",view="support",member=name)+'</article>'
            if not threads:out+='<p>No website chats yet.</p>'
            out+=nav(len(threads)>30,view="support")
        return response(out+'</section>',owner=True)
    server.router.add_get("/cinema/owner/login",login)
    server.router.add_post("/cinema/owner/login",login)
    server.router.add_get("/cinema/owner",dashboard)
    server.router.add_post("/cinema/owner",dashboard)
