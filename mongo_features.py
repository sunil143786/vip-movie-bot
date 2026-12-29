"""MongoDB membership, verification, payment, and member tools."""
import asyncio
import hashlib
import logging
import os
import re
import secrets
import time
from datetime import datetime,timezone,timedelta
from urllib.parse import urlparse

def digest(s):return hashlib.sha256(s.encode()).hexdigest()
def now():return int(time.time())
def owner(uid):return uid==int(os.environ["ADMIN_ID"])
async def db(fn,*args,**kwargs):return await asyncio.to_thread(fn,*args,**kwargs)
def settings(store):
    return store.state.find_one({"_id":"settings"},max_time_ms=3000) or {}
def verification_policy(store):
    s=settings(store)
    return bool(s.get("verify_enabled",False)),max(1,min(168,int(s.get("verify_hours",12))))
def active(store,uid):
    return owner(uid) or store.active_vip(uid)
def verified(store,uid):
    return bool(store.users.find_one({"_id":uid,"verified_until":{"$gt":now()}},max_time_ms=3000))
def fsub_environment():
    """Deployment-managed channel stays independent of manually saved channels."""
    raw=os.getenv("AUTH_CHANNEL","").strip() or os.getenv("AUTH_CHANNEL_ID","").strip()
    link=os.getenv("AUTH_CHANNEL_LINK","").strip()
    if not raw:return None,None,("AUTH_CHANNEL is missing" if link else None)
    if not re.fullmatch(r"-[0-9]{1,16}",raw) or int(raw)>=0:
        return None,None,"AUTH_CHANNEL must be a negative numeric chat ID"
    if link and not valid_fsub_link(link):
        return int(raw),None,"AUTH_CHANNEL_LINK is invalid"
    return int(raw),link or None,None

def valid_fsub_link(link):
    return bool(isinstance(link,str) and re.fullmatch(r"https://t\.me/(?:\+[A-Za-z0-9_-]+|joinchat/[A-Za-z0-9_-]+|[A-Za-z][A-Za-z0-9_]{3,31})/?",link))

def fsub_channels(policy):
    env,_,_=fsub_environment()
    manual=[cid for cid in policy.get("fsub",[]) if type(cid) is int and cid<0][:5]
    return list(dict.fromkeys(([env] if env is not None else [])+manual))

def fsub_link(policy,cid):
    env,link,_=fsub_environment()
    if cid==env and link:return link
    links=policy.get("fsub_links") or {}
    value=links.get(str(cid))
    return value if valid_fsub_link(value) else None

async def resolve_fsub(bot,cid,link=None):
    chat=await bot.get_chat(cid)
    if chat.type not in ("channel","supergroup","group"):raise ValueError("Use a channel or group ID.")
    member=await bot.get_chat_member(cid,bot.id)
    if member.status not in ("administrator","creator"):raise ValueError("Make the bot an admin in this channel.")
    if link and not valid_fsub_link(link):raise ValueError("Use a valid https://t.me/ invite link.")
    username=getattr(chat,"username",None)
    if link and username and not ("/+" in link or "/joinchat/" in link) and link.rstrip("/").split("/")[-1].casefold()!=username.casefold():
        raise ValueError("Public invite link does not match the channel.")
    if not link:
        link="https://t.me/"+username if username else getattr(chat,"invite_link",None)
        if not link and (member.status=="creator" or getattr(member,"can_invite_users",False)):
            link=(await bot.create_chat_invite_link(cid,name="JK Force Subscribe")).invite_link
    if not valid_fsub_link(link):raise ValueError("Set a matching channel invite link, or grant bot invite permission.")
    return link

async def access_reason(store,bot,uid,doc=None):
    policy=await db(settings,store)
    if not owner(uid):
        if policy.get("maintenance"):return "maintenance"
        if await db(store.users.find_one,{"_id":uid,"banned":True}):return "banned"
        if policy.get("fsub_enabled",True):
            env,_,issue=fsub_environment()
            if issue and env is None:return "join_config"
        for cid in (fsub_channels(policy) if policy.get("fsub_enabled",True) else []):
            try:
                member=await bot.get_chat_member(cid,uid)
                if member.status=="left":
                    # A real Telegram join request satisfies the configured bot gate,
                    # without approving it or granting membership in the channel.
                    pending=await db(store.state.find_one,{"_id":fsub_request_key(cid,uid),"channel":cid,"uid":uid},{"_id":1})
                    if pending and pending.get("_id")==fsub_request_key(cid,uid):continue
                if member.status not in ("member","administrator","creator") and not (member.status=="restricted" and member.is_member):return "join"
            except Exception:return "join_config"
    premium=await db(active,store,uid)
    if doc and doc.get("access")=="vip" and not premium:return "vip"
    if policy.get("verify_enabled") and not premium and not await db(verified,store,uid):return "verify"
    return None
