"""Member-created, shareable catalogue posts; no external movie downloads."""
import asyncio
import io
import re
import secrets
import time
from html import escape

from PIL import Image, ImageDraw, ImageFont
from telegram import InlineKeyboardButton as B, InlineKeyboardMarkup as M
from catalogue_details import fields, matching_names, year_tags, SAMPLE_LIMIT

TOKEN_RE=re.compile(r"[a-f0-9]{24}")
BACKUP_TABLES=("movie_posts",)
PUBLISH_TTL=300


def setup(sql):
    sql("CREATE TABLE IF NOT EXISTS movie_posts (token TEXT PRIMARY KEY, query TEXT NOT NULL, created BIGINT NOT NULL)")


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


def font(size,bold=True):
    for name in (("DejaVuSans-Bold.ttf","/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf") if bold else ("DejaVuSans.ttf","/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")):
        try:return ImageFont.truetype(name,size)
        except OSError:pass
    return ImageFont.load_default(size=size)


def wrap_lines(draw,text,f,max_width):
    lines=[];line=""
    for word in text.split():
        trial=(line+" "+word).strip()
        if draw.textlength(trial,font=f)<=max_width:line=trial;continue
        if line:lines.append(line);line=""
        # Split a long unspaced title without overflowing the image.
        for ch in word:
            if line and draw.textlength(line+ch,font=f)>max_width:lines.append(line);line=""
            line+=ch
    if line:lines.append(line)
    return lines


def title_card(title,year):
    """Original graphic fallback (never passes off synthetic art as a real poster)."""
    w,h=900,1200
    image=Image.new("RGB",(w,h));d=ImageDraw.Draw(image)
    for y in range(h):
        ratio=y/h
        d.line((0,y,w,y),fill=(int(14+17*ratio),int(22+4*ratio),int(42-20*ratio)))
    gold=(226,184,102);cream=(246,244,236)
    d.rounded_rectangle((34,34,w-34,h-34),radius=32,outline=gold,width=3)
    d.line((90,210,w-90,210),fill=gold,width=2)
    d.text((w/2,130),"VIP CINEMA COLLECTION",font=font(40),fill=gold,anchor="mm")
    d.text((w/2,250),"ORIGINAL TITLE CARD",font=font(24,False),fill=(183,188,200),anchor="mm")
    display=title.upper()[:150]
    for size in range(100,29,-5):
        f=font(size);lines=wrap_lines(d,display,f,w-170)
        if len(lines)<=6 and len(lines)*(size+15)<640:break
    lines=lines[:6]
    if len(lines)==6 and " ".join(lines)!=display:lines[-1]=lines[-1][:22]+"…"
    line_h=size+18;y=600-(len(lines)-1)*line_h/2
    for line in lines:
        d.text((w/2,y),line,font=f,fill=cream,anchor="mm");y+=line_h
    if year:d.text((w/2,min(975,y+24)),str(year),font=font(50,False),fill=gold,anchor="mm")
    d.line((90,1050,w-90,1050),fill=gold,width=2)
    d.text((w/2,1100),"MOVIE & SERIES CATALOGUE",font=font(30),fill=cream,anchor="mm")
    buffer=io.BytesIO();image.save(buffer,"JPEG",quality=90,optimize=True);buffer.seek(0);buffer.name="vip-title-card.jpg"
    return buffer


def post_url(username,token):
    return f"https://t.me/{username}?start=post_{token}"


def buttons(username,token,draft=False):
    rows=[[B("📥 GET FILE",url=post_url(username,token))]]
    if draft:rows.append([B("📢 POST TO CHANNEL",callback_data=f"postpub:{token}")])
    return M(rows)


