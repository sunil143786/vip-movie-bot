"""Member-created, shareable catalogue posts; no external movie downloads."""
import re
import secrets
import time
from html import escape

from telegram import InlineKeyboardButton as B, InlineKeyboardMarkup as M
from catalogue_details import fields, matching_names, year_tags, SAMPLE_LIMIT

TOKEN_RE=re.compile(r"[a-f0-9]{24}")
BACKUP_TABLES=("movie_posts","movie_post_channels")
PUBLISH_TTL=300


def setup(sql):
    sql("CREATE TABLE IF NOT EXISTS movie_posts (token TEXT PRIMARY KEY, query TEXT NOT NULL, created BIGINT NOT NULL)")
    sql("CREATE TABLE IF NOT EXISTS movie_post_channels (uid BIGINT PRIMARY KEY, channel_id BIGINT NOT NULL, title TEXT NOT NULL)")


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


def buttons(username,token,draft=False):
    rows=[[B("📥 GET FILE",url=post_url(username,token))],
          [B("💎 GET PREMIUM",url=f"https://t.me/{username}?start=premium")]]
    if draft:rows.append([B("📢 POST TO CHANNEL",callback_data=f"postpub:{token}")])
    return M(rows)


async def create_post(m,c,db,value):
    try:title,year,query=normalize_title(value)
    except ValueError as exc:await m.reply_text(str(exc)+"\nExample: /post Example Film 2026");return
    matches,names=await matching_names(db,query)
    text=caption(title,year,names,matches)
    token=secrets.token_hex(12)
    # A text link survives sharing even if the client drops the inline keyboard.
    text+=f'\n\n<a href="{escape(post_url(c.bot.username,token),quote=True)}">📥 Get File</a>'
    await db("INSERT INTO movie_posts(token,query,created) VALUES (%s,%s,%s)",(token,query,int(time.time())))
    keys=buttons(c.bot.username,token,draft=True)
    try:
        await m.reply_text(text,parse_mode="HTML",reply_markup=keys,disable_web_page_preview=True)
    except Exception:
        await db("DELETE FROM movie_posts WHERE token=%s",(token,))
        await m.reply_text("Could not create the post. Please retry.")


async def lookup(db,token):
    if not TOKEN_RE.fullmatch(token or ""):return None
    rows=await db("SELECT query FROM movie_posts WHERE token=%s",(token,))
    return rows[0][0] if rows else None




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


async def begin_publish(m,c,db,uid,token):
    if not TOKEN_RE.fullmatch(token or "") or not await lookup(db,token):
        await m.reply_text("This draft is not available. Create a new /post.");return
    # A draft can only be published from its creator’s own private bot chat.
    source=getattr(m,"message_id",None)
    if getattr(m.chat,"type",None)!="private" or getattr(m.chat,"id",None)!=uid or not isinstance(source,int) or source<=0:
        return
    rows=getattr(getattr(m,"reply_markup",None),"inline_keyboard",())
    original_text=getattr(m,"text",None)
    if (getattr(getattr(m,"from_user",None),"id",None)!=c.bot.id
          or not isinstance(original_text,str) or not original_text.startswith("💎 VIP CINEMA COLLECTION")
          or not any(getattr(b,"callback_data",None)==f"postpub:{token}" for row in rows for b in row)
          or not any(getattr(b,"url",None)==post_url(c.bot.username,token) for row in rows for b in row)):
        await m.reply_text("Tap POST TO CHANNEL on your own original /post draft. For an old photo draft, create a new text post.");return
    c.user_data["vip_input"]={"kind":"post_publish","until":time.time()+PUBLISH_TTL,
        "uid":uid,"text":original_text,"entities":tuple(getattr(m,"entities",()) or ()),
        "token":token,"nonce":secrets.token_hex(8)}
    state=c.user_data["vip_input"]
    saved=await db("SELECT channel_id,title FROM movie_post_channels WHERE uid=%s",(uid,))
    if saved:
        state.update(kind="post_publish_confirm",target=int(saved[0][0]),title=str(saved[0][1])[:160])
        await confirm_prompt(m,state,saved=True)
    else:
        await channel_prompt(m,state)


