"""JK fresh Mongo-only bot. Legacy Neon service is not imported or contacted."""
import asyncio
import logging
import os
import secrets
import time
from urllib.parse import urlparse
from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest, Forbidden, RetryAfter
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, MessageHandler, filters
from fresh_store import Store
from index_wizard import classify_message, parse_reference, message_id
from history_index import history_worker, thumbnail_file_id

LOG=logging.getLogger("jk")
ADMIN=int(os.environ["ADMIN_ID"])
STORE=None
INDEX_LOCK=asyncio.Lock()
SEARCH_SLOTS=asyncio.Semaphore(3)

async def work(fn,*args):
    return await asyncio.to_thread(fn,*args)

def admin(u):
    return bool(u.effective_user and u.effective_user.id==ADMIN and u.effective_chat.type=="private")

def website_url():
    base=os.getenv("WEBHOOK_URL","").strip().rstrip("/") or os.getenv("KOYEB_PUBLIC_DOMAIN","").strip().rstrip("/")
    return base if base.startswith("https://") else "https://"+base

def transport():
    return "mtproto" if os.getenv("API_ID","").isdigit() and int(os.getenv("API_ID","0"))>0 and os.getenv("API_HASH") else "botapi"

async def authorized(bot,reference):
    chat=await bot.get_chat(reference)
    if chat.type!="channel" or getattr(chat,"has_protected_content",False):
        raise ValueError("Only authorized, unprotected channels can be indexed.")
    member=await bot.get_chat_member(chat.id,bot.id)
    if member.status not in ("administrator","creator"):
        raise ValueError("Make this bot an administrator in the original channel first.")
    return chat

async def start(u,c):
    if u.effective_chat.type!="private":
        return
    uid=u.effective_user.id
    await work(STORE.touch,uid)
    if c.args and c.args[0].startswith("f_"):
        value=c.args[0][2:]
        if value.isascii() and value.isdigit() and len(value)==18:
            doc=await work(STORE.get_file,int(value))
            if not doc:
                await u.message.reply_text("File not found in the new catalogue. Search again.")
                return
            if doc.get("access")!="free" and uid!=ADMIN and not await work(STORE.active_vip,uid):
                await u.message.reply_text("This file is VIP only. Contact the bot owner for access.")
                return
            method=c.bot.send_video if doc["kind"]=="video" else c.bot.send_document
            key="video" if doc["kind"]=="video" else "document"
            await method(chat_id=uid,**{key:doc["file_id"]},caption=doc["name"][:1000])
            return
    await u.message.reply_text("👑 JK VIP CINEMA\n\nSend a movie or series name to search.\nFresh MongoDB catalogue • authorized files only.\nVIP access is granted by the administrator.\nWebsite update: Please create a new account with a new username. Old website accounts are not connected.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("👥 Add Group",url=f"https://t.me/{c.bot.username}?startgroup=start")],[InlineKeyboardButton("💎 VIP status",callback_data="vipstatus"),InlineKeyboardButton("ℹ️ About",callback_data="about")],[InlineKeyboardButton("🎬 JK Cinema Website",url=website_url()+"/cinema")]]))

async def search_results(m,c,query,offset=0,edit=False):
    query=query.strip()[:150]
    if not query:return
    async with SEARCH_SLOTS:
        rows,total=await work(STORE.search,query,offset)
    if not rows:
        if edit:await m.edit_text("No more files found.")
        else:await m.reply_text("No files found in the new database. Try another title.")
        return
    keys=[]
    for r in rows:
        label=("💎 " if r.get("access")=="vip" else "🎬 ")+r["name"][:55]
        keys.append([InlineKeyboardButton(label,url=f"https://t.me/{c.bot.username}?start=f_{r['_id']}",style="primary")])
    # A small bounded in-memory page cache; links themselves are permanent.
    now=time.monotonic()
    pages=c.bot_data.setdefault("pages",{})
    for k,v in list(pages.items()):
        if v[0]<now: pages.pop(k,None)
    while len(pages)>=300:pages.pop(next(iter(pages)))
    token=secrets.token_hex(6)
    pages[token]=(now+600,query,m.chat_id,offset)
    nav=[]
    if offset:nav.append(InlineKeyboardButton("≪ Prev",callback_data=f"pg:{token}:prev"))
    if offset+8<total:nav.append(InlineKeyboardButton("Next ≫",callback_data=f"pg:{token}:next"))
    if nav:keys.append(nav)
    text=f"🔎 Results for: {query}\n{offset+1}–{min(offset+8,total)} of {total}"
    if edit:await m.edit_text(text,reply_markup=InlineKeyboardMarkup(keys))
    else:
        result=await m.reply_text(text,reply_markup=InlineKeyboardMarkup(keys))
        if m.chat.type in ("group","supergroup"):
            await work(STORE.schedule_delete,result.chat_id,result.message_id,int(time.time())+600)
            try:await m.delete()
            except (BadRequest,Forbidden):pass

async def search(u,c):
    m=u.effective_message
    query=" ".join(c.args or []) if m.text and m.text.startswith("/") else (m.text or "")
    if query.strip():await search_results(m,c,query)

async def index_prepare(u,c,ref,first,last,access="free"):
    if not admin(u):return
    if access not in ("free","vip") or first>last:raise ValueError("Invalid range or access.")
    chat=await authorized(c.bot,ref)
    nonce=secrets.token_hex(8)
    c.user_data["confirm_index"]=(nonce,chat.id,chat.title,first,last,access,time.monotonic()+600)
    await u.effective_message.reply_text(f"Index channel: {chat.title}\nMessages: {first}–{last}\nAccess: {access.upper()}\nConfirm you have permission to distribute these files.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ Start index",callback_data="ix:"+nonce,style="success"),InlineKeyboardButton("Cancel",callback_data="ixcancel")]]))

