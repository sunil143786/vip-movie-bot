"""Opt-in, per-group moderation and activity reports. No message bodies stored."""
import hashlib
import logging
import re
import time
import unicodedata
from collections import OrderedDict, deque
from html import escape

DEFAULT_WORDS=("fuck","fucking","motherfucker","madarchod","behenchod","bhosdike")
FLAGS=("spam","links","badwords","smart","activity")
DEFAULT=(False,True,True,True,True,True,list(DEFAULT_WORDS))
GROUPS=("group","supergroup")
LINK=re.compile(r"(?i)(?:https?://|tg://|www\.|(?:t|telegram)\.me/|(?:discord\.gg|wa\.me)/|\b[a-z0-9-]+\.(?:com|net|org|in|io|xyz|app|me)(?:\b|/))")
ADMIN_STATUSES=("administrator","creator")
BACKUP_TABLES=("group_guard_settings","group_guard_activity","group_guard_warnings")


def setup(sql):
    sql("CREATE TABLE IF NOT EXISTS group_guard_settings (chat BIGINT PRIMARY KEY, enabled BOOLEAN NOT NULL DEFAULT FALSE, spam BOOLEAN NOT NULL DEFAULT TRUE, links BOOLEAN NOT NULL DEFAULT TRUE, badwords BOOLEAN NOT NULL DEFAULT TRUE, smart BOOLEAN NOT NULL DEFAULT TRUE, activity BOOLEAN NOT NULL DEFAULT TRUE, words TEXT[] NOT NULL DEFAULT ARRAY['fuck','fucking','motherfucker','madarchod','behenchod','bhosdike'])")
    sql("CREATE TABLE IF NOT EXISTS group_guard_activity (chat BIGINT NOT NULL, uid BIGINT NOT NULL, day BIGINT NOT NULL, name TEXT NOT NULL, messages INTEGER NOT NULL DEFAULT 1, last_seen BIGINT NOT NULL, PRIMARY KEY(chat,uid,day))")
    sql("CREATE INDEX IF NOT EXISTS group_guard_activity_day ON group_guard_activity(day)")
    sql("CREATE TABLE IF NOT EXISTS group_guard_warnings (chat BIGINT NOT NULL, uid BIGINT NOT NULL, count INTEGER NOT NULL DEFAULT 1, updated BIGINT NOT NULL, PRIMARY KEY(chat,uid))")


def normalize(value):
    return " ".join(unicodedata.normalize("NFKC",value or "").casefold().split())


def settings_cache(c):
    return c.bot_data.setdefault("guard_settings_cache",OrderedDict())


async def settings(c,db,chat,excluded):
    if chat in excluded:
        return None
    cache=settings_cache(c)
    now=time.monotonic()
    cached=cache.get(chat)
    if cached and cached[0]>now:
        cache.move_to_end(chat)
        return cached[1]
    rows=await db("SELECT g.enabled,g.spam,g.links,g.badwords,g.smart,g.activity,g.words FROM (SELECT %s::bigint AS chat) x LEFT JOIN group_guard_settings g ON g.chat=x.chat WHERE NOT EXISTS(SELECT 1 FROM index_channels WHERE id=x.chat)",(chat,))
    result=None if not rows else DEFAULT if rows[0][0] is None else tuple(rows[0])
    cache[chat]=(now+15,result)
    while len(cache)>256:
        cache.popitem(last=False)
    return result


def smart_enabled(c,chat):
    cached=getattr(c,"bot_data",{}).get("guard_settings_cache",{}).get(chat)
    return bool(cached and cached[0]>time.monotonic() and cached[1] and cached[1][0] and cached[1][4])


def has_link(message,text):
    if LINK.search(text):
        return True
    return any(getattr(e,"type",None) in ("url","text_link")
               for e in tuple(getattr(message,"entities",None) or ())+tuple(getattr(message,"caption_entities",None) or ()))


