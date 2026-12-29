"""Mongo-native private admin catalogue posts. Only existing authorized files."""
import asyncio
import secrets
import time
from html import escape
from mongo_catalog import mongo_filter
"""Local catalogue metadata; never requests external movie information."""
import re

SAMPLE_LIMIT = 200
MEDIA_WHERE = " AND file_id IS NOT NULL AND file_id<>'' AND kind IN ('video','document')"
LANGUAGES = ("Hindi", "English", "Tamil", "Telugu", "Kannada", "Malayalam", "Bengali", "Marathi", "Gujarati", "Punjabi", "Japanese", "Korean", "Dual Audio", "Multi Audio")
SEASON_RE = re.compile(r"(?<![A-Za-z0-9])(?:season[ ._-]*|s)0*(\d{1,2})(?=e\d|[^0-9A-Za-z]|$)", re.I)
EPISODE_RE = re.compile(r"(?<![A-Za-z0-9])(?:s\d{1,2})?(?:episode[ ._-]*|ep[ ._-]*|e)0*(\d{1,3})(?![A-Za-z0-9])", re.I)
YEAR_RE = re.compile(r"(?<![A-Za-z0-9])(?:19\d{2}|20\d{2})(?![A-Za-z0-9])")
QUALITY_RE = re.compile(r"(?<![A-Za-z0-9])(?:240p|360p|480p|540p|720p|960p|1080p|1440p|2160p|4320p|[2458]k|fhd)(?![A-Za-z0-9])", re.I)
FORMATS = (("WEB-DL", r"web[ ._-]*dl"), ("WEBRip", r"web[ ._-]*rip"), ("Blu-ray", r"blu[ ._-]*ray|bdrip|brrip"), ("HDRip", r"hd[ ._-]*rip"), ("HDTC", r"hdtc"), ("HDTS", r"hdts"))

def has_tag(value, pattern):
    return re.search(r"(?<![A-Za-z0-9])(?:" + pattern + r")(?![A-Za-z0-9])", value, re.I) is not None

def display_title(title):
    """Separate an explicitly requested season/episode from the title."""
    title = " ".join(str(title).split())
    match = SEASON_RE.search(title)
    if match and match.start()>0:
        tail = title[match.end():].strip()
        if not tail or EPISODE_RE.fullmatch(title[match.start():]) or EPISODE_RE.fullmatch(tail):
            return title[:match.start()].strip(" ._-()[]"), match.group(1)
    return title, None

def _joined(values, limit=6):
    seq=list(values)
    return " • ".join(str(v) for v in seq[:limit]) + (f" • +{len(seq)-limit} more" if len(seq)>limit else "")

def year_tags(names):
    return sorted({match.group() for name in names for match in YEAR_RE.finditer(str(name or "")[:1000])})

def fields(title, year, names):
    """Return only labels supported by the requested title or actual filename tags."""
    main, requested_season = display_title(title)
    values = [str(name or "")[:1000] for name in names]
    # The input title supplies only its explicit year/season; all other tags
    # come from filenames, not guesses about the underlying movie.
    detail = []
    if year: detail.append(("📅 Year", year))
    else:
        years=year_tags(values)
        if years: detail.append(("📅 Year" if len(years)==1 else "📅 Years", _joined(years)))
    seasons=sorted({int(match.group(1)) for name in values for match in SEASON_RE.finditer(name)})
    if requested_season: detail.append(("📺 Season", str(int(requested_season))))
    elif seasons: detail.append(("📺 Season tags", _joined(seasons)))
    episodes=sorted({int(match.group(1)) for name in values for match in EPISODE_RE.finditer(name)})
    if episodes: detail.append(("🎞 Episode tags", _joined(episodes)))
    langs=[label for label in LANGUAGES if any(has_tag(name, re.escape(label) if " " not in label else label.replace(" ", "[ ._-]*")) for name in values)]
    if langs: detail.append(("🌐 Language", _joined(langs)))
    quality={match.group().lower() for name in values for match in QUALITY_RE.finditer(name)}
    if quality:
        order=("240p","360p","480p","540p","720p","960p","1080p","fhd","1440p","2k","2160p","4k","5k","4320p","8k")
        detail.append(("✨ Quality", _joined(v.upper() if v.endswith("k") or v=="fhd" else v for v in order if v in quality)))
    formats=[label for label,pattern in FORMATS if any(has_tag(name,pattern) for name in values)]
    if formats: detail.append(("🎥 Format", _joined(formats)))
    return main, detail