async def index_command(u,c):
    if not admin(u):return
    args=list(c.args or [])
    if not args:
        c.user_data["await_index"]=time.monotonic()+600
        await u.message.reply_text("Forward the last file from your authorized channel, or send its post link.\nOr use /index -100CHANNEL LAST_ID [FIRST_ID] [free|vip].")
        return
    try:
        if len(args) not in (2,3,4):raise ValueError("Use /index -100CHANNEL LAST_ID [FIRST_ID] [free|vip]")
        await index_prepare(u,c,int(args[0]),message_id(args[2]) if len(args)>=3 else 1,message_id(args[1]),args[3].lower() if len(args)==4 else "free")
    except (ValueError,BadRequest,Forbidden):
        await u.message.reply_text("Invalid channel or range. Add the bot as channel admin, then forward the last post.")

async def incoming(u,c):
    if admin(u) and c.user_data.get("await_index",0)>time.monotonic():
        try:
            ref,last=parse_reference(u.effective_message)
            c.user_data.pop("await_index",None)
            await index_prepare(u,c,ref,1,last)
        except (ValueError,BadRequest,Forbidden):
            await u.effective_message.reply_text("Forward an authorized channel post or use /indexcancel.")
        return
    if u.effective_message.text:await search(u,c)

async def launch(c,record,message=None):
    job=record["job_key"]
    c.bot_data.update(index_running=True,index_stop=False,index_job=job)
    async def ignored(*args,**kwargs):pass
    c.bot_data["resume_task"]=asyncio.create_task(history_worker(c,record["next_id"],record["last_id"],STORE.history_state,
        record["channel"],os.getenv("LOG_CHANNEL_ID",""),record["access"],ADMIN,ignored,job,message,record["transport"],save_catalogue=STORE.write))

