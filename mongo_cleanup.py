"""Durable chat cleanup with safe exclusions and independent group-search expiry."""
import asyncio
import functools
import logging
import os
import time
from contextvars import ContextVar

import mongo_features as mf

_KEEP = ContextVar("keep_welcome", default=False)
GENERAL = "private"  # existing Mongo queue kind; applies to general chat cleanup
GROUP_SEARCH = "group"
CONTENT = ("text","photo","video","document","audio","voice","animation",
           "video_note","sticker","contact","location","venue","poll","dice","game")

def keep_welcome(fn):
    @functools.wraps(fn)
    async def wrapped(*args,**kwargs):
        marker=_KEEP.set(True)
        try:return await fn(*args,**kwargs)
        finally:_KEEP.reset(marker)
    return wrapped

def excluded(store,chat_id):
    if str(chat_id) in {os.getenv(k,"").strip() for k in ("LOG_CHANNEL_ID","INDEX_CHANNEL","INDEX_STORAGE_ID")}:
        return True
    return chat_id<0 and bool(store.channels.find_one({"_id":chat_id},{"_id":1}))

def valid(message):
    chat=getattr(message,"chat",None)
    return (getattr(chat,"type",None) in ("private","group","supergroup") and
            isinstance(getattr(chat,"id",None),int) and
            isinstance(getattr(message,"message_id",None),int) and message.message_id>0)

def human(message):
    author=getattr(message,"from_user",None)
    return bool(author and not getattr(author,"is_bot",False) and
                not getattr(message,"sender_chat",None) and not getattr(message,"is_automatic_forward",False))

def general_queue(store,message,incoming=False):
    if not valid(message):return
    chat=message.chat
    if incoming:
        if not human(message) or getattr(message,"successful_payment",None) or getattr(message,"refunded_payment",None):return
        if not any(getattr(message,k,None) for k in CONTENT):return
        if chat.type=="private" and getattr(message,"dice",None):return
        # New Mongo groups have never opted into deletion of arbitrary member chatter.
        if chat.type!="private":return
    if excluded(store,chat.id):return
    enabled,minutes=mf.cleanup_policy(mf.settings(store))
    rows=getattr(getattr(message,"reply_markup",None),"inline_keyboard",()) or ()
    delivered_file=not incoming and any((getattr(b,"callback_data","") or "").startswith("extra:save:") for row in rows for b in row)
    if enabled:store.schedule_delete(chat.id,message.message_id,int(time.time())+(600 if delivered_file else minutes*60),GENERAL)

async def queue(store,message,incoming=False):
    try:await asyncio.to_thread(general_queue,store,message,incoming)
    except Exception:logging.warning("Chat auto-delete scheduling failed")

def incoming_handler(store):
    async def handler(u,c):
        await queue(store,getattr(u,"message",None),True)
    return handler

def make_bot(token,store,base_class=None):
    if base_class is None:
        from telegram.ext import ExtBot
        base_class=ExtBot
    class CleanupBot(base_class):
        __slots__=()
    def wrap(method):
        async def send(self,*args,**kwargs):
            message=await getattr(super(CleanupBot,self),method)(*args,**kwargs)
            # Keep welcome, active index controls, payment-approval controls and
            # invoices out of automatic deletion; the log channel is also excluded.
            if _KEEP.get() and getattr(message.chat,"type",None)=="private":return message
            rows=getattr(getattr(message,"reply_markup",None),"inline_keyboard",()) or ()
            callbacks=[getattr(b,"callback_data","") or "" for row in rows for b in row]
            if any(v.startswith(("ixctl:","ix:","pay:approve:","pay:reject:","pay:webapprove:","pay:webreject:")) for v in callbacks):
                return message
            await queue(store,message)
            return message
        return send
    for method in ("send_message","send_photo","send_video","send_document","send_voice",
                   "send_audio","send_animation","send_sticker","send_video_note"):
        setattr(CleanupBot,method,wrap(method))
    return CleanupBot(token=token)

async def group_search(store,query,result):
    if not valid(query) or not valid(result) or query.chat.type not in ("group","supergroup") or result.chat.id!=query.chat.id:return
    chat=query.chat.id
    try:
        if await asyncio.to_thread(excluded,store,chat):return
        now=int(time.time())
        await asyncio.to_thread(store.schedule_delete,chat,result.message_id,now+600,GROUP_SEARCH)
        if not human(query) or query.message_id==result.message_id:return
        await asyncio.to_thread(store.schedule_delete,chat,query.message_id,now,GROUP_SEARCH)
        try:await query.delete()
        except Exception:return  # due-now record survives until retry
        await asyncio.to_thread(store.deletes.delete_one,{"_id":f"{chat}:{query.message_id}","kind":GROUP_SEARCH})
    except Exception:logging.warning("Group search cleanup delayed")

async def drain(store,bot):
    from telegram.error import BadRequest,Forbidden,RetryAfter
    rows=await asyncio.to_thread(lambda:list(store.deletes.find({"due":{"$lte":int(time.time())}}).sort("due",1).limit(50)))
    enabled,_=mf.cleanup_policy(await asyncio.to_thread(mf.settings,store))
    for r in rows:
        if not await asyncio.to_thread(excluded,store,r["chat"]) and (enabled or r.get("kind")==GROUP_SEARCH):
            try:await bot.delete_message(r["chat"],r["mid"])
            except (BadRequest,Forbidden):pass
            except RetryAfter as exc:
                delay=exc.retry_after.total_seconds() if hasattr(exc.retry_after,"total_seconds") else float(exc.retry_after)
                await asyncio.sleep(min(60,delay+1));break
            except Exception:continue
        await asyncio.to_thread(store.deletes.delete_one,{"_id":r["_id"],"due":r["due"]})

async def cleanup(store,app):
    while True:
        try:await drain(store,app.bot)
        except asyncio.CancelledError:raise
        except Exception:logging.warning("Cleanup delayed")
        await asyncio.sleep(15)

async def recover_index(resume,context,continuous=False):
    """Retry transient startup failures without reactivating paused/stopped jobs."""
    await asyncio.sleep(5)
    while True:
        try:
            await resume(context)
            if not continuous:return
            await asyncio.sleep(120)
        except asyncio.CancelledError:raise
        except Exception as exc:
            kind=type(exc).__name__
            code=getattr(exc,"code",None)
            if isinstance(code,int):kind+=f" (code {code})"
            logging.warning("Index startup resume waiting for channel/database access: %s",kind,
                            extra={"jk_error_kind":kind,"jk_error_stage":"recover_index"})
            await asyncio.sleep(30)