async def verify_link(store,bot,uid,target):
    enabled,hours=await db(verification_policy,store)
    if not enabled or await db(active,store,uid) or await db(verified,store,uid):return None,hours
    api=os.getenv("SOFTURL_API","").strip()
    if not api:raise ValueError("Shortener not configured")
    token=secrets.token_urlsafe(24)
    destination=f"https://t.me/{bot.username}?start=verify_{token}"
    import aiohttp
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
        async with session.get("https://softurl.in/api",params={"api":api,"url":destination},allow_redirects=False) as r:
            if r.status!=200:raise ValueError("Verification provider unavailable")
            data=await r.json(content_type=None)
    link=data.get("shortenedUrl","")
    parsed=urlparse(link)
    if str(data.get("status","")).lower()!="success" or parsed.scheme!="https" or parsed.netloc.lower() not in ("softurl.in","www.softurl.in") or not parsed.path.strip("/"):raise ValueError("Invalid provider response")
    await db(store.users.update_one,{"_id":uid},{"$set":{"verification":{"digest":digest(token),"expiry":now()+1800,"target":target}},"$setOnInsert":{"joined":now()}},upsert=True)
    return link,hours
def complete_verification(store,uid,token):
    if not re.fullmatch(r"[A-Za-z0-9_-]{32}",token):return None
    enabled,hours=verification_policy(store)
    if not enabled:return None
    from pymongo import ReturnDocument
    expiry=now()+hours*3600
    row=store.users.find_one_and_update({"_id":uid,"verification.digest":digest(token),"verification.expiry":{"$gt":now()}},
          {"$max":{"verified_until":expiry},"$unset":{"verification":""}},return_document=ReturnDocument.BEFORE)
    return (row.get("verification",{}).get("target",""),max(expiry,row.get("verified_until",0))) if row else None
def trial(store,uid):
    # Single transaction/document: repeated button presses never give a second trial.
    from pymongo.errors import DuplicateKeyError
    try:
        result=store.members.update_one({"_id":uid,"trial_used":{"$ne":True}},
          [{"$set":{"expiry":{"$add":[{"$max":[{"$ifNull":["$expiry",0]},now()]},300]},"trial_used":True}}],upsert=True)
        return bool(result.matched_count or result.upserted_id is not None)
    except DuplicateKeyError:return False
def set_pref(store,fields):
    store.state.update_one({"_id":"settings"},{"$set":fields},upsert=True)
def stream_policy(config):
    return bool(config.get("stream_enabled",True) and not config.get("protect_files",False)),int(config.get("stream_epoch",0))
def stream_switch(store,field,enabled):
    if field not in ("stream_enabled","protect_files"):raise ValueError("Invalid setting")
    # Changing either control revokes all prior browser tokens without deleting catalogue data.
    store.state.update_one({"_id":"settings"},{"$set":{field:bool(enabled)},"$inc":{"stream_epoch":1}},upsert=True)
def web_access_reason(policy,account,doc=None,when=None):
    at=now() if when is None else when
    if policy.get("maintenance"):return "maintenance"
    if account.get("banned"):return "banned"
    if policy.get("web_free_mode",False):return None
    vip=account.get("vip_expiry",0)>at
    if doc and doc.get("access")=="vip" and not vip:return "vip"
    if policy.get("verify_enabled") and not vip and account.get("verified_until",0)<=at:return "verify"
    return None
def web_trial(store,user):
    accounts=store.db["web_accounts_"+store.files.name.removeprefix("files_")]
    result=accounts.update_one({"_id":user,"trial_used":{"$ne":True},"banned":{"$ne":True}},
        [{"$set":{"vip_expiry":{"$add":[{"$max":[{"$ifNull":["$vip_expiry",0]},now()]},300]},"trial_used":True}}])
    return bool(result.modified_count)
