"""MongoDB-backed opt-in group moderation with the legacy command names."""
import asyncio
import hashlib
import logging
import re
import time
import unicodedata
from datetime import datetime,timezone,timedelta
from collections import OrderedDict,deque
from html import escape

FLAGS=("spam","links","badwords","smart","activity")
DEFAULT_WORDS=("fuck","fucking","motherfucker","madarchod","behenchod","bhosdike")
LINK=re.compile(r"(?i)(?:https?://|tg://|www\.|(?:t|telegram)\.me/|(?:discord\.gg|wa\.me)/|\b[a-z0-9-]+\.(?:com|net|org|in|io|xyz|app|me)(?:\b|/))")
ADMINS=("administrator","creator")
async def work(fn,*args,**kwargs):return await asyncio.to_thread(fn,*args,**kwargs)
def normalize(value):return " ".join(unicodedata.normalize("NFKC",value or "").casefold().split())
def config(store,chat):
    row=store.state.find_one({"_id":"guard:"+str(chat)}) or {}
    return {"enabled":False,**dict.fromkeys(FLAGS,True),"words":list(DEFAULT_WORDS),**row}
def has_bad_word(text,words):
    text=normalize(text)
    return any(re.search(r"(?<!\w)"+re.escape(word)+r"(?!\w)",text) for word in words if word)
def has_link(m,text):
    return bool(LINK.search(text)) or any(e.type in ("url","text_link") for e in tuple(m.entities or ())+tuple(m.caption_entities or ()))
def spam(c,chat,uid,text,now=None):
    now=time.monotonic() if now is None else now
    states=c.bot_data.setdefault("guard_recent",OrderedDict())
    k=(chat,uid)
    recent=states.pop(k,deque(maxlen=8))
    while recent and now-recent[0][0]>8:recent.popleft()
    hashed=hashlib.sha256(normalize(text).encode()).digest() if text.strip() else None
    recent.append((now,hashed));states[k]=recent
    while len(states)>4000:states.popitem(last=False)
    return len(recent)>=6 or (hashed is not None and sum(h==hashed for _,h in recent)>=3)
async def member(bot,chat,uid):
    try:return await bot.get_chat_member(chat,uid)
    except Exception:return None
async def cached_config(store,c,chat):
    cache=c.bot_data.setdefault("guard_cache",OrderedDict())
    now=time.monotonic()
    found=cache.pop(chat,None)
    cfg=found[1] if found and found[0]>now else await work(config,store,chat)
    cache[chat]=(now+15 if not found or found[0]<=now else found[0],cfg)
    while len(cache)>256:cache.popitem(last=False)
    return cfg
def excluded(store,cid):
    import os
    return str(cid) in {os.getenv(k,"").strip() for k in ("LOG_CHANNEL_ID","INDEX_CHANNEL","INDEX_STORAGE_ID")} or bool(store.channels.find_one({"_id":cid}))