async def create_post(m,c,db,value):
    try:title,year,query=normalize_title(value)
    except ValueError as exc:await m.reply_text(str(exc)+"\nExample: /post Example Film 2026");return
    matches,names=await matching_names(db,query)
    text=caption(title,year,names,matches)
    token=secrets.token_hex(12)
    # A caption link survives sharing even if the client drops the inline keyboard.
    text+=f'\n\n<a href="{escape(post_url(c.bot.username,token),quote=True)}">📥 Get File</a>'
    await db("INSERT INTO movie_posts(token,query,created) VALUES (%s,%s,%s)",(token,query,int(time.time())))
    keys=buttons(c.bot.username,token,draft=True)
    try:
        years=year_tags(names)
        card_year=year or (years[0] if len(years)==1 else None)
        card=await asyncio.to_thread(title_card,title,card_year)
        await m.reply_photo(card,caption=text,parse_mode="HTML",reply_markup=keys)
    except Exception:
        await db("DELETE FROM movie_posts WHERE token=%s",(token,))
        await m.reply_text("Could not make the post image. Please retry.")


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
    # A draft can only be copied from its creator’s own private bot chat.
    source=getattr(m,"message_id",None)
    if getattr(m.chat,"type",None)!="private" or getattr(m.chat,"id",None)!=uid or not isinstance(source,int) or source<=0:
        return
    rows=getattr(getattr(m,"reply_markup",None),"inline_keyboard",())
    if (getattr(getattr(m,"from_user",None),"id",None)!=c.bot.id or not getattr(m,"photo",None)
          or not any(getattr(b,"callback_data",None)==f"postpub:{token}" for row in rows for b in row)
          or not any(getattr(b,"url",None)==post_url(c.bot.username,token) for row in rows for b in row)):
        await m.reply_text("Tap POST TO CHANNEL on your own original /post draft.");return
    c.user_data["vip_input"]={"kind":"post_publish","until":time.time()+PUBLISH_TTL,
        "uid":uid,"source":source,"token":token,"nonce":secrets.token_hex(8)}
    await m.reply_text("📢 POST TO CHANNEL\n\nSend the channel ID or public username.\n"
        "Example: -1001234567890 or @ExampleChannel\n\n"
        "Add the bot as an admin with Post Messages permission. The original draft will be copied with its GET FILE button.",
        reply_markup=M([[B("Cancel",callback_data="postcancel:"+c.user_data["vip_input"]["nonce"])]]))


def publish_state(c,uid):
    state=c.user_data.get("vip_input")
    if not state or state.get("kind") not in ("post_publish","post_publish_confirm") or state.get("uid")!=uid:
        return None
    if state.get("until",0)<=time.time():
        c.user_data.pop("vip_input",None)
        return None
    return state


async def choose_channel(m,c,uid,value):
    state=publish_state(c,uid)
    if not state:
        await m.reply_text("Publishing request expired. Tap POST TO CHANNEL again.");return
    if state["kind"]=="post_publish_confirm":
        await m.reply_text("Tap Confirm Post or Cancel on the channel confirmation.");return
    try:
        chat=await checked_channel(c.bot,channel_reference(value),uid)
    except ValueError as exc:
        await m.reply_text(str(exc));return
    except Exception:
        await m.reply_text("Channel unavailable. Check the ID or username and admin permissions, then retry.");return
    state.update(kind="post_publish_confirm",target=chat.id,title=str(chat.title or chat.id)[:160])
    await m.reply_text(f"📢 Confirm channel post\n\nChannel: {state['title']}\nID: {chat.id}\n\nThe original title card, caption and GET FILE button will be posted. "
        "Only confirm if you are authorized to share this post.",
        reply_markup=M([[B("✅ CONFIRM POST",callback_data="postconfirm:"+state["nonce"])],
                        [B("Cancel",callback_data="postcancel:"+state["nonce"])]]))


async def finish_publish(m,c,uid,action,nonce):
    state=publish_state(c,uid)
    if not state or state.get("nonce")!=nonce:
        await m.reply_text("Publishing request expired or already handled. Tap POST TO CHANNEL again.");return
    if action=="postcancel":
        c.user_data.pop("vip_input",None)
        await m.reply_text("Channel posting cancelled.");return
    if action!="postconfirm" or state["kind"]!="post_publish_confirm":return
    # Consume confirmation before making network calls to prevent duplicate sends.
    c.user_data.pop("vip_input",None)
    try:
        chat=await checked_channel(c.bot,state["target"],uid)
    except ValueError as exc:
        await m.reply_text(str(exc));return
    except Exception:
        await m.reply_text("Channel unavailable. Check permissions and try again.");return
    try:
        # Telegram copies the same media and original caption; the public
        # keyboard is explicitly replaced so the admin control stays private.
        sent=await c.bot.copy_message(chat_id=chat.id,from_chat_id=uid,
            message_id=state["source"],reply_markup=buttons(c.bot.username,state["token"]))
    except Exception:
        await m.reply_text("Could not confirm publication. Check the channel first. If no post appeared, create a fresh /post and retry before the draft auto-deletes.")
        return
    await m.reply_text(f"✅ Posted to {state['title']} with the GET FILE button.\nMessage ID: {sent.message_id}")