def list_add(store,uid,field,ident):
    if field not in ("history","watchlist"):raise ValueError("Unknown list")
    store.users.update_one({"_id":uid},[{"$set":{field:{"$slice":[{"$concatArrays":[[ident],{"$filter":{"input":{"$ifNull":["$"+field,[]]},"as":"item","cond":{"$ne":["$$item",ident]}}}]},30]}}}],upsert=True)
def list_remove(store,uid,field,ident):
    if field not in ("history","watchlist"):raise ValueError("Unknown list")
    store.users.update_one({"_id":uid},{"$pull":{field:ident}})
def list_files(store,uid,field):
    if field not in ("history","watchlist"):raise ValueError("Unknown list")
    row=store.users.find_one({"_id":uid},{field:1}) or {}
    ids=row.get(field,[])[:30]
    docs={r["_id"]:r for r in store.files.find({"_id":{"$in":ids}},{"name":1,"access":1}).max_time_ms(3000)}
    return [docs[i] for i in ids if i in docs]
def coming_add(store,date,title):
    from datetime import date as date_type
    date_type.fromisoformat(date)
    title=title.strip()
    if not 2<=len(title)<=150:raise ValueError("Title: 2–150 characters")
    key="coming:"+secrets.token_hex(6)
    store.state.insert_one({"_id":key,"date":date,"title":title})
    return key
def coming_rows(store):
    from zoneinfo import ZoneInfo
    today=datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()
    return list(store.state.find({"_id":{"$regex":"^coming:"},"date":{"$gte":today}},{"date":1,"title":1}).sort("date",1).limit(15))
def coming_remove(store,key):
    if not re.fullmatch(r"coming:[0-9a-f]{12}",key):raise ValueError("Invalid coming-soon ID")
    return bool(store.state.delete_one({"_id":key}).deleted_count)
def member_feedback(store,uid,text,kind):
    if kind not in ("feedback","ticket"):raise ValueError("Unknown feedback type")
    text=text.strip()
    if not 2<=len(text)<=500:raise ValueError("Text: 2–500 characters")
    if store.state.find_one({"_id":{"$regex":"^(feedback|ticket):"},"uid":uid,"created":{"$gt":now()-60}}):return None
    key=kind+":"+secrets.token_hex(8)
    store.state.insert_one({"_id":key,"uid":uid,"text":text,"created":now(),"status":"open"})
    return key
def cleanup_policy(config):
    return bool(config.get("private_cleanup",True)),max(1,min(1440,int(config.get("cleanup_minutes",10))))
def pending_join(store,uid,target,ids=()):
    if not re.fullmatch(r"(?:f_[0-9]{18}|batch_[0-9a-f]{12})",target):return
    row={"_id":"join:"+str(uid),"uid":uid,"target":target,"expire_at":datetime.now(timezone.utc)+timedelta(minutes=30),"checked":0}
    if target.startswith("batch_"):row["ids"]=[i for i in ids[:8] if type(i) is int and 10**17<=i<10**18]
    store.state.replace_one({"_id":row["_id"]},row,upsert=True)
def claim_join(store,uid,target):
    return store.state.find_one_and_delete({"_id":"join:"+str(uid),"target":target,"expire_at":{"$gt":datetime.now(timezone.utc)}})
def pending_join_rows(store):
    return list(store.state.find({"_id":{"$regex":"^join:"},"expire_at":{"$gt":datetime.now(timezone.utc)},
        "$or":[{"checked":{"$exists":False}},{"checked":{"$lte":now()-60}}]}).sort("checked",1).limit(8).max_time_ms(3000))

def mark_join_checked(store,row):
    store.state.update_one({"_id":row["_id"],"target":row["target"],"expire_at":row["expire_at"]},{"$set":{"checked":now()}})

def fsub_request_key(cid,uid):
    return f"fsubreq:{cid}:{uid}"

def track_fsub_request(store,cid,uid,request_at):
    if cid not in fsub_channels(settings(store)):return False
    # No invite URLs, names or bios are retained.
    store.state.update_one({"_id":fsub_request_key(cid,uid)},
        {"$set":{"channel":cid,"uid":uid,"request_at":request_at,
                 "recorded_at":time.time(),"revision":secrets.token_hex(8)}},upsert=True)
    return True