async def resume(c,m=None):
    async with INDEX_LOCK:
        if c.bot_data.get("index_running"):
            if m:await m.reply_text("Index already running.")
            return
        old=await work(STORE.job)
        if not old or old["next_id"]>old["last_id"]:
            if m:await m.reply_text("No unfinished index.")
            return
        if not m and (old.get("paused") or not old.get("resume_enabled")):return
        await authorized(c.bot,int(old["channel"]))
        old["job_key"]=secrets.token_hex(8)
        old["transport"]=transport()
        await work(STORE.new_job,old["channel"],old["next_id"],old["last_id"],old["job_key"],old["transport"],old["access"])
        await launch(c,old,m)

async def callback(u,c):
    q=u.callback_query
    try:await q.answer()
    except BadRequest:return
    d=q.data or ""
    if d=="vipstatus":
        vip=await work(STORE.active_vip,u.effective_user.id)
        await q.message.reply_text("💎 VIP active" if vip else "VIP not active. Contact the administrator.")
    elif d=="about":
        await q.message.reply_text("JK VIP Cinema • MongoDB-only fresh catalogue. Use /search TITLE.")
    elif d.startswith("pg:"):
        _,token,direction=d.split(":",2)
        data=c.bot_data.get("pages",{}).get(token)
        if data and data[0]>time.monotonic() and data[2]==q.message.chat_id and direction in ("next","prev"):
            await search_results(q.message,c,data[1],max(0,data[3]+(8 if direction=="next" else -8)),True)
    elif admin(u):
        if d=="ixcancel":
            c.user_data.pop("confirm_index",None)
            c.user_data.pop("await_index",None)
            await q.message.reply_text("Index request cancelled.")
        elif d.startswith("ix:"):
            record=c.user_data.get("confirm_index")
            if not record or record[0]!=d[3:] or record[6]<time.monotonic():return
            async with INDEX_LOCK:
                if c.bot_data.get("index_running"):
                    await q.message.reply_text("Index already running.")
                    return
                _,cid,title,first,last,access,_=record
                await authorized(c.bot,cid)
                job=secrets.token_hex(8)
                await work(STORE.add_channel,cid,title,access)
                await work(STORE.new_job,cid,first,last,job,transport(),access)
                c.user_data.pop("confirm_index",None)
                await launch(c,await work(STORE.job),q.message)
        elif d.startswith("ixctl:"):
            _,action,job=d.split(":",2)
            old=await work(STORE.job)
            if not old or old["job_key"]!=job:return
            if action=="resume":await resume(c,q.message)
            elif action in ("pause","cancel"):
                c.bot_data["index_stop"]=True
                await work(STORE.set_job_control,job,action=="pause")

async def index_control(u,c):
    if not admin(u):return
    cmd=u.message.text.split()[0].split("@")[0]
    if cmd=="/indexresume":
        await resume(c,u.message);return
    old=await work(STORE.job)
    c.user_data.pop("await_index",None)
    c.user_data.pop("confirm_index",None)
    if old:
        c.bot_data["index_stop"]=True
        await work(STORE.set_job_control,old["job_key"],cmd=="/indexpause")
    await u.message.reply_text("Index stopped. Saved files remain in MongoDB.")

async def status(u,c):
    if not admin(u):return
    old=await work(STORE.job)
    n=await work(STORE.files.count_documents,{})
    v=await work(STORE.members.count_documents,{"expiry":{"$gt":int(time.time())}})
    await u.message.reply_text(f"✅ MONGODB ONLY\nFiles: {n}\nActive VIP: {v}\nRunning: {bool(c.bot_data.get('index_running'))}\nCheckpoint: {old['next_id'] if old else '-'} / {old['last_id'] if old else '-'}\nNeon: disconnected")

async def help_command(u,c):
    await u.effective_message.reply_text("/start • Open bot\n/search TITLE • Search\n/myid • Your Telegram ID"
        + ("\n\nADMIN\n/index • Forward last channel post\n/indexstatus • Status\n/indexpause • Pause\n/indexresume • Resume\n/indexstop • Stop\n/channels • List index channels\n/channelremove ID • Disable a source\n/addvip UID DAYS • Grant VIP\n/removevip UID • Revoke VIP" if admin(u) else ""))