def has_bad_word(text,words):
    value=normalize(text)
    return any(re.search(r"(?<!\w)"+re.escape(word)+r"(?!\w)",value) for word in words if word)


def spam(c,chat,uid,text,now=None):
    now=time.monotonic() if now is None else now
    states=c.bot_data.setdefault("guard_recent",OrderedDict())
    while states and (len(states)>=4000 or now-next(iter(states.values()))[-1][0]>60):
        states.popitem(last=False)
    key=(chat,uid)
    recent=states.setdefault(key,deque(maxlen=8))
    while recent and now-recent[0][0]>8:
        recent.popleft()
    hashed=hashlib.sha256(normalize(text).encode()).digest() if text.strip() else None
    recent.append((now,hashed))
    states.move_to_end(key)
    return len(recent)>=6 or (hashed is not None and sum(h==hashed for _,h in recent)>=3)


async def member(bot,chat,uid):
    try:
        return await bot.get_chat_member(chat,uid)
    except Exception:
        return None


def present(m):
    return bool(m and (m.status in ("creator","administrator","member") or (m.status=="restricted" and getattr(m,"is_member",False))))


def clean_name(user):
    return " ".join(str(getattr(user,"full_name",None) or getattr(user,"first_name",None) or "Member").split())[:64]


async def inspect(u,c,db,excluded):
    """Return True for a violating message; stop search even if deletion fails."""
    chat=u.effective_chat
    user=u.effective_user
    m=u.effective_message
    if not chat or chat.type not in GROUPS or not user or getattr(user,"is_bot",False) or getattr(m,"sender_chat",None) or getattr(m,"is_automatic_forward",False):
        return False
    try:
        config=await settings(c,db,chat.id,excluded)
        if not config or not config[0]:
            return False
        _,flood,links,bad,_,activity,words=config
        text=(getattr(m,"text",None) or getattr(m,"caption",None) or "")[:4096]
        edited=bool(getattr(u,"edited_message",None))
        commanded=bool(re.match(r"^/[a-zA-Z]",text))
        violation=("link" if links and has_link(m,text) else "bad word" if bad and has_bad_word(text,words)
                   else "spam" if flood and not edited and spam(c,chat.id,user.id,text) else None)
        if violation:
            actor=await member(c.bot,chat.id,user.id)
            # If permissions cannot be checked, fail open; never delete admins.
            if actor is not None and actor.status not in ADMIN_STATUSES:
                try:
                    await c.bot.delete_message(chat_id=chat.id,message_id=m.message_id)
                except Exception:
                    logging.warning("Group moderation could not delete message")
                return True
        if activity and not edited and not commanded:
            now=int(time.time())
            await db("INSERT INTO group_guard_activity(chat,uid,day,name,messages,last_seen) VALUES (%s,%s,%s,%s,1,%s) ON CONFLICT(chat,uid,day) DO UPDATE SET messages=group_guard_activity.messages+1,last_seen=GREATEST(group_guard_activity.last_seen,EXCLUDED.last_seen),name=EXCLUDED.name",
                     (chat.id,user.id,now//86400,clean_name(user),now))
    except Exception:
        logging.warning("Group guard check unavailable")
    return False


async def command(u,c,db,excluded):
    m=u.effective_message
    chat=u.effective_chat
    user=u.effective_user
    if not chat or chat.type not in GROUPS or not user or getattr(m,"sender_chat",None):
        return
    cmd=m.text.split()[0].split("@")[0].lower()
    args=list(c.args or [])
    if chat.id in excluded or await db("SELECT 1 FROM index_channels WHERE id=%s",(chat.id,)):
        return
    actor=await member(c.bot,chat.id,user.id)
    if not actor or actor.status not in ADMIN_STATUSES:
        await m.reply_text("Only this group's administrators can use this command.")
        return
    config=await settings(c,db,chat.id,excluded)
    if not config:
        return
    if cmd=="/groupguard":
        if args:
            if len(args)==1 and args[0].lower() in ("on","off"):
                column="enabled"; enabled=args[0].lower()=="on"
            elif len(args)==2 and args[0].lower() in FLAGS and args[1].lower() in ("on","off"):
                column=args[0].lower(); enabled=args[1].lower()=="on"
            else:
                await m.reply_text("Use /groupguard on|off or /groupguard spam|links|badwords|smart|activity on|off.")
                return
            await db(f"INSERT INTO group_guard_settings(chat,{column}) VALUES (%s,%s) ON CONFLICT(chat) DO UPDATE SET {column}=EXCLUDED.{column}",(chat.id,enabled))
            settings_cache(c).pop(chat.id,None)
            config=list(config)
            config[0 if column=="enabled" else FLAGS.index(column)+1]=enabled
        text=["🛡 JK • GROUP GUARD","━━━━━━━━━━━━━━━━",f"Protection: {'ON' if config[0] else 'OFF'}"]
        text.extend(f"{name.title()}: {'ON' if enabled else 'OFF'}" for name,enabled in zip(FLAGS,config[1:6]))
        text.extend(["","/groupguard on — enable tools","/groupguard FEATURE on|off","/groupbad add|remove WORD","/grouptop • /groupinactive [DAYS]","/groupmod warn|mute|unmute|ban|unban (reply to member)","Activity counts only observed messages, not message contents."])
        await m.reply_text("\n".join(text))
        return
    if cmd=="/groupbad":
        if not args or args[0].lower()=="list":
            await m.reply_text("Blocked words: "+(", ".join(config[6]) or "None"))
            return
        action=args[0].lower()
        word=normalize(" ".join(args[1:]))
        if action not in ("add","remove") or not word or len(word)>40 or not re.search(r"\w",word):
            await m.reply_text("Use /groupbad add WORD, /groupbad remove WORD or /groupbad list.")
            return
        if action=="add":
            await db("INSERT INTO group_guard_settings(chat,words) VALUES (%s,ARRAY(SELECT DISTINCT unnest(array_append(ARRAY['fuck','fucking','motherfucker','madarchod','behenchod','bhosdike'],%s)))) ON CONFLICT(chat) DO UPDATE SET words=CASE WHEN NOT %s=ANY(group_guard_settings.words) AND cardinality(group_guard_settings.words)<100 THEN array_append(group_guard_settings.words,%s) ELSE group_guard_settings.words END",(chat.id,word,word,word))
        else:
            await db("INSERT INTO group_guard_settings(chat,words) VALUES (%s,array_remove(ARRAY['fuck','fucking','motherfucker','madarchod','behenchod','bhosdike'],%s)) ON CONFLICT(chat) DO UPDATE SET words=array_remove(group_guard_settings.words,%s)",(chat.id,word,word))
        settings_cache(c).pop(chat.id,None)
        await m.reply_text("✅ Blocked-word list updated (maximum 100 words).")
        return
    if cmd in ("/grouptop","/groupinactive"):
        if not config[0] or not config[5]:
            await m.reply_text("Enable group guard and activity tracking first.")
            return
        now=int(time.time())
        if cmd=="/grouptop":
            rows=await db("SELECT uid,MAX(name),SUM(messages) FROM group_guard_activity WHERE chat=%s AND day>=%s GROUP BY uid ORDER BY SUM(messages) DESC,uid LIMIT 10",(chat.id,now//86400-6))
            text=["🏆 Top active members • last 7 UTC days"]
            for i,(uid,name,count) in enumerate(rows,1):
                text.append(f'{i}. <a href="tg://user?id={uid}">{escape(name)}</a> — {count} messages')
        else:
            try:
                days=int(args[0]) if args else 7
                if not 1<=days<=90: raise ValueError()
            except ValueError:
                await m.reply_text("Use /groupinactive [1–90 days]."); return
            rows=await db("SELECT uid,MAX(name),MAX(last_seen) FROM group_guard_activity WHERE chat=%s GROUP BY uid HAVING MAX(last_seen)<%s ORDER BY MAX(last_seen) LIMIT 20",(chat.id,now-days*86400))
            text=[f"💤 Observed inactive members • {days}+ days"]
            for uid,name,last in rows:
                target=await member(c.bot,chat.id,uid)
                if present(target):
                    text.append(f'<a href="tg://user?id={uid}">{escape(name)}</a> — {(now-last)//86400} days')
            if len(text)==1:
                text.append("No observed inactive members found.")
            text.append("Only previously observed current members; not a complete group roster.")
        if len(text)==1:
            text.append("No activity data yet.")
        await m.reply_text("\n".join(text),parse_mode="HTML")
        return
    if cmd!="/groupmod":
        return
    if not args or args[0].lower() not in ("warn","mute","unmute","ban","unban"):
        await m.reply_text("Reply to a member using /groupmod warn|mute|unmute|ban|unban. For unban use /groupmod unban USER_ID.")
        return
    action=args[0].lower()
    target_user=getattr(getattr(m,"reply_to_message",None),"from_user",None)
    uid=getattr(target_user,"id",None)
    if action=="unban" and not uid and len(args)==2 and args[1].isascii() and args[1].isdigit() and len(args[1])<=18:
        uid=int(args[1])
    if not uid or uid==user.id or getattr(target_user,"is_bot",False) or uid==getattr(c.bot,"id",None):
        await m.reply_text("Reply to a human member (not yourself or a bot).")
        return
    target=await member(c.bot,chat.id,uid)
    if not target or target.status in ADMIN_STATUSES or getattr(getattr(target,"user",None),"is_bot",False):
        await m.reply_text("Administrator protection: target unavailable or protected.")
        return
    if action!="warn" and (actor.status!="creator" and not getattr(actor,"can_restrict_members",False)):
        await m.reply_text("You need Restrict Members permission.")
        return
    if action=="warn":
        rows=await db("INSERT INTO group_guard_warnings(chat,uid,count,updated) VALUES (%s,%s,1,%s) ON CONFLICT(chat,uid) DO UPDATE SET count=group_guard_warnings.count+1,updated=EXCLUDED.updated RETURNING count",(chat.id,uid,int(time.time())))
        await m.reply_text(f"⚠️ Warning recorded • total: {rows[0][0] if rows else 1}. No automatic ban.")
        return
    try:
        if action=="mute":
            if chat.type!="supergroup":
                await m.reply_text("Mute requires a supergroup."); return
            from telegram import ChatPermissions
            await c.bot.restrict_chat_member(chat.id,uid,permissions=ChatPermissions(can_send_messages=False,can_send_audios=False,can_send_documents=False,can_send_photos=False,can_send_videos=False,can_send_video_notes=False,can_send_voice_notes=False,can_send_polls=False,can_send_other_messages=False,can_add_web_page_previews=False),until_date=int(time.time())+600,use_independent_chat_permissions=True)
        elif action=="unmute":
            if chat.type!="supergroup" or target.status!="restricted":
                await m.reply_text("Only restricted supergroup members can be unmuted."); return
            permissions=(await c.bot.get_chat(chat.id)).permissions
            if not permissions:
                await m.reply_text("Group permissions unavailable."); return
            await c.bot.restrict_chat_member(chat.id,uid,permissions=permissions,use_independent_chat_permissions=True)
        elif action=="ban":
            await c.bot.ban_chat_member(chat.id,uid)
        elif action=="unban":
            await c.bot.unban_chat_member(chat.id,uid,only_if_banned=True)
        await m.reply_text("✅ "+action.title()+" completed." + (" (10 minutes)" if action=="mute" else ""))
    except Exception:
        await m.reply_text("Action failed. Give the bot the required group admin permissions.")