def clear_joined_request(store,cid,uid,joined_at):
    store.state.delete_one({"_id":fsub_request_key(cid,uid),"request_at":{"$lte":joined_at}})

async def reset_fsub_requests(store,bot,cutoff):
    """Decline only tracked, still-pending requests; never remove members."""
    from telegram.error import BadRequest,RetryAfter
    result={"reset":0,"resolved":0,"failed":0,"rate_limited":False}
    channels=fsub_channels(await db(settings,store))
    if not channels:return result
    permitted=[]
    for cid in channels:
        try:
            member=await bot.get_chat_member(cid,bot.id)
            if member.status=="creator" or (member.status=="administrator" and member.can_invite_users):
                permitted.append(cid)
        except RetryAfter:
            result["rate_limited"]=True
            return result
        except Exception:pass
    result["unavailable_channels"]=len(channels)-len(permitted)
    if not permitted:return result
    cursor="fsubreq:"
    while True:
        active=fsub_channels(await db(settings,store))
        allowed=[cid for cid in permitted if cid in active]
        if not allowed:break
        def batch():
            return list(store.state.find({"_id":{"$regex":"^fsubreq:","$gt":cursor},
                "channel":{"$in":allowed},"recorded_at":{"$lte":cutoff}}).sort("_id",1).limit(100))
        rows=await db(batch)
        if not rows:break
        for row in rows:
            cursor=row["_id"]
            selector={"_id":cursor,"revision":row["revision"]}
            if not await db(store.state.find_one,selector,{"_id":1}):continue
            try:
                ok=await bot.decline_chat_join_request(chat_id=row["channel"],user_id=row["uid"])
                if not ok:result["failed"]+=1;continue
                result["reset"]+=1
            except RetryAfter:
                result["rate_limited"]=True
                return result
            except BadRequest as exc:
                msg=str(exc).casefold().replace("_"," ")
                if any(v in msg for v in ("hide requester missing","request not found","user already participant","user already a participant","join request not found")):
                    result["resolved"]+=1
                else:
                    result["failed"]+=1;continue
            except Exception:
                result["failed"]+=1;continue
            finally:
                await asyncio.sleep(.25)
            await db(store.state.delete_one,selector)
    return result

def vip_reminder_rows(store,limit=15):
    at=now()
    return list(store.members.find({"expiry":{"$gt":at,"$lte":at+86400},"$expr":{"$ne":[{"$ifNull":["$reminded_expiry",0]},"$expiry"]}},{"expiry":1}).sort("expiry",1).limit(limit).max_time_ms(3000))
def claim_reminder(store,uid,expiry):
    return bool(store.members.update_one({"_id":uid,"expiry":expiry,"reminded_expiry":{"$ne":expiry}},{"$set":{"reminded_expiry":expiry}}).modified_count)
def restore_verification_defaults(store):
    """One-time restore after the Mongo migration, with explicit admin changes preserved thereafter."""
    if not os.getenv("SOFTURL_API","").strip():
        return False
    result=store.state.update_one(
        {"_id":"settings","verification_restore_v1":{"$ne":True}},
        [{"$set":{"verify_enabled":True,"verify_hours":{"$ifNull":["$verify_hours",12]},
                  "web_free_mode":False,"verification_restore_v1":True}}])
    return bool(result.modified_count)

def setup(store):
    # Restore verification once; keep later owner settings and never delete data.
    store.state.create_index("expire_at",expireAfterSeconds=0)
    store.members.create_index("expiry")
    store.state.create_index("charge",unique=True,partialFilterExpression={"charge":{"$type":"string"}})
    restore_verification_defaults(store)
# Original six plan defaults recovered from price_settings.py in the old bot.
PLANS=(("week","7 days",7,9,10),("month","1 month",30,29,30),
       ("2month","2 months",60,59,60),("quarter","3 months",90,79,80),
       ("6month","6 months",180,149,150),("year","12 months",365,299,300))
PLAN_MAP={p[0]:p for p in PLANS}
def plan_key(value):
    return {"7day":"week","7days":"week","1month":"month","3month":"quarter","12month":"year"}.get(value.lower(),value.lower())