async def myid(u,c):
    await u.effective_message.reply_text(str(u.effective_user.id))

async def channels(u,c):
    if not admin(u):return
    rows=await work(lambda:list(STORE.channels.find({"active":True}).limit(40)))
    await u.message.reply_text("Active channels:\n"+("\n".join(f"{r['_id']} • {r['title'][:60]} • {r.get('access','free')}" for r in rows) or "None. Use /index to add one."))

async def channel_remove(u,c):
    if not admin(u):return
    try:
        if len(c.args)!=1:raise ValueError()
        cid=int(c.args[0])
        if c.bot_data.get("index_running"):
            await u.message.reply_text("Pause or finish the history index first.")
            return
        await work(STORE.remove_channel,cid)
        await u.message.reply_text("Channel disabled. Existing files kept.")
    except (ValueError,IndexError):
        await u.message.reply_text("Use /channelremove -100CHANNEL")

async def vip_admin(u,c):
    if not admin(u):return
    try:
        cmd=u.message.text.split()[0].split("@")[0]
        uid=int(c.args[0])
        if uid<=0 or uid>=2**63:raise ValueError()
        if cmd=="/addvip" and len(c.args)==2:
            await work(STORE.grant,uid,int(c.args[1]))
        elif cmd=="/removevip" and len(c.args)==1:
            await work(STORE.revoke,uid)
        else:raise ValueError()
        await u.message.reply_text("VIP updated in MongoDB.")
    except (ValueError,IndexError):
        await u.message.reply_text("Use /addvip USER_ID DAYS or /removevip USER_ID.")

async def auto_file(u,c):
    m=u.channel_post
    status,media,kind=classify_message(m)
    if status!="supported":return
    channel=await work(STORE.active_channel,m.chat_id)
    if not channel:return
    await authorized(c.bot,m.chat_id)
    cap=(m.caption or "").strip()
    name=getattr(media,"file_name",None) or cap.split("\n",1)[0]
    if name and media.file_id and media.file_unique_id:
        await work(STORE.write,[(name,cap,media.file_id,kind,channel.get("access","free"),media.file_unique_id,media.file_size,thumbnail_file_id(media))],m.chat_id)

async def cleanup(app):
    while True:
        try:
            due=await work(lambda:list(STORE.deletes.find({"due":{"$lte":int(time.time())}}).limit(50)))
            for r in due:
                try:await app.bot.delete_message(r["chat"],r["mid"])
                except (BadRequest,Forbidden):pass
                except RetryAfter as exc:
                    delay=exc.retry_after.total_seconds() if hasattr(exc.retry_after,"total_seconds") else float(exc.retry_after)
                    await asyncio.sleep(min(60,delay+1));break
                except Exception:break
                await work(STORE.deletes.delete_one,{"_id":r["_id"]})
        except asyncio.CancelledError:raise
        except Exception:LOG.warning("Cleanup delayed")
        await asyncio.sleep(15)

async def startup(app):
    try:
        await work(STORE.setup)
    except Exception:
        raise RuntimeError("MongoDB startup failed; check connection and database permissions") from None
    app.bot_data["cleanup_task"]=asyncio.create_task(cleanup(app))
    async def recover():
        await asyncio.sleep(5)
        try:
            from types import SimpleNamespace
            await resume(SimpleNamespace(bot=app.bot,bot_data=app.bot_data))
        except Exception:LOG.warning("Index resume unavailable; use /indexresume")
    app.bot_data["recover_task"]=asyncio.create_task(recover())
    LOG.info("Mongo-only startup ready")

async def shutdown(app):
    tasks=[app.bot_data.get(k) for k in ("resume_task","cleanup_task","recover_task")]
    for t in tasks:
        if t:t.cancel()
    await asyncio.gather(*(t for t in tasks if t),return_exceptions=True)

async def error(u,c):
    LOG.warning("Bot request failed: %s",type(c.error).__name__)
    m=getattr(u,"effective_message",None)
    if m:
        try:await m.reply_text("Service temporarily unavailable. Please try again shortly.")
        except Exception:pass