TOKEN_RE=re.compile(r"[a-f0-9]{24}")
def normalize_title(value):
    value=" ".join(value.split()).strip()
    if not 1<=len(value)<=150 or not re.search(r"[^\W_]",value):
        raise ValueError("Enter a movie or series title (1–150 characters).")
    # Explicit release year at the end; titles consisting of a year remain valid.
    year_match=re.search(r"\s+[\[(]?(19\d{2}|20\d{2})[\])]?$",value)
    year=year_match.group(1) if year_match else None
    title=value[:year_match.start()].strip() if year else value
    if not title: raise ValueError("Enter a title before the year.")
    return title,year,title+(" "+year if year else "")


def caption(title,year,names,matches):
    main,details=fields(title,year,names)
    if not year and not year_tags(names):
        details.insert(0,("📅 Year","Not specified"))
    heading=f"🎬 <b>Title:</b> <b>{escape(main.upper()[:150])}</b>"
    lines=["<b>💎 VIP CINEMA COLLECTION</b>",heading]
    lines.extend(f"{label}: <b>{escape(str(value))}</b>" for label,value in details)
    lines.append(f"📂 <b>Available files:</b> {matches}")
    if not matches:lines.append("No matching files in the catalogue yet.")
    elif names:
        source="File details from catalogue filenames"
        if matches>SAMPLE_LIMIT:source+=f" (latest {SAMPLE_LIMIT} matches)"
        lines.append(f"<i>{source}.</i>")
    return lines[0]+"\n\n"+"\n".join(lines[1:])


def post_url(username,token):
    return f"https://t.me/{username}?start=post_{token}"


def channel_reference(value):
    value=value.strip()
    if re.fullmatch(r"-100[0-9]{5,15}",value):
        channel_id=int(value)
        if abs(channel_id)<2**52:return channel_id
    value=re.sub(r"^https://t\.me/","@",value,flags=re.I).rstrip("/")
    if re.fullmatch(r"@[A-Za-z][A-Za-z0-9_]{3,31}",value):return value
    raise ValueError("Send a channel ID (-100…) or public @channelusername. Private invite links are not channel IDs.")


def may_post(member):
    status=getattr(member,"status",None)
    return status=="creator" or (status=="administrator" and getattr(member,"can_post_messages",False) is True)


async def checked_channel(bot,target,uid):
    chat=await bot.get_chat(target)
    if getattr(chat,"type",None)!="channel":
        raise ValueError("Choose a Telegram channel, not a group or a private chat.")
    bot_member=await bot.get_chat_member(chat.id,bot.id)
    if not may_post(bot_member):
        raise ValueError("Add the bot as a channel admin with Post Messages permission.")
    user_member=await bot.get_chat_member(chat.id,uid)
    if not may_post(user_member):
        raise ValueError("You must be allowed to post in this channel as an administrator.")
    return chat



def lookup(store,token):
    if not TOKEN_RE.fullmatch(token or ""):return None
    row=store.state.find_one({"_id":"post:"+token},{"query":1})
    return row.get("query") if row else None

def snapshot(store,query):
    match=mongo_filter("all",query,{},True)
    total=store.files.count_documents(match,maxTimeMS=5000)
    rows=list(store.files.find(match,{"name":1}).sort("_id",-1).limit(SAMPLE_LIMIT).max_time_ms(5000))
    return total,[r["name"] for r in rows]

def buttons(username,token,draft=False):
    from telegram import InlineKeyboardButton as B,InlineKeyboardMarkup as M
    rows=[[B("📥 GET FILE",url=post_url(username,token))],
          [B("💎 GET PREMIUM",url=f"https://t.me/{username}?start=premium")]]
    if draft:rows.append([B("📢 POST TO CHANNEL",callback_data=f"postpub:{token}")])
    return M(rows)