def plans(store,kind):
    config=settings(store);rows=[]
    for key,label,days,inr,stars in PLANS:
        default=stars if kind=="stars" else inr
        if kind=="stars" and key=="month":
            default=config.get("stars_month",os.getenv("VIP_STARS_PRICE") or stars)
        try:
            # Independently saved bot receipt and website prices. Legacy values remain unchanged.
            price=int(config.get(f"{kind}_price_{key}",default))
            duration=int(config.get(f"web_days_{key}",days)) if kind=="web" else days
        except (ValueError,TypeError):continue
        if 1<=price<=(10000 if kind=="stars" else 1000000) and 1<=duration<=3650:
            rows.append((key,label,duration,price))
    return rows
def plan(store,kind,key):
    return next((r for r in plans(store,kind) if r[0]==key),None)
def stars_price(store):
    row=plan(store,"stars","month")
    return row[3] if row else 0
def change_prices(store,kind,args):
    if len(args)==6:keys=list(PLAN_MAP);values=args
    elif len(args) in (2,3) and (len(args)==2 or kind=="web"):
        keys=[plan_key(args[0])];values=args[1:2]
    else:raise ValueError("Use PLAN PRICE or all six prices")
    if any(k not in PLAN_MAP for k in keys) or not all(v.isascii() and v.isdecimal() and len(v)<=7 for v in values):raise ValueError("Invalid plan or price")
    amounts=list(map(int,values));maximum=10000 if kind=="stars" else 1000000
    if any(not (1 if kind=="stars" else 0)<=v<=maximum for v in amounts):raise ValueError("Price out of range")
    fields={f"{kind}_price_{k}":v for k,v in zip(keys,amounts)}
    if len(args)==3:
        if not args[2].isascii() or not args[2].isdecimal() or len(args[2])>4 or not 1<=int(args[2])<=3650:raise ValueError("Duration: 1–3650 days")
        fields[f"web_days_{keys[0]}"]=int(args[2])
    set_pref(store,fields)
def create_web_quote(store,user,key):
    row=plan(store,"web",key)
    if not row:return None
    _,label,days,price=row
    token=secrets.token_urlsafe(24)
    store.state.insert_one({"_id":"webquote:"+token,"user":user,"plan":key,"price":price,"days":days,
        "expires":now()+86400,"expire_at":datetime.now(timezone.utc)+timedelta(days=1)})
    return token,label,days,price
def web_quote(store,user,token):
    if not re.fullmatch(r"[A-Za-z0-9_-]{32}",token):return None
    return store.state.find_one({"_id":"webquote:"+token,"user":user,"expires":{"$gt":now()}})
def website_qr(store):
    """Use explicitly saved website settings, otherwise retain old Koyeb variables."""
    config=settings(store)
    fid=str(config.get("web_qr_file_id",os.getenv("BHARATPE_QR_FILE_ID",""))).strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,1024}",fid):fid=""
    enabled=config.get("web_qr_enabled",os.getenv("BHARATPE_CHECKOUT","off").strip().lower()=="on")
    return fid,bool(enabled and fid)
def bot_qr(store):
    """Independent bot QR configuration; legacy image may be reused, never legacy enable flag."""
    config=settings(store)
    fid=str(config.get("bot_qr_file_id",os.getenv("BHARATPE_QR_FILE_ID",""))).strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,1024}",fid):fid=""
    return fid,bool(fid and config.get("bot_qr_enabled") is True)
def create_bot_quote(store,uid,key):
    fid,enabled=bot_qr(store)
    if not enabled:return None
    row=plan(store,"inr",key)
    if not row:return None
    _,_,days,price=row
    quote={"_id":"botquote:"+str(uid),"uid":uid,"plan":key,"price":price,"days":days,
           "quote_id":secrets.token_urlsafe(16),"source":"bot_qr","expires":now()+86400,
           "expire_at":datetime.now(timezone.utc)+timedelta(days=1)}
    from pymongo.errors import DuplicateKeyError
    try:store.state.replace_one({"_id":quote["_id"],"expires":{"$lte":now()}},quote,upsert=True)
    except DuplicateKeyError:
        existing=bot_quote(store,uid)
        return (fid,existing) if existing and existing.get("plan")==key else None
    return fid,quote