async def serve(app,base,secret):
    # Preserve Koyeb's existing HTTP health-check routes and secret webhook.
    import hmac
    import re
    import signal
    from aiohttp import web
    from telegram import Update
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,256}",secret):
        raise ValueError("Invalid WEBHOOK_SECRET")
    ready=False
    stop=asyncio.Event()
    async def health(request):
        return web.Response(text="OK" if ready else "Starting",status=200 if ready else 503)
    async def hook(request):
        if not hmac.compare_digest(secret,request.headers.get("X-Telegram-Bot-Api-Secret-Token","")):
            raise web.HTTPForbidden()
        if not ready:raise web.HTTPServiceUnavailable()
        try:
            payload=await request.json()
            if not isinstance(payload,dict) or "update_id" not in payload:raise ValueError()
            update=Update.de_json(payload,app.bot)
        except Exception:raise web.HTTPBadRequest() from None
        try:app.update_queue.put_nowait(update)
        except asyncio.QueueFull:raise web.HTTPServiceUnavailable() from None
        return web.Response(text="OK")
    server=web.Application(client_max_size=2*1024*1024)
    for path in ("/","/health","/healthz"):
        server.router.add_get(path,health)
    server.router.add_post("/telegram",hook)
    from fresh_web import register_routes
    register_routes(server,STORE,app.bot,base)
    runner=web.AppRunner(server,access_log=None,shutdown_timeout=5)
    loop=asyncio.get_running_loop()
    for sig in (signal.SIGTERM,signal.SIGINT):
        loop.add_signal_handler(sig,stop.set)
    initialized=False
    try:
        await app.initialize()
        initialized=True
        await startup(app)
        await app.start()
        await runner.setup()
        await web.TCPSite(runner,"0.0.0.0",int(os.getenv("PORT","8000"))).start()
        for attempt in range(5):
            try:
                await app.bot.set_webhook(url=base+"/telegram",secret_token=secret,drop_pending_updates=False,
                    allowed_updates=["message","callback_query","channel_post"])
                break
            except Exception:
                if attempt==4:raise RuntimeError("Webhook registration failed") from None
                await asyncio.sleep(2**attempt)
        ready=True
        LOG.info("Webhook ready")
        await stop.wait()
    finally:
        ready=False
        await runner.cleanup()
        if app.running:await app.stop()
        await shutdown(app)
        if initialized:await app.shutdown()

def main():
    global STORE
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    STORE=Store()
    app=Application.builder().token(os.environ["BOT_TOKEN"]).updater(None).update_queue(asyncio.Queue(maxsize=256)).concurrent_updates(8).build()
    app.add_error_handler(error)
    for names,handler in [("start",start),(["help","commands"],help_command),("myid",myid),("channels",channels),("channelremove",channel_remove),(["search","movies"],search),("index",index_command),(["indexpause","indexstop","indexcancel","indexresume"],index_control),(["load","status","indexstatus","mongostatus"],status),(["addvip","removevip"],vip_admin)]:
        app.add_handler(CommandHandler(names,handler))
    app.add_handler(CallbackQueryHandler(callback))
    app.add_handler(MessageHandler(filters.UpdateType.CHANNEL_POST,auto_file))
    app.add_handler(MessageHandler(filters.UpdateType.MESSAGE & (filters.TEXT | filters.VIDEO | filters.Document.ALL) & ~filters.COMMAND,incoming))
    base=os.getenv("WEBHOOK_URL","").strip().rstrip("/") or os.getenv("KOYEB_PUBLIC_DOMAIN","").strip().rstrip("/")
    if base and not base.startswith("https://"):base="https://"+base
    if not base or urlparse(base).scheme!="https":raise ValueError("Configure HTTPS WEBHOOK_URL")
    asyncio.run(serve(app,base,os.environ["WEBHOOK_SECRET"]))

if __name__=="__main__":main()