async def create(store,m,c,value):
    try:title,year,query=normalize_title(value)
    except ValueError as exc:await m.reply_text(str(exc));return
    total,names=await asyncio.to_thread(snapshot,store,query)
    token=secrets.token_hex(12)
    text=caption(title,year,names,total)+f'\n\n<a href="{escape(post_url(c.bot.username,token),quote=True)}">📥 Get File</a>'
    await asyncio.to_thread(store.state.insert_one,{"_id":"post:"+token,"query":query,"text":text,"created":int(time.time())})
    await m.reply_text(text,parse_mode="HTML",reply_markup=buttons(c.bot.username,token,True),disable_web_page_preview=True)

async def command(store,u,c):
    if c.user_data.get("index_wizard"):await u.effective_message.reply_text("Finish the index request or /indexcancel first.");return
    c.user_data.pop("post_input",None)
    if c.args:await create(store,u.effective_message,c," ".join(c.args))
    else:
        c.user_data["post_input"]={"stage":"title","until":time.monotonic()+300}
        await u.effective_message.reply_text("🎬 Send movie or series title, optionally year. /start cancels.")

async def prompt(m,s):
    from telegram import InlineKeyboardButton as B,InlineKeyboardMarkup as M
    if s["stage"]=="channel":
        await m.reply_text("📢 Send channel ID or @username. Bot and you must have posting permission.",reply_markup=M([[B("Cancel",callback_data="postcancel:"+s["nonce"])]]))
    else:
        await m.reply_text(f"📢 Confirm post to {s['title']} ({s['target']})",reply_markup=M([[B("✅ CONFIRM POST",callback_data="postconfirm:"+s["nonce"])],[B("✏️ CHANGE CHANNEL",callback_data="postchange:"+s["nonce"])],[B("Cancel",callback_data="postcancel:"+s["nonce"])]]))

async def input_text(store,u,c):
    s=c.user_data.get("post_input")
    if not s:return False
    m=u.effective_message
    if s["until"]<=time.monotonic():
        c.user_data.pop("post_input",None)
        return False
    if s["stage"]=="title":
        c.user_data.pop("post_input",None)
        await create(store,m,c,m.text or "")
    elif s["stage"]=="channel":
        try:chat=await checked_channel(c.bot,channel_reference(m.text or ""),u.effective_user.id)
        except Exception:await m.reply_text("Channel unavailable or posting permission missing. Try another ID.");return True
        s.update(stage="confirm",target=chat.id,title=str(chat.title or chat.id)[:160],nonce=secrets.token_hex(8))
        await asyncio.to_thread(store.state.update_one,{"_id":"postchannel:"+str(u.effective_user.id)},{"$set":{"target":s["target"],"title":s["title"]}},upsert=True)
        await prompt(m,s)
    else:await m.reply_text("Tap confirm, change channel or cancel.")
    return True

async def callback(store,u,c,d):
    m=u.effective_message;action,value=d.split(":",1)
    if action=="postpub":
        if not TOKEN_RE.fullmatch(value):return
        row=await asyncio.to_thread(store.state.find_one,{"_id":"post:"+value})
        if not row:await m.reply_text("Draft not found. Use /post.");return
        saved=await asyncio.to_thread(store.state.find_one,{"_id":"postchannel:"+str(u.effective_user.id)})
        s={"stage":"channel","token":value,"text":row["text"],"until":time.monotonic()+300,"nonce":secrets.token_hex(8)}
        if saved:s.update(stage="confirm",target=saved["target"],title=saved["title"])
        c.user_data["post_input"]=s
        await prompt(m,s);return
    s=c.user_data.get("post_input")
    if not s or s.get("nonce")!=value or s["until"]<=time.monotonic():return
    if action=="postcancel":
        c.user_data.pop("post_input",None);await m.reply_text("Cancelled.");return
    if action=="postchange":
        s.update(stage="channel",nonce=secrets.token_hex(8));await prompt(m,s);return
    if action!="postconfirm" or s["stage"]!="confirm":return
    c.user_data.pop("post_input",None)
    try:
        chat=await checked_channel(c.bot,s["target"],u.effective_user.id)
        sent=await c.bot.send_message(chat_id=chat.id,text=s["text"],parse_mode="HTML",disable_web_page_preview=True,reply_markup=buttons(c.bot.username,s["token"]))
    except Exception:await m.reply_text("Could not confirm delivery. Check the channel before retrying.");return
    await m.reply_text(f"✅ Posted to {chat.title or chat.id} • Message {sent.message_id}")

