"""Admin-created, shareable catalogue posts; no external movie downloads."""
import asyncio
import io
import re
import secrets
import time
from html import escape
from urllib.parse import urlparse

from PIL import Image, ImageDraw, ImageFont
from telegram import InlineKeyboardButton as B, InlineKeyboardMarkup as M
from search_filters import build_where
from vip_features import metadata

TOKEN_RE=re.compile(r"[a-f0-9]{24}")
BACKUP_TABLES=("movie_posts",)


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


def comparable(value):
    return "".join(re.findall(r"[^\W_]+",str(value).casefold()))


def verified_match(result,title,year):
    if not result or comparable(result.get("Title",""))!=comparable(title): return False
    if year and not str(result.get("Year","")).startswith(year): return False
    return True


def safe_poster(result):
    if not result: return None
    url=str(result.get("Poster",""))
    try:
        p=urlparse(url)
        if p.scheme=="https" and not p.username and not p.password and p.hostname in ("m.media-amazon.com","ia.media-imdb.com") and p.port in (None,443): return url
    except ValueError: pass
    return None


def present_field(value,limit):
    value=" ".join(str(value or "").split())[:limit]
    return value if value and value.upper()!="N/A" else "Not available"


def caption(title,year,result,matches):
    display=present_field(result.get("Title") if result else title,130).upper()[:130]
    release=present_field(result.get("Year") if result else year,20)
    heading=f"🎬 <b>{escape(display)}</b>"+(f" <b>({escape(release)})</b>" if release!="Not available" else "")
    lines=["<b>💎 VIP CINEMA COLLECTION</b>",heading]
    if result:
        rating=present_field(result.get("imdbRating"),12)
        votes=present_field(result.get("imdbVotes"),22)
        rate=rating+("/10" if re.fullmatch(r"\d(?:\.\d)?|10(?:\.0)?",rating) else "")
        if votes!="Not available" and rating!="Not available": rate+=f" ({votes} votes)"
        genres=present_field(result.get("Genre"),75)
        plot=present_field(result.get("Plot"),350)
        lines.extend([f"⭐ <b>IMDb rating:</b> {escape(rate)}",f"🎭 <b>Genres:</b> {escape(genres)}",f"📖 <b>Story:</b> {escape(plot)}","<i>Source: OMDb • confirm title/year before sharing.</i>"])
    else:
        lines.append("<i>Movie details unavailable • Original title card, not an official poster.</i>")
    lines.append(f"📂 <b>Available files:</b> {matches} matching file(s) when posted." if matches else "📂 <b>Catalogue:</b> not indexed yet. Get File checks current availability.")
    # Every interpolated string is escaped and bounded (Telegram caption limit 1024 chars).
    return "\n\n".join(lines)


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


def buttons(username,token):
    return M([[B("📥 GET FILE",url=post_url(username,token))]])


async def create_post(m,c,db,value):
    try:title,year,query=normalize_title(value)
    except ValueError as exc:await m.reply_text(str(exc)+"\nExample: /post Example Film 2026");return
    where,args=build_where("all",query,{})
    matches=(await db("SELECT COUNT(*) FROM catalogue WHERE "+where+" AND file_id IS NOT NULL AND file_id<>'' AND kind IN ('video','document')",args))[0][0]
    result=await metadata(title,year)
    if not verified_match(result,title,year):result=None
    text=caption(title,year,result,matches)
    token=secrets.token_hex(12)
    # A caption link survives sharing even if the client drops the inline keyboard.
    text+=f'\n\n<a href="{escape(post_url(c.bot.username,token),quote=True)}">📥 Get File</a>'
    await db("INSERT INTO movie_posts(token,query,created) VALUES (%s,%s,%s)",(token,query,int(time.time())))
    keys=buttons(c.bot.username,token)
    poster=safe_poster(result)
    sent=None
    if poster:
        try:sent=await m.reply_photo(poster,caption=text,parse_mode="HTML",reply_markup=keys)
        except Exception:pass
    if sent is None:
        # Reuse verified text metadata if available; clearly identify fallback art.
        if result:text+="\n\n<i>Original catalogue title card; official poster unavailable.</i>"
        try:
            card=await asyncio.to_thread(title_card,title,year)
            sent=await m.reply_photo(card,caption=text,parse_mode="HTML",reply_markup=keys)
        except Exception:
            await db("DELETE FROM movie_posts WHERE token=%s",(token,))
            await m.reply_text("Could not make the post image. Please retry.")
            return


async def lookup(db,token):
    if not TOKEN_RE.fullmatch(token or ""):return None
    rows=await db("SELECT query FROM movie_posts WHERE token=%s",(token,))
    return rows[0][0] if rows else None