async def channel_prompt(m,state):
    await m.reply_text("📢 POST TO CHANNEL\n\nSend the channel ID or public username once.\n"
        "Example: -1001234567890 or @ExampleChannel\n\n"
        "Add the bot as an admin with Post Messages permission. Your verified channel will be saved for future posts.",
        reply_markup=M([[B("Cancel",callback_data="postcancel:"+state["nonce"])]]))


async def confirm_prompt(m,state,saved=False):
    await m.reply_text(f"📢 Confirm channel post\n\nChannel: {state['title']}\nID: {state['target']}\n\n"
        + ("✅ Saved channel • no need to enter the ID again.\n\n" if saved else "")
        + "The original text and both GET FILE and GET PREMIUM buttons will be posted (no photo). "
        "Only confirm if you are authorized to share this post.",
        reply_markup=M([[B("✅ CONFIRM POST",callback_data="postconfirm:"+state["nonce"])],
                        [B("✏️ CHANGE CHANNEL",callback_data="postchange:"+state["nonce"])],
                        [B("Cancel",callback_data="postcancel:"+state["nonce"])]]))


def publish_state(c,uid):
    state=c.user_data.get("vip_input")
    if not state or state.get("kind") not in ("post_publish","post_publish_confirm") or state.get("uid")!=uid:
        return None
    if state.get("until",0)<=time.time():
        c.user_data.pop("vip_input",None)
        return None
    return state


async def choose_channel(m,c,db,uid,value):
    state=publish_state(c,uid)
    if not state:
        await m.reply_text("Publishing request expired. Tap POST TO CHANNEL again.");return
    if state["kind"]=="post_publish_confirm":
        await m.reply_text("Tap Confirm Post, Change Channel or Cancel on the channel confirmation.");return
    try:
        chat=await checked_channel(c.bot,channel_reference(value),uid)
    except ValueError as exc:
        await m.reply_text(str(exc));return
    except Exception:
        await m.reply_text("Channel unavailable. Check the ID or username and admin permissions, then retry.");return
    title=str(chat.title or chat.id)[:160]
    try:
        await db("INSERT INTO movie_post_channels(uid,channel_id,title) VALUES (%s,%s,%s) "
                 "ON CONFLICT(uid) DO UPDATE SET channel_id=EXCLUDED.channel_id,title=EXCLUDED.title",(uid,chat.id,title))
    except Exception:
        await m.reply_text("Could not save your channel. Please send the channel ID again.");return
    state.update(kind="post_publish_confirm",target=chat.id,title=title)
    await confirm_prompt(m,state,saved=True)


async def finish_publish(m,c,uid,action,nonce):
    state=publish_state(c,uid)
    if not state or state.get("nonce")!=nonce:
        await m.reply_text("Publishing request expired or already handled. Tap POST TO CHANNEL again.");return
    if action=="postcancel":
        c.user_data.pop("vip_input",None)
        await m.reply_text("Channel posting cancelled.");return
    if action=="postchange" and state["kind"]=="post_publish_confirm":
        # Invalidate previous confirmation controls when switching destinations.
        state.update(kind="post_publish",nonce=secrets.token_hex(8))
        state.pop("target",None)
        state.pop("title",None)
        await channel_prompt(m,state);return
    if action!="postconfirm" or state["kind"]!="post_publish_confirm":return
    # Consume confirmation before making network calls to prevent duplicate sends.
    c.user_data.pop("vip_input",None)
    try:
        chat=await checked_channel(c.bot,state["target"],uid)
    except ValueError as exc:
        await m.reply_text(str(exc)+"\nTap POST TO CHANNEL → CHANGE CHANNEL to choose another channel.");return
    except Exception:
        await m.reply_text("Channel unavailable. Check permissions or tap POST TO CHANNEL → CHANGE CHANNEL.");return
    try:
        # Preserve original text and formatting, with no photo or link preview.
        # The public keyboard omits the private publishing control.
        sent=await c.bot.send_message(chat_id=chat.id,text=state["text"],entities=state["entities"],
            parse_mode=None,disable_web_page_preview=True,reply_markup=buttons(c.bot.username,state["token"]))
    except Exception:
        await m.reply_text("Could not confirm publication. Check the channel first. If no post appeared, create a fresh /post and retry.")
        return
    await m.reply_text(f"✅ Posted to {chat.title or state['title']} with GET FILE and GET PREMIUM buttons.\nMessage ID: {sent.message_id}")