def bot_quote(store,uid):
    return store.state.find_one({"_id":"botquote:"+str(uid),"uid":uid,"expires":{"$gt":now()}})
def clear_bot_quote(store,uid,quote_id):
    store.state.delete_one({"_id":"botquote:"+str(uid),"uid":uid,"quote_id":quote_id})
def receipt_status(store,uid):
    return list(store.state.find({"_id":{"$regex":"^utr:"},"uid":uid},{"status":1,"created":1,"price":1,"days":1}).sort("created",-1).limit(5))
def create_order(store,uid,key="month"):
    row=plan(store,"stars",key)
    if not row:return None
    _,_,days,amount=row
    payload="jk_"+secrets.token_urlsafe(16)
    store.state.insert_one({"_id":"order:"+payload,"uid":uid,"price":amount,"days":days,"plan":key,"status":"pending","created":now(),"expires":now()+3600})
    return payload,amount,days
def valid_order(store,uid,payload,amount,currency):
    if currency!="XTR" or not re.fullmatch(r"jk_[A-Za-z0-9_-]{22}",payload):return False
    return bool(store.state.find_one({"_id":"order:"+payload,"uid":uid,"price":amount,"status":"pending","expires":{"$gt":now()}}))
def claim_checkout(store,uid,payload,amount,currency,checkout_id):
    if not valid_order(store,uid,payload,amount,currency):return False
    result=store.state.update_one({"_id":"order:"+payload,"uid":uid,"price":amount,"status":"pending","expires":{"$gt":now()},"$or":[{"checkout":{"$exists":False}},{"checkout":checkout_id}]},{"$set":{"checkout":checkout_id}})
    return bool(result.matched_count)

def grant_transaction(store,order_id,query,extra=None):
    """Atomic paid-order claim + entitlement; retries cannot extend twice."""
    def transaction(session):
        from pymongo import ReturnDocument
        row=store.state.find_one_and_update({"_id":order_id,"status":"pending",**query},{"$set":{"status":"approved","approved_at":now(),**(extra or {})}},session=session,return_document=ReturnDocument.BEFORE)
        if not row:return False
        if "web_user" in row:
            from mongo_owner import OWNER_ID
            is_owner=row["web_user"]==OWNER_ID
            accounts=store.state if is_owner else store.db["web_accounts_"+store.files.name.removeprefix("files_")]
            result=accounts.update_one({"_id":row["web_user"]},[{"$set":{"vip_expiry":{"$add":[{"$max":[{"$ifNull":["$vip_expiry",0]},now()]},row["days"]*86400]}}}],upsert=is_owner,session=session)
            if not result.matched_count and not (is_owner and result.upserted_id==OWNER_ID):raise RuntimeError("Website account missing")
        else:
            store.members.update_one({"_id":row["uid"]},[{"$set":{"expiry":{"$add":[{"$max":[{"$ifNull":["$expiry",0]},now()]},row["days"]*86400]}}}],upsert=True,session=session)
        return True
    with store.db.client.start_session() as session:return session.with_transaction(transaction)
def submit_utr(store,utr,uid=None,web_user=None,quote=None):
    if not re.fullmatch(r"[0-9]{12}",utr):return None
    from pymongo.errors import DuplicateKeyError
    key="utr:"+digest(utr)[:24]
    if not quote or not isinstance(quote.get("price"),int) or not isinstance(quote.get("days"),int) or not 1<=quote["price"]<=1000000 or not 1<=quote["days"]<=3650:return None
    row={"_id":key,"utr":utr,"price":quote["price"],"days":quote["days"],"plan":quote.get("plan","month"),"status":"pending","created":now()}
    row.update({"web_user":web_user} if web_user else {"uid":uid})
    if not web_user and quote.get("source")=="bot_qr":
        if quote.get("uid")!=uid:return None
        row.update({"source":"bot_qr","quote_id":quote["quote_id"]})
    try:store.state.insert_one(row)
    except DuplicateKeyError:return None
    return key
def log_channel_id():
    raw=os.getenv("LOG_CHANNEL_ID","").strip()
    if re.fullmatch(r"-100[0-9]{1,16}",raw,re.ASCII) and -(2**63)<int(raw)<0:return int(raw)
    return None