async def inspect(store,u,c):
    m=u.effective_message;chat=u.effective_chat;user=u.effective_user
    if not chat or chat.type not in ("group","supergroup") or not user or user.is_bot or getattr(m,"sender_chat",None) or getattr(m,"is_automatic_forward",False):return False
    try:
        cfg=await cached_config(store,c,chat.id)
        if not cfg["enabled"] or await work(excluded,store,chat.id):return False
        text=(m.text or m.caption or "")[:4096]
        violation=(cfg["links"] and has_link(m,text)) or (cfg["badwords"] and has_bad_word(text,cfg["words"])) or (cfg["spam"] and spam(c,chat.id,user.id,text))
        if violation:
            actor=await member(c.bot,chat.id,user.id)
            if actor and actor.status not in ADMINS:
                try:await m.delete()
                except Exception:logging.warning("Group moderation could not delete message")
                return True
        if cfg["activity"] and not text.startswith("/"):
            now=int(time.time())
            await work(store.state.update_one,{"_id":f"activity:{chat.id}:{user.id}:{now//86400}"},{"$inc":{"messages":1},"$set":{"chat":chat.id,"uid":user.id,"day":now//86400,"name":str(user.full_name)[:64],"last_seen":now,"expire_at":datetime.now(timezone.utc)+timedelta(days=100)}},upsert=True)
    except Exception:logging.warning("Group guard unavailable")
    return False
async def command(store,u,c):
    m=u.effective_message;chat=u.effective_chat;user=u.effective_user
    if not chat or chat.type not in ("group","supergroup") or not user or getattr(m,"sender_chat",None):return
    if await work(excluded,store,chat.id):return
    actor=await member(c.bot,chat.id,user.id)
    if not actor or actor.status not in ADMINS:
        await m.reply_text("Only this group's administrators can use this command.");return
    cmd=m.text.split()[0].split("@")[0].lower()
    args=list(c.args or [])
    key={"_id":"guard:"+str(chat.id)}
    cfg=await work(config,store,chat.id)
    if cmd=="/groupguard":
        if args:
            field="enabled" if len(args)==1 else args[0].lower()
            value=args[-1].lower()
            if len(args)>2 or field not in ("enabled",*FLAGS) or value not in ("on","off"):
                await m.reply_text("Use /groupguard on|off or /groupguard spam|links|badwords|smart|activity on|off.");return
            await work(store.state.update_one,key,{"$set":{field:value=="on"}},upsert=True)
            c.bot_data.get("guard_cache",{}).pop(chat.id,None)
            cfg[field]=value=="on"
        await m.reply_text("🛡 JK • GROUP GUARD\n\n"+"\n".join(f"{k.title()}: {'ON' if cfg[k] else 'OFF'}" for k in ("enabled",*FLAGS))+"\n\n/groupbad add|remove WORD\n/grouptop • /groupinactive [DAYS]\n/groupmod warn|mute|unmute|ban|unban")
        return
    if cmd=="/groupbad":
        if not args or args[0].lower()=="list":await m.reply_text("Blocked words: "+(", ".join(cfg["words"]) or "None"));return
        action=args[0].lower();word=normalize(" ".join(args[1:]))
        if action not in ("add","remove") or not 1<=len(word)<=40 or not re.search(r"\w",word):
            await m.reply_text("Use /groupbad add WORD or /groupbad remove WORD.");return
        words=cfg["words"]
        if action=="add" and word not in words and len(words)<100:words.append(word)
        if action=="remove":words=[x for x in words if x!=word]
        await work(store.state.update_one,key,{"$set":{"words":words}},upsert=True)
        c.bot_data.get("guard_cache",{}).pop(chat.id,None)
        await m.reply_text("✅ Blocked-word list updated.");return
    if cmd in ("/grouptop","/groupinactive"):
        if not cfg["enabled"] or not cfg["activity"]:await m.reply_text("Enable group guard and activity tracking first.");return
        now=int(time.time())
        match={"chat":chat.id,"_id":{"$regex":"^activity:"}}
        if cmd=="/grouptop":
            match["day"]={"$gte":now//86400-6}
            pipeline=[{"$match":match},{"$group":{"_id":"$uid","name":{"$max":"$name"},"count":{"$sum":"$messages"}}},{"$sort":{"count":-1}},{"$limit":10}]
            rows=await work(lambda:list(store.state.aggregate(pipeline,maxTimeMS=5000)))
            text=["🏆 Top active members • last 7 UTC days"]+[f"{i}. {r['name']} — {r['count']} messages" for i,r in enumerate(rows,1)]
        else:
            try:days=int(args[0]) if args else 7
            except ValueError:days=0
            if not 1<=days<=90:await m.reply_text("Use /groupinactive [1–90 days].");return
            pipeline=[{"$match":match},{"$group":{"_id":"$uid","name":{"$max":"$name"},"last":{"$max":"$last_seen"}}},{"$match":{"last":{"$lt":now-days*86400}}},{"$sort":{"last":1}},{"$limit":20}]
            rows=await work(lambda:list(store.state.aggregate(pipeline,maxTimeMS=5000)))
            text=[f"💤 Observed inactive members • {days}+ days"]
            for r in rows:
                target=await member(c.bot,chat.id,r["_id"])
                if target and (target.status in ("creator","administrator","member") or (target.status=="restricted" and target.is_member)):
                    text.append(f"{r['name']} — {(now-r['last'])//86400} days")
            text.append("Only observed current members, not a complete roster.")
        await m.reply_text("\n".join(text) if rows else text[0]+"\nNo activity data yet.");return
    if cmd!="/groupmod":return
    action=args[0].lower() if args else ""
    if action not in ("warn","mute","unmute","ban","unban"):
        await m.reply_text("Reply to a member: /groupmod warn|mute|unmute|ban|unban");return
    target_user=getattr(getattr(m,"reply_to_message",None),"from_user",None)
    uid=getattr(target_user,"id",None)
    if action=="unban" and not uid and len(args)==2 and args[1].isdigit() and len(args[1])<=18:uid=int(args[1])
    if not uid or uid==user.id:await m.reply_text("Reply to a human member.");return
    target=await member(c.bot,chat.id,uid)
    if not target or target.status in ADMINS or target.user.is_bot:
        await m.reply_text("Administrator/bot protection: target unavailable or protected.");return
    if action=="warn":
        from pymongo import ReturnDocument
        row=await work(store.state.find_one_and_update,{"_id":f"warning:{chat.id}:{uid}"},{"$inc":{"count":1}},upsert=True,return_document=ReturnDocument.AFTER)
        await m.reply_text(f"⚠️ Warning recorded • total: {row['count']}. No automatic ban.");return
    if actor.status!="creator" and not getattr(actor,"can_restrict_members",False):await m.reply_text("You need Restrict Members permission.");return
    try:
        if action=="mute":
            from telegram import ChatPermissions
            if chat.type!="supergroup":raise ValueError()
            await c.bot.restrict_chat_member(chat.id,uid,permissions=ChatPermissions(can_send_messages=False,can_send_audios=False,can_send_documents=False,can_send_photos=False,can_send_videos=False,can_send_video_notes=False,can_send_voice_notes=False,can_send_polls=False,can_send_other_messages=False,can_add_web_page_previews=False),until_date=int(time.time())+600,use_independent_chat_permissions=True)
        elif action=="unmute":
            if chat.type!="supergroup" or target.status!="restricted":raise ValueError()
            permissions=(await c.bot.get_chat(chat.id)).permissions
            if not permissions:raise ValueError()
            await c.bot.restrict_chat_member(chat.id,uid,permissions=permissions,use_independent_chat_permissions=True)
        elif action=="ban":await c.bot.ban_chat_member(chat.id,uid)
        else:await c.bot.unban_chat_member(chat.id,uid,only_if_banned=True)
        await m.reply_text("✅ "+action.title()+" completed."+(" (10 minutes)" if action=="mute" else ""))
    except Exception:await m.reply_text("Action failed. Check group administrator permissions.")