def log_stamp(epoch=None):
    from zoneinfo import ZoneInfo
    return datetime.fromtimestamp(now() if epoch is None else epoch,ZoneInfo("Asia/Kolkata")).strftime("%d-%m-%Y • %I:%M:%S %p IST")
def member_log_text(user,bot_username,event,expiry=None,referred=False):
    def clean(value,default="Not set",limit=100):
        return (" ".join(str(value or "").split())[:limit] or default)
    username=clean(getattr(user,"username",None),"",64)
    header={"new":"👤 NEW MEMBER • #NewUser","verify":"✅ SHORTLINK VERIFIED • #Verification"}[event]
    lines=[header,"━━━━━━━━━━━━━━━━",f"👤 Name: {clean(getattr(user,'full_name',None),'Member')}",
           f"🔗 Username: {'@'+username if username else 'Not set'}",f"🆔 User ID: {user.id}",
           f"🤖 Bot: @{clean(bot_username)}",f"🌐 Language: {clean(getattr(user,'language_code',None),limit=20)}"]
    if event=="new":lines.extend([f"📅 Joined: {log_stamp()}",f"📥 Entry: {'Referral link' if referred else 'Bot start / file link'}"])
    else:lines.extend([f"🕒 Verified: {log_stamp()}",f"⏳ Valid until: {log_stamp(expiry)}","🔓 Status: Verification successful • SoftURL"])
    return "\n".join(lines)
_log_retry_at=0
async def event_log(bot,message,force=False):
    """Bounded, best-effort private log; never block membership on Telegram errors."""
    global _log_retry_at
    channel=log_channel_id()
    if not channel:return "NotConfigured"
    if not force and time.monotonic()<_log_retry_at:return "CoolingDown"
    try:
        chat=await asyncio.wait_for(bot.get_chat(channel),timeout=4)
        if chat.type not in ("channel","supergroup") or getattr(chat,"username",None) or getattr(chat,"active_usernames",None):
            _log_retry_at=time.monotonic()+60
            return "NotPrivate"
        await asyncio.wait_for(bot.send_message(chat_id=channel,text=message[:4000],parse_mode=None),timeout=5)
        _log_retry_at=0
        return "OK"
    except Exception as exc:
        if time.monotonic()>=_log_retry_at:logging.getLogger(__name__).warning("Event log channel delivery failed (%s)",type(exc).__name__)
        _log_retry_at=time.monotonic()+60
        return type(exc).__name__
def can_approve_payment(uid,chat_type,chat_id,admin_id):
    # No group admin or ordinary channel member may approve payments.
    return uid==admin_id and (chat_type=="private" or
        (chat_type in ("channel","supergroup") and log_channel_id() is not None and chat_id==log_channel_id()))
async def notify_receipt(bot,admin_id,key,quote,utr,recipient,website=False):
    """Notify the owner and configured private log channel independently."""
    from telegram import InlineKeyboardMarkup,InlineKeyboardButton
    log=logging.getLogger(__name__)
    prefix="pay:web" if website else "pay:"
    markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ APPROVE",callback_data=prefix+"approve:"+key,style="success"),
        InlineKeyboardButton("❌ REJECT",callback_data=prefix+"reject:"+key,style="danger")]])
    label="WEBSITE VIP" if website else "BOT VIP"
    title=f"🧾 {label} • ₹{quote['price']} • {quote['days']} days"
    results={"owner":False,"channel":False}
    try:
        await asyncio.wait_for(bot.send_message(admin_id,title+f"\nAccount: {recipient}\nUTR: {utr}\nVerify actual funds, date and amount before approval.",reply_markup=markup),timeout=10)
        results["owner"]=True
    except Exception:log.warning("Payment receipt saved; owner delivery failed")
    channel=log_channel_id()
    if channel:
        try:
            chat=await asyncio.wait_for(bot.get_chat(channel),timeout=8)
            # Never post payment records to a publicly discoverable channel.
            if chat.type not in ("channel","supergroup") or getattr(chat,"username",None) or getattr(chat,"active_usernames",None):
                log.warning("Payment log destination is not a private channel/group")
                return results
            await asyncio.wait_for(bot.send_message(channel,title+f"\nReceipt: {key[-8:]} • UTR ending {utr[-4:]}\nCheck full receipt in owner chat or /{'webpayments' if website else 'payments'} before approving.",reply_markup=markup),timeout=10)
            results["channel"]=True
        except Exception:log.warning("Payment receipt saved; log channel delivery failed")
    return results
def receipt_scope(website):
    return {"web_user":{"$exists":website}}
def approve_utr(store,key,website=None):
    return grant_transaction(store,key,receipt_scope(website) if website is not None else {})
def reject_utr(store,key,website=None):
    return bool(store.state.update_one({"_id":key,"status":"pending",**(receipt_scope(website) if website is not None else {})},{"$set":{"status":"rejected","approved_at":now()}}).modified_count)
def settle_stars(store,p,uid):
    if p.currency!="XTR" or not re.fullmatch(r"jk_[A-Za-z0-9_-]{22}",p.invoice_payload) or not p.telegram_payment_charge_id:return False
    return grant_transaction(store,"order:"+p.invoice_payload,{"uid":uid,"price":p.total_amount,"checkout":{"$exists":True}},{"charge":p.telegram_payment_charge_id})
def new_request(store,uid,title):
    key="request:"+secrets.token_hex(8)
    store.state.insert_one({"_id":key,"uid":uid,"title":title[:180],"status":"pending","created":now()})
    return key
def request_rows(store,uid):
    return list(store.state.find({"uid":uid,"_id":{"$regex":"^request:"}},{"title":1,"status":1}).sort("created",-1).limit(15))
def coupon_create(store,code,days):
    from pymongo.errors import DuplicateKeyError
    if not re.fullmatch(r"[A-Z0-9_-]{4,24}",code) or not 1<=days<=365:return False
    try:store.state.insert_one({"_id":"coupon:"+digest(code),"days":days,"status":"pending"});return True
    except DuplicateKeyError:return False
def coupon_redeem(store,uid,code):
    if not re.fullmatch(r"[A-Z0-9_-]{4,24}",code):return False
    # Claim once, then grant in a transaction.
    def transaction(session):
        from pymongo import ReturnDocument
        row=store.state.find_one_and_update({"_id":"coupon:"+digest(code),"status":"pending"},{"$set":{"status":"used","uid":uid}},session=session,return_document=ReturnDocument.BEFORE)
        if not row:return False
        store.members.update_one({"_id":uid},[{"$set":{"expiry":{"$add":[{"$max":[{"$ifNull":["$expiry",0]},now()]},row["days"]*86400]}}}],upsert=True,session=session)
        return True
    with store.db.client.start_session() as session:return session.with_transaction(transaction)

def register_referral(store,uid,arg):
    ref=None
    if re.fullmatch(r"ref_[0-9]{1,19}",arg or ""):
        candidate=int(arg[4:])
        if 0<candidate<2**63 and candidate!=uid and store.users.find_one({"_id":candidate}):ref=candidate
    fields={"joined":now()}
    if ref:fields.update({"referrer":ref,"qualified":False})
    result=store.users.update_one({"_id":uid},{"$setOnInsert":fields},upsert=True)
    return (result.upserted_id is not None, bool(ref))
def qualify_referral(store,uid):
    # 3 actual new members, each at least 10 minutes old, earns 1 VIP day.
    if not store.users.find_one({"_id":uid,"referrer":{"$exists":True},"qualified":False,"joined":{"$lte":now()-600}}):return None
    def transaction(session):
        from pymongo import ReturnDocument
        row=store.users.find_one_and_update({"_id":uid,"referrer":{"$exists":True},"qualified":False,"joined":{"$lte":now()-600}},
            {"$set":{"qualified":True}},session=session,return_document=ReturnDocument.BEFORE)
        if not row:return None
        ref=row["referrer"]
        progress=store.users.find_one_and_update({"_id":ref},{"$inc":{"referral_count":1}},session=session,return_document=ReturnDocument.AFTER)
        if progress and progress["referral_count"]%3==0:
            store.members.update_one({"_id":ref},[{"$set":{"expiry":{"$add":[{"$max":[{"$ifNull":["$expiry",0]},now()]},86400]}}}],upsert=True,session=session)
            return ref
        return None
    with store.db.client.start_session() as session:return session.with_transaction(transaction)
