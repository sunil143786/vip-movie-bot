"""Mongo-only cinema portal. No PostgreSQL or legacy account access."""
import asyncio
import os
import mongo_features as mf
import mongo_stream
import hashlib
import hmac
import html
import re
import secrets
import time
from collections import OrderedDict, deque
from urllib.parse import urlencode, urlsplit
from mongo_catalog import is_mongo_id, mongo_filter
from search_filters import FILTERS, filter_label
from fresh_store import spelling_candidates

CATALOGUE_PAGING_SCRIPT="""<script>
(()=> {
  const cards=document.getElementById("catalogue-results");
  const nav=document.getElementById("catalogue-pagination");
  const status=document.getElementById("catalogue-load-status");
  if(!cards||!nav||!status)return;
  let busy=false;
  nav.addEventListener("click",async e=>{
    const more=e.target.closest("[data-catalogue-more]");
    if(!more||e.ctrlKey||e.metaKey||e.shiftKey||e.altKey)return;
    e.preventDefault();
    if(busy)return;
    busy=true;
    more.setAttribute("aria-disabled","true");
    more.textContent="Loading…";
    status.textContent="";
    try{
      const res=await fetch(more.href,{credentials:"same-origin",cache:"no-store"});
      if(!res.ok)throw Error("Request failed");
      const doc=new DOMParser().parseFromString(await res.text(),"text/html");
      const incoming=doc.getElementById("catalogue-results");
      const nextNav=doc.getElementById("catalogue-pagination");
      if(!nextNav)throw Error("Session expired");
      const scrollTop=window.scrollY;
      more.blur();
      const seen=new Set(Array.from(cards.children,c=>c.dataset.fileId));
      for(const card of incoming?Array.from(incoming.children):[]){
        if(!seen.has(card.dataset.fileId)){
          seen.add(card.dataset.fileId);
          cards.appendChild(card);
        }
      }
      const next=nextNav.querySelector("[data-catalogue-more]");
      if(next){more.href=next.getAttribute("href");more.textContent="Load more ↓";}
      else{more.remove();status.textContent="You have reached the end.";}
      window.scrollTo({top:scrollTop,behavior:"instant"});
    }catch(err){
      more.textContent="Load more ↓";
      status.textContent="Could not load more. Tap again to retry.";
    }finally{busy=false;more.removeAttribute("aria-disabled");}
  });
})();
</script>"""

PAGE=12
MAX_THUMB=512*1024
SESSION_AGE=7*86400
USERNAME=re.compile(r"[a-z0-9_]{3,32}")
def esc(value):return html.escape(str(value),quote=True)
def digest(value):return hashlib.sha256(value.encode()).hexdigest()
def password_hash(password,salt):
    return hashlib.scrypt(password.encode(),salt=bytes.fromhex(salt),n=16384,r=8,p=1,dklen=32).hex()
def access_popup(user,member,at=None):
    """Display only confirmed, unexpired server-side grants."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    at=mf.now() if at is None else at
    vip=member.get("vip_expiry",0)
    verified=member.get("verified_until",0)
    if vip>at:
        kind,title,icon,expiry,detail="vip","VIP Activated Successfully","💎",vip,"Verification-free VIP access is active."
    elif verified>at:
        kind,title,icon,expiry,detail="verify","Verification Successful","✅",verified,"Your free access is active."
    else:return ""
    stamp=datetime.fromtimestamp(expiry,ZoneInfo("Asia/Kolkata")).strftime("%d %b %Y, %I:%M %p IST")
    key="jk-access-"+digest(str(user)+":"+kind)[:24]
    return f'''<aside class="access-popup" id="access-popup" hidden data-key="{key}" data-expiry="{int(expiry)}" role="status" aria-live="polite"><span class="access-popup-icon" aria-hidden="true">{icon}</span><div><strong>{title}</strong><p>{detail}</p><small>Valid until: {esc(stamp)}</small></div><button type="button" aria-label="Dismiss notification">×</button></aside><script>(()=>{{const p=document.getElementById("access-popup");try{{if(localStorage.getItem(p.dataset.key)===p.dataset.expiry)return;localStorage.setItem(p.dataset.key,p.dataset.expiry)}}catch(e){{}}p.hidden=false;const close=()=>p.hidden=true;p.querySelector("button").addEventListener("click",close);setTimeout(close,6000)}})();</script>'''
def youtube_cards(payload,search):
    """Render public metadata and an on-demand official player for embeddable results."""
    cards=[];seen=set()
    for item in payload.get("items",[]) if isinstance(payload,dict) and isinstance(payload.get("items"),list) else []:
        if not isinstance(item,dict):continue
        ident=item.get("id")
        if search:ident=ident.get("videoId") if isinstance(ident,dict) else None
        if not isinstance(ident,str) or not re.fullmatch(r"[A-Za-z0-9_-]{11}",ident) or ident in seen:continue
        sn=item.get("snippet")
        if not isinstance(sn,dict):continue
        title,channel=sn.get("title"),sn.get("channelTitle")
        if not isinstance(title,str) or not isinstance(channel,str):continue
        seen.add(ident)
        allowed=search or item.get("status",{}).get("embeddable") is True
        play=f'<button type="button" class="button youtube-play" data-video="{ident}" data-title="{esc(html.unescape(title[:300]))}">▶ PLAY</button>' if allowed else ""
        action=play or f'<a class="secondary" href="https://www.youtube.com/watch?v={ident}" target="_blank" rel="noopener noreferrer">YouTube ↗</a>'
        cards.append(f'<article class="song-row youtube-song"><img loading="lazy" width="104" height="59" src="https://i.ytimg.com/vi/{ident}/mqdefault.jpg" alt=""><div class="song-info"><b>{esc(html.unescape(title[:300]))}</b><p class="small">{esc(html.unescape(channel[:150]))} · YouTube</p></div><div class="music-buttons">{action}</div></article>')
    return "".join(cards)

class YoutubeMusic:
    def __init__(self):
        self.cache=OrderedDict()
        self.inflight={}
        self.starts=deque()
        self.slots=asyncio.Semaphore(2)

    async def results(self,key,query,language):
        search=bool(query or language)
        lookup=(query.casefold(),language) if search else ("trending",)
        now=time.monotonic()
        item=self.cache.get(lookup)
        if item and item[0]>now:
            self.cache.move_to_end(lookup)
            return item[1]
        if lookup in self.inflight:return await asyncio.shield(self.inflight[lookup])
        if len(self.inflight)>=4:return '<p class="small">YouTube search is busy. Try again shortly.</p>'
        while self.starts and self.starts[0]<=now-86400:self.starts.popleft()
        if search and len(self.starts)>=90:return '<p class="small">Online search limit reached. Try again later or open YouTube.</p>'
        if search:self.starts.append(now)
        task=asyncio.create_task(self.fetch(key,lookup,query,language,search))
        self.inflight[lookup]=task
        return await asyncio.shield(task)

    async def fetch(self,key,lookup,query,language,search):
        import aiohttp
        try:
            params={"part":"snippet","maxResults":"15","regionCode":"IN","videoCategoryId":"10"}
            if search:params.update({"q":" ".join(x for x in (query,language,"song") if x),"type":"video","safeSearch":"moderate","videoEmbeddable":"true"})
            else:params.update({"chart":"mostPopular","part":"snippet,status"})
            endpoint="search" if search else "videos"
            ttl=900 if search else 1800
            try:
                async with self.slots:
                    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as client:
                        async with client.get("https://www.googleapis.com/youtube/v3/"+endpoint,params=params,headers={"x-goog-api-key":key},allow_redirects=False) as r:
                            if r.status!=200:raise ValueError()
                            payload=await r.json()
                if not isinstance(payload,dict) or not isinstance(payload.get("items"),list):raise ValueError()
                body=youtube_cards(payload,search) or '<p class="small">No online music results found.</p>'
            except Exception:
                ttl=60
                body='<p class="small">YouTube search temporarily unavailable. You can still open YouTube directly.</p>'
            self.cache[lookup]=(time.monotonic()+ttl,body)
            self.cache.move_to_end(lookup)
            while len(self.cache)>100:self.cache.popitem(last=False)
            return body
        finally:self.inflight.pop(lookup,None)


# Public theatrical release dates are informational; never promise catalogue availability.
# Initial dated snapshot, used if the public calendar is temporarily unavailable.
RELEASE_SNAPSHOT_DATE = "2026-12-30"
RELEASE_DISTRICT = "https://www.district.in/movies/upcoming-hindi-movies"
RELEASE_SNAPSHOT = (
    ("Mysaa", "2027-01-01", RELEASE_DISTRICT, "District"),
    ("Harihara Putra", "2027-01-01", RELEASE_DISTRICT, "District"),
    ("Golmaal 5", "2027-01-08", RELEASE_DISTRICT, "District"),
    ("Sambarala Yeti Gattu", "2027-01-12", RELEASE_DISTRICT, "District"),
    ("Vettuvam", "2027-01-14", RELEASE_DISTRICT, "District"),
    ("Love & War", "2027-01-21", RELEASE_DISTRICT, "District"),
    ("The Pride of Bharat: Chhatrapati Shivaji Maharaj", "2027-01-21", RELEASE_DISTRICT, "District"),
    ("Circle", "2027-01-29", "https://timesofindia.indiatimes.com/entertainment/hindi/bollywood/news/kangana-ranaut-and-r-madhavan-reunite-after-decade-for-psychological-thriller-circle-the-vijay-directorial-is-set-to-release-on-january-29-2027-new-poster-out/articleshow/137159971.cms", "Times of India"),
    ("Naagzilla", "2027-02-12", RELEASE_DISTRICT, "District"),
)

def release_today():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo("Asia/Kolkata")).date()

def release_title_key(title):
    return " ".join(re.findall(r"[^\W_]+",str(title).casefold()))

def parse_release_data(payload,today,end):
    from datetime import date
    rows={}
    for item in payload.get("results",{}).get("bindings",[])[:300]:
        if not isinstance(item,dict):continue
        def val(key):
            entry=item.get(key,{})
            return entry.get("value","") if isinstance(entry,dict) else ""
        uri=val("film")
        ident=uri.rsplit("/",1)[-1] if isinstance(uri,str) else ""
        if not re.fullmatch(r"Q[1-9][0-9]{0,15}",ident):continue
        title=val("filmLabel")
        raw=val("day")
        if not isinstance(title,str) or not title.strip() or title==ident or len(title)>250:continue
        if not isinstance(raw,str):continue
        try:day=date.fromisoformat(raw[:10])
        except ValueError:continue
        if not today<=day<=end:continue
        old=rows.get(ident)
        if old and old["date"]<=day.isoformat():continue
        rows[ident]={"title":title,"date":day.isoformat(),"source":"Wikidata","url":"https://www.wikidata.org/wiki/"+ident,"scope":"Reported Indian release date"}
    return sorted(rows.values(),key=lambda r:(r["date"],r["title"].casefold()))[:80]

class UpcomingMovies:
    """Single-flight, cached CC0 Wikidata metadata. No API key or media fetching."""
    def __init__(self):
        self.cached=[]
        self.task=None
        self.next_refresh=0.0
        self.updated=None
        self.error=False

    async def refresh(self):
        import aiohttp
        from datetime import timedelta
        today=release_today()
        end=today+timedelta(days=90)
        # An explicit day precision is required to avoid fabricated month/year dates.
        # Prefer dates explicitly qualified as India; use unqualified dates only for Indian productions.
        # Unqualified dates are reported dates, not a guaranteed nationwide cinema schedule.
        query="""PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>
SELECT DISTINCT ?film ?filmLabel ?day WHERE {
  {
    SELECT ?film (MIN(?date) AS ?day) WHERE {
      {
        ?release pq:P291 wd:Q668 .
        ?film p:P577 ?release .
      } UNION {
        ?film wdt:P495 wd:Q668 ; p:P577 ?release .
        FILTER NOT EXISTS { ?release pq:P291 ?location }
      }
      ?release psv:P577 ?time ; wikibase:rank ?rank .
      ?time wikibase:timeValue ?date ; wikibase:timePrecision 11 .
      FILTER(?rank != wikibase:DeprecatedRank)
      FILTER(?date >= "STARTT00:00:00Z"^^xsd:dateTime && ?date <= "ENDT23:59:59Z"^^xsd:dateTime)
      ?film wdt:P31/wdt:P279* wd:Q11424 .
    } GROUP BY ?film ORDER BY ?day LIMIT 100
  }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "en,hi,ta,te,mr" }
}""".replace("START",today.isoformat()).replace("END",end.isoformat())
        try:
            headers={"User-Agent":"JKCinemaClub-ReleaseCalendar/1.0 (https://mere-pat-safaribot-22cf030e.koyeb.app/)","Accept":"application/sparql-results+json"}
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as client:
                async with client.get("https://query.wikidata.org/sparql",params={"query":query,"format":"json"},headers=headers,allow_redirects=False) as response:
                    if response.status!=200:raise ValueError("Calendar source unavailable")
                    payload=await response.json()
            if not isinstance(payload,dict) or not isinstance(payload.get("results",{}).get("bindings"),list):raise ValueError("Invalid calendar response")
            self.cached=parse_release_data(payload,today,end)
            self.updated=today.isoformat()
            self.error=False
            self.next_refresh=time.monotonic()+6*3600
        except Exception:
            self.error=True
            self.next_refresh=time.monotonic()+1800

    async def rows(self):
        if time.monotonic()>=self.next_refresh and (self.task is None or self.task.done()):
            self.task=asyncio.create_task(self.refresh())
        if self.task and not self.task.done() and not self.cached:
            try:await asyncio.wait_for(asyncio.shield(self.task),timeout=1.5)
            except asyncio.TimeoutError:pass
        today=release_today()
        snapshot=[{"title":title,"date":day,"source":source,"url":url,"scope":"Announced theatrical release","checked":RELEASE_SNAPSHOT_DATE} for title,day,url,source in RELEASE_SNAPSHOT if day>=today.isoformat()]
        merged={release_title_key(r["title"]):r for r in snapshot}
        for r in self.cached:
            if r["date"]>=today.isoformat():merged[release_title_key(r["title"])]=r
        return sorted(merged.values(),key=lambda r:(r["date"],r["title"].casefold()))[:80]


# Public promotional thumbnails for the initial release calendar. These URLs
# reference artwork only; they are not downloads or copies of trailers.
# For newly discovered titles without verified artwork, render a title tile instead.
RELEASE_ART = {
    "harihara putra": ("https://i.ytimg.com/vi/YkHV857ukZA/mqdefault.jpg","https://www.youtube.com/watch?v=YkHV857ukZA"),
    "mysaa": ("https://i.ytimg.com/vi/Rta_M2zkpWk/mqdefault.jpg","https://www.youtube.com/watch?v=Rta_M2zkpWk"),
    "golmaal 5": ("https://i.ytimg.com/vi/lb8FebGKTIg/mqdefault.jpg","https://www.youtube.com/watch?v=lb8FebGKTIg"),
    "sambarala yeti gattu": ("https://i.ytimg.com/vi/c9QVnlOkzg4/mqdefault.jpg","https://www.youtube.com/watch?v=c9QVnlOkzg4"),
    "vettuvam": ("https://i.ytimg.com/vi/mJC7L8A00Rk/mqdefault.jpg","https://www.youtube.com/watch?v=mJC7L8A00Rk"),
    "love war": ("https://i.ytimg.com/vi/Tu2Akm0mWTM/mqdefault.jpg","https://www.youtube.com/watch?v=Tu2Akm0mWTM"),
    "the pride of bharat chhatrapati shivaji maharaj": ("https://www.hindustantimes.com/ht-img/img/2024/12/03/original/Rishab_Shetty_as_Chhatrapati_Shivaji_Maharaj_1733207108143.jfif","https://www.hindustantimes.com/entertainment/others/rishab-shetty-talks-about-playing-chhatrapati-shivaji-im-honoured-hes-a-national-hero-101733409096543.html"),
    "circle": ("https://variety.blr1.cdn.digitaloceanspaces.com/2026/12/FotoJet-7-2-2.jpg","https://varietyindia.com/kangana-ranaut-r-madhavans-circle-locks-january-29-release-first-poster-unveiled-exclusive/"),
    "naagzilla": ("https://nation-press.s3.ap-south-1.amazonaws.com/medium_kartik_aaryan_starrer_naagzilla_books_new_release_date_to_debut_in_cinemas_in_feb_2027_banner_9a7a4d9c_8339_4d44_ad58_3640fe92593c_1fa0d40135.webp","https://www.nationpress.com/entertainment/kartik-aaryans-naagzilla-releases-in-2027"),
}

def release_artwork(row,day):
    # Only use the verified artwork for this upcoming release window, not a
    # different film that happens to have the same name in a later year.
    key=release_title_key(row["title"])
    if not day.isoformat().startswith("2027-"):return "", ""
    art=RELEASE_ART.get(key)
    if not art:return "", ""
    src,source=art
    return f'<img loading="lazy" decoding="async" src="{esc(src)}" alt="{esc(row["title"])} promotional thumbnail" onerror="this.hidden=true">',f' · <a href="{esc(source)}" target="_blank" rel="noopener noreferrer">Artwork ↗</a>'

def release_cards(rows,today):
    from datetime import date
    cards=[]
    for row in rows:
        try:day=date.fromisoformat(row["date"])
        except (ValueError,TypeError,KeyError):continue
        days=(day-today).days
        if days<0:continue
        when="Today" if not days else "Tomorrow" if days==1 else f"In {days} days"
        source=row.get("source","JK Cinema")
        url=row.get("url","")
        source_html=f'<a href="{esc(url)}" target="_blank" rel="noopener noreferrer">{esc(source)} ↗</a>' if url else esc(source)
        checked=f' · Checked {esc(row["checked"])}' if row.get("checked") else ""
        image,art_source=release_artwork(row,day)
        cards.append(f'<article class="release-card"><div class="release-date"><strong>{day.day}</strong><span>{day.strftime("%b %Y")}</span>{image}</div><div class="release-info"><span class="release-countdown">{when}</span><h3>{esc(row["title"])}</h3><p>{esc(row.get("scope","JK announcement"))} · {day.strftime("%d %b %Y")}</p><small>{source_html}{checked}{art_source}</small></div></article>')
    return "".join(cards)

RELEASE_STYLE="""<style>
.release-top{display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:14px}.release-top h1{margin:0;color:#f4d27e}.release-list{display:grid;gap:10px;margin:12px 0 20px}.release-card{display:flex;align-items:center;gap:14px;padding:14px;background:#151c28;border:1px solid #3b404d;border-radius:14px}.release-date{position:relative;overflow:hidden;flex:0 0 112px;min-height:93px;display:flex;flex-direction:column;align-items:center;justify-content:center;border:1px solid #b99a52;background:#222635;border-radius:10px;color:#f5d579;text-align:center}.release-date img{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;background:#111723;border-radius:9px}.release-date img[hidden]{display:none}.release-date strong{font-size:30px;line-height:1.1}.release-date span{font-size:12px}.release-info{min-width:0}.release-info h3{margin:5px 0;font-size:17px;overflow-wrap:anywhere}.release-info p,.release-info small{margin:0;color:#a9b4c5;font-size:12px;line-height:1.5}.release-countdown{color:#f5d579;font-size:12px;font-weight:bold}.release-info a{color:#f5d579}.release-note{color:#a9b4c5;font-size:13px;line-height:1.5}
</style>"""

def image_type(data):
    if len(data)>MAX_THUMB:return None
    if data.startswith(b"\xff\xd8\xff"):return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):return "image/png"
    if data[:4]==b"RIFF" and data[8:12]==b"WEBP":return "image/webp"
    return None

async def load_catalogue_thumbnail(bot,stream,row):
    """Read only a real attached thumbnail; never download the video itself."""
    if not row:return None
    original=row.get("file_id")
    def valid(fid):
        return isinstance(fid,str) and bool(re.fullmatch(r"[A-Za-z0-9_-]{10,1024}",fid)) and fid!=original
    async def bot_image(fid):
        if not valid(fid):return None
        try:
            f=await asyncio.wait_for(bot.get_file(fid),timeout=8)
            if f.file_size is None or not 0<f.file_size<=MAX_THUMB:return None
            data=bytes(await asyncio.wait_for(f.download_as_bytearray(),timeout=8))
            mime=image_type(data)
            return (data,mime) if mime else None
        except Exception:return None
    async def mt_image(client,fid):
        if not valid(fid):return None
        try:
            from pyrogram.file_id import FileId,FileType
            typ=FileId.decode(fid).file_type
            if typ not in (FileType.THUMBNAIL,FileType.PHOTO):return None
            async def read():
                # The one-chunk limit is intentional: never stream the movie.
                chunks=client.stream_media(fid,limit=1)
                try:
                    async for chunk in chunks:
                        data=bytes(chunk)
                        mime=image_type(data)
                        return (data,mime) if mime else None
                finally:await chunks.aclose()
            return await asyncio.wait_for(read(),timeout=8)
        except Exception:return None
    fid=row.get("thumbnail_file_id")
    result=await bot_image(fid)
    if result:return result
    if not stream or not mongo_stream.mtproto_configured():return None
    try:client=await asyncio.wait_for(stream.get_client(),timeout=20)
    except Exception:return None
    result=await mt_image(client,fid)
    if result:return result
    # Telegram file references can expire. For new index records use the
    # original channel message, verify its identity, and read its attachment.
    cid=row.get("thumb_source_channel")
    mid=row.get("thumb_source_message_id")
    unique=row.get("unique_file_id")
    if not isinstance(cid,int) or cid>=0 or not isinstance(mid,int) or mid<=0 or not isinstance(unique,str):return None
    try:
        message=await asyncio.wait_for(client.get_messages(cid,mid),timeout=8)
        if not message or getattr(message,"empty",False) or getattr(message,"has_protected_content",False):return None
        media=getattr(message,"video",None) or getattr(message,"document",None)
        if not media or getattr(media,"file_unique_id",None)!=unique:return None
        from history_index import thumbnail_file_id
        fresh=thumbnail_file_id(media)
        if not valid(fresh):return None
        return await mt_image(client,fresh) or await bot_image(fresh)
    except Exception:return None

CSS=mongo_stream.PLAYER_CSS+"""
.youtube-song img{width:104px;height:59px;object-fit:cover;border-radius:8px;flex-shrink:0}.youtube-song .button{margin-top:3px}.youtube-results{margin-top:22px}.access-popup{position:fixed;top:14px;left:50%;transform:translateX(-50%);width:min(420px,calc(100% - 28px));z-index:1000;display:flex;gap:12px;align-items:flex-start;padding:16px;color:#f5ebd2;background:#151e25;border:1px solid #d3b16c;border-radius:14px;box-shadow:0 12px 36px #0009}.access-popup[hidden]{display:none}.access-popup-icon{font-size:24px}.access-popup strong{color:#f6d68b;font-size:16px}.access-popup p{margin:4px 0;font-size:13px}.access-popup small{font-size:12px;color:#b9c5d0}.access-popup button{margin-left:auto;background:transparent;color:#e5d9bc;border:0;font-size:24px;cursor:pointer;line-height:1;padding:4px}

a{color:inherit;text-decoration:none}.header-tools{display:flex;gap:8px;align-items:center}.header-link{font-size:12px;color:var(--gold);font-weight:750}.notice{border:1px solid #63502e;background:#171923;padding:13px;border-radius:12px;margin:12px 0;color:#e8ddc5;font-size:13px;line-height:1.5}.auth-notice{font-size:11px;margin:10px 0}.primary,.secondary,.button,.vip-button{display:inline-block;text-align:center;cursor:pointer}.button{border:0;background:linear-gradient(120deg,#f9d77c,#e7b54f);color:#17130c;border-radius:10px;padding:11px 14px;font-size:13px;font-weight:750}.button:hover{filter:brightness(1.05)}.auth{max-width:470px;margin:20px auto;border:1px solid #62502e;background:#101722;border-radius:16px;padding:20px}.auth input:not([type=hidden]),main form:not(.search):not(#auth) input:not([type=hidden]){min-width:0;max-width:100%;border:1px solid #455065;border-radius:9px;background:#151d2b;color:white;padding:11px;font:inherit}.auth form{display:grid;gap:12px}.auth label{font-weight:650;font-size:13px}.error{color:#ffadb0;font-size:13px}.small{font-size:12px;color:#aab6ca}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:12px;margin:18px 0}.details.item{padding:15px;border-radius:10px;background:#151c2b;border:1px solid #343a45}.nav{display:flex;justify-content:space-between;gap:10px;margin-top:20px}.file-actions a{display:block;text-align:center;min-height:34px;border-radius:7px;font-weight:750;padding:8px 3px;font-size:11px}.tile img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;z-index:1}.tile img[hidden]{display:none}.brand{text-decoration:none}.auth-switch{display:block;text-align:center}.profile-actions{display:grid;gap:10px}.profile-actions>a,.profile-actions>form>button{width:100%}.profile-actions button{font-weight:750}.catalog-empty{padding:30px 12px;text-align:center;color:#9faac1}.royal-access .secondary{color:#f4d58c;text-decoration:none}.royal-home .tile{display:grid;place-items:center}.royal-home .item h3{margin:0 0 5px}.royal-home .file-actions a{overflow-wrap:anywhere}.live-status.static{color:#f2d18e}.live-status.static:before{background:#f2d18e;animation:none}.royal-nav{grid-template-columns:repeat(3,minmax(0,1fr))}@media(min-width:650px){.royal-nav{grid-template-columns:repeat(6,minmax(0,1fr))}}.track{padding:12px;background:#101722;border:1px solid #343a45;border-radius:10px;margin:12px 0}.track audio{width:100%;margin-top:12px}.music-hero{background-image:url("/cinema/cover-music.webp")}.auth-title em{font-style:normal;color:var(--gold)}.catalogue-filters{display:grid;grid-template-columns:repeat(auto-fit,minmax(115px,1fr));gap:8px;margin:14px 0;align-items:end}.catalogue-filters label{display:grid;gap:5px;font-size:12px;color:#e8d4a2}.catalogue-filters select,.music-controls select{width:100%;min-width:0;color:#f4e8c7;background:#181f2d;border:1px solid #76623b;border-radius:9px;padding:9px;font:inherit}.version-choice[hidden]{display:none}.version-panel{margin:16px 0}.music-controls{display:flex;gap:8px;align-items:center;margin:14px 0;flex-wrap:wrap}.music-controls select{width:auto;max-width:100%}.song-row{display:flex;align-items:center;gap:12px;padding:12px;border:1px solid #3a3d45;border-radius:12px;background:#151c2b;margin:8px 0}.song-row .song-info{flex:1;min-width:0;overflow-wrap:anywhere}.song-row .button{flex-shrink:0}.youtube-song{gap:10px;padding:10px}.youtube-song img{width:76px;height:auto;aspect-ratio:16/9;object-fit:cover;border-radius:8px}.youtube-song .song-info b{font-size:14px;line-height:1.35;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}.youtube-song .song-info p{font-size:12px;margin:4px 0}.music-buttons .button,.music-buttons .secondary{font-size:12px;padding:9px 12px;white-space:nowrap}.youtube-song .music-buttons{flex-shrink:0}.music-mode[aria-pressed=true]{outline:2px solid #f4ce76;outline-offset:2px}@media(max-width:360px){.youtube-song img{width:58px}.music-buttons .button{padding:8px}}#catalogue-results,#catalogue-pagination{overflow-anchor:none}.music-now{position:sticky;bottom:8px;background:#151c2b;border:1px solid #b99a52;padding:14px;border-radius:14px;z-index:5;margin:16px 0;box-shadow:0 8px 25px #0008}.music-now[hidden]{display:none}.music-now audio{width:100%;margin-top:8px}
"""
MUSIC_SCRIPT='''<script>(()=>{const form=document.getElementById("music-search"),lang=document.getElementById("music-language"),results=document.getElementById("music-results"),status=document.getElementById("music-status"),audio=document.getElementById("music-audio"),now=document.getElementById("music-now");let mode=new URLSearchParams(location.search).get("mode")||"trending",serial=0,controller;function active(){document.querySelectorAll(".music-mode").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.mode===mode)));}active();const yt=document.getElementById("youtube-now"),frame=document.getElementById("youtube-frame");function closeVideo(){frame.removeAttribute("src");document.getElementById("youtube-open").removeAttribute("href");yt.hidden=true;}document.getElementById("youtube-close").addEventListener("click",closeVideo);async function load(url){const seq=++serial;if(controller)controller.abort();controller=new AbortController();const u=new URL(url,location.href);u.searchParams.set("partial","1");status.textContent="Loading…";try{const r=await fetch(u,{signal:controller.signal,credentials:"same-origin"});if(!r.ok||r.redirected)throw Error();const html=await r.text();if(seq!==serial)return;results.innerHTML=html;u.searchParams.delete("partial");history.replaceState(null,"",u);status.textContent="";}catch(e){if(seq===serial&&e.name!=="AbortError")status.textContent="Unable to load. Try again."}}function search(){const p=new URLSearchParams({q:form.elements.q.value,language:lang.value,mode});load("/cinema/music?"+p)}form.addEventListener("submit",e=>{e.preventDefault();mode="search";active();search()});lang.addEventListener("change",search);document.querySelectorAll(".music-mode").forEach(b=>b.addEventListener("click",()=>{mode=b.dataset.mode;if(mode==="trending")form.elements.q.value="";active();search()}));results.addEventListener("click",e=>{const page=e.target.closest(".music-page");if(page){e.preventDefault();load(page.href);return;}const video=e.target.closest(".youtube-play");if(video){const id=video.dataset.video;if(!/^[A-Za-z0-9_-]{11}$/.test(id))return;audio.pause();now.hidden=true;document.getElementById("youtube-title").textContent=video.dataset.title;yt.hidden=false;document.getElementById("youtube-open").href="https://www.youtube.com/watch?v="+id;frame.src="https://www.youtube-nocookie.com/embed/"+id+"?autoplay=1&playsinline=1";yt.scrollIntoView({behavior:"smooth",block:"start"});return;}const b=e.target.closest(".song-play");if(!b)return;closeVideo();document.getElementById("music-title").textContent=b.dataset.title;document.getElementById("music-artist").textContent=b.dataset.artist;now.hidden=false;if(audio.getAttribute("src")!==b.dataset.src)audio.src=b.dataset.src;audio.play().catch(()=>{status.textContent="Tap play to start audio.";});if("mediaSession" in navigator&&"MediaMetadata" in window){navigator.mediaSession.metadata=new MediaMetadata({title:b.dataset.title,artist:b.dataset.artist});}});})();</script>'''
NOTICE="Database update: Old Neon website accounts are no longer active on this website. Purane users: Create New Account par jaakar new username aur password banayein. Old VIP access is not transferred automatically. Old records have not been deleted; contact support for previous VIP."
def page(body,user=None,owner=False):
    from mongo_owner import OWNER_ID
    right='<a class="header-link" href="/cinema/login">LOGIN</a><a class="vip-button" href="/cinema/signup">CREATE ACCOUNT</a>' if not user else '<a class="vip-button" href="/cinema/vip">◆ VIP MEMBERSHIP</a><a class="account-icon" href="/cinema/profile" aria-label="My account" title="My account"></a>'
    if owner or user==OWNER_ID:right='<span class="owner-badge">◆ OWNER</span><a class="header-link" href="/cinema">HOME</a><a class="account-icon" href="/cinema/profile" aria-label="My account" title="My account"></a>'
    return '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><meta name="theme-color" content="#101827"><title>JK Cinema Club | Official Media Website</title><link rel="stylesheet" href="/cinema/style.css"><link rel="manifest" href="/cinema/manifest.webmanifest"><link rel="apple-touch-icon" href="/cinema/icon-192.png"><style>'+CSS+'</style></head><body><main class="shell"><header class="top"><a class="brand" href="/cinema"><span class="brand-mark">JK</span><div><strong>JK CINEMA</strong><small>CLUB</small></div></a><div class="header-tools">'+right+'</div></header>'+body+'<footer>JK CINEMA CLUB · Authorized content only</footer></main></body></html>'
SERIES_SEASON=r"(?i)(?:^|[^a-z0-9])(?:season[ ._-]*|s)0*([0-9]{1,3})(?=e[0-9]|[^a-z0-9]|$)"
SERIES_EPISODE=r"(?i)(?:^|[^a-z0-9]|s[0-9]{1,3})(?:episode[ ._-]*|ep[ ._-]*|e)0*([0-9]{1,4})(?=[^a-z0-9]|$)"
SERIES_RANGE=r"(?i)(?:e|ep|episode)[ ._-]*[0-9]+(?:[ ._-]*(?:to|[-+&])[ ._-]*(?:e|ep|episode)?[ ._-]*[0-9]+|e[0-9]+)"

def series_tags(name):
    name=str(name or "")
    sm=re.search(SERIES_SEASON,name);em=re.search(SERIES_EPISODE,name)
    season=int(sm.group(1)) if sm else (0 if em else None)
    episode=int(em.group(1)) if em and not re.search(SERIES_RANGE,name) else None
    return season,episode

def series_identity(name):
    """Only choose a next file with the same normalized title prefix."""
    name=re.sub(r"^\s*(?:\[[^]]{1,120}\]\s*)+","",str(name or ""))
    sm=re.search(SERIES_SEASON,name);em=re.search(SERIES_EPISODE,name)
    starts=[m.start() for m in (sm,em) if m]
    if not starts:return ()
    prefix=name[:min(starts)]
    # Some channel filenames begin with their explicit episode number.
    if em:
        leading=re.match(r"^\s*0*([0-9]{1,4})\s*[-–—|._]\s*",prefix)
        if leading and int(leading.group(1))==int(em.group(1)):prefix=prefix[leading.end():]
    return tuple(re.findall(r"[^\W_]+",prefix.casefold()))

QUALITY_TAG=re.compile(r"(?i)(?<![a-z0-9])(2160p|4k|1080p|720p|540p|480p|360p|240p)(?![a-z0-9])")
LANGUAGE_TAGS={
    "Hindi":r"hindi|hin","English":r"english|eng","Bhojpuri":r"bhojpuri",
    "Tamil":r"tamil","Telugu":r"telugu","Malayalam":r"malayalam",
    "Kannada":r"kannada","Marathi":r"marathi","Bengali":r"bengali|bangla",
    "Punjabi":r"punjabi","Gujarati":r"gujarati","Korean":r"korean",
    "Japanese":r"japanese","Dual audio":r"dual(?:[ ._-]*audio)?",
    "Multi audio":r"multi(?:[ ._-]*audio)?"
}
MEDIA_SUFFIX=re.compile(r"(?i)(?:[ ._\-\[\]()]+)(?:hindi|hin|english|eng|bhojpuri|tamil|telugu|malayalam|kannada|marathi|bengali|bangla|punjabi|gujarati|korean|japanese|dual(?:[ ._-]*audio)?|multi(?:[ ._-]*audio)?|org|hq|hd|sd|fhd|uhd|10[ ._-]*bit|8[ ._-]*bit|web[ ._-]*dl|web[ ._-]*rip|bluray|hdtc|hdrip|webrip|nf|amzn|aac|x264|x265|h[ ._-]*264|h[ ._-]*265|hevc|hdr|esub|sub)(?=[ ._\-\[\]()]+|$)")

def media_labels(name):
    name=str(name or "")
    m=QUALITY_TAG.search(name)
    quality=("2160p" if m.group(1).lower()=="4k" else m.group(1).lower()) if m else None
    cleaned=re.sub(r"^\s*(?:\[[^]]{1,120}\]\s*)+","",name)
    identity=series_identity(cleaned) if series_tags(cleaned)[0] is not None else movie_identity(cleaned)
    tokens=list(re.finditer(r"[^\W_]+",cleaned))
    suffix=cleaned[tokens[len(identity)-1].end():] if identity and len(tokens)>=len(identity) else cleaned
    languages=[label for label,pattern in LANGUAGE_TAGS.items() if re.search(r"(?i)(?<![a-z0-9])(?:"+pattern+r")(?![a-z0-9])",suffix)]
    return quality,languages

def movie_identity(name):
    """Conservative title/version key: keep release year and don't merge ambiguous titles."""
    name=re.sub(r"^\s*(?:\[[^]]{1,120}\]\s*)+","",str(name or ""))
    name=re.sub(r"(?i)\.(mkv|mp4|avi|mov|webm|m4v|ts)$","",name)
    m=QUALITY_TAG.search(name)
    if m:
        prefix=name[:m.start()].rstrip(" ._-[]()")
        # Remove only recognized trailing tags; never remove words in the middle of a title.
        while True:
            matches=[x for x in MEDIA_SUFFIX.finditer(prefix) if x.end()==len(prefix)]
            if not matches:break
            prefix=prefix[:matches[-1].start()].rstrip(" ._-[]()")
        name=prefix
    return tuple(re.findall(r"[^\W_]+",name.casefold()))

def media_variant_key(name):
    season,episode=series_tags(name)
    if season is not None:
        return ("episode",series_identity(name),season,episode) if episode is not None else None
    identity=movie_identity(name)
    return ("movie",identity) if identity else None

def related_media(store,doc):
    key=media_variant_key(doc.get("name"))
    if not key or not key[1]:return [],[]
    query=" ".join(key[1])[:150]
    match=mongo_filter("all",query,{},True)
    if not match:return [],[]
    rows=store.files.find(match,{"name":1,"access":1,"kind":1,"file_size":1}).limit(80).max_time_ms(3000)
    variants=[];episodes=[]
    for row in rows:
        candidate=media_variant_key(row.get("name"))
        if not candidate or row["_id"]==doc["_id"]:continue
        if candidate==key:variants.append(row)
        elif key[0]=="episode" and candidate[:3]==key[:3]:episodes.append(row)
    episodes.sort(key=lambda r:series_tags(r["name"])[1])
    return variants[:12],episodes[:20]
def next_episode_file(store,doc):
    """Find the actual next episode, not the next arbitrary catalogue row."""
    key=media_variant_key(doc.get("name"))
    if not key or key[0]!="episode" or not key[1] or key[3]>=9999:return None
    _,identity,season,episode=key
    match=mongo_filter("all"," ".join(identity)[:150],{},True)
    episode_re=SERIES_EPISODE.replace("0*([0-9]{1,4})",f"0*{episode+1}")
    conditions=[match,{"name":{"$regex":episode_re}}]
    if season:
        conditions.append({"name":{"$regex":SERIES_SEASON.replace("0*([0-9]{1,3})",f"0*{season}")}})
    rows=store.files.find({"$and":conditions},{"name":1,"access":1,"kind":1,"file_size":1}).limit(60).max_time_ms(2000)
    candidates=[r for r in rows if media_variant_key(r.get("name"))==("episode",identity,season,episode+1)]
    if not candidates:return None
    from difflib import SequenceMatcher
    return max(candidates,key=lambda r:SequenceMatcher(None,doc["name"].casefold(),r["name"].casefold(),autojunk=False).ratio())

def episode_jump_context(name):
    season,episode=series_tags(name)
    identity=series_identity(name)
    return (identity,season,episode) if season is not None and identity else None

def episode_jump_button(row):
    if not episode_jump_context(row.get("name")):return ""
    return f'<a class="secondary" href="/cinema/episode/{row["_id"]}">↪ EPISODE JUMP</a>'

def episode_jump_rows(store,doc,season,episode):
    context=episode_jump_context(doc.get("name"))
    if not context:return []
    identity=context[0]
    # Narrow the database query to the requested episode and season, then verify
    # the canonical series identity. A substring match alone is never sufficient.
    match=mongo_filter("all"," ".join(identity)[:150],{},True)
    conditions=[match,{"name":{"$regex":SERIES_EPISODE.replace("0*([0-9]{1,4})",f"0*{episode}")}}]
    if season:
        conditions.append({"name":{"$regex":SERIES_SEASON.replace("0*([0-9]{1,3})",f"0*{season}")}})
    projection={"name":1,"access":1,"thumbnail_file_id":1,"thumb_source_message_id":1,"kind":1,"file_size":1}
    rows=store.files.find({"$and":conditions},projection).sort("_id",-1).limit(150).max_time_ms(3000)
    return [r for r in rows if media_variant_key(r.get("name"))==("episode",identity,season,episode)]

def next_episode_button(row,watch=False):
    if not row:return ""
    season,episode=series_tags(row["name"])
    route="watch" if watch else "details"
    return f'<p><a class="button" href="/cinema/{route}/{row["_id"]}">▶ NEXT EPISODE · S{season:02d} E{episode:02d}</a></p>'

def website_search_match(query):
    """Match title words in the filename, not arbitrary substrings in captions.
    No resolution/language filter: all available versions share the result list.
    """
    terms=re.findall(r"[^\W_]+",str(query).strip())[:12]
    if not terms:return mongo_filter("all","",{},True)
    if len(terms)==1:
        pattern=r"(?<![\p{L}\p{N}])"+re.escape(terms[0])+r"(?![\p{L}\p{N}])"
    else:
        # File names commonly use underscores, spaces, dots and optional repeated letters.
        # Keep numbers exact so a search for episode 2 cannot return episode 22.
        def word_pattern(word):
            if not word.isalpha():return re.escape(word)
            out=[]
            for c in re.sub(r"([^\W\d_])\1+",r"\1",word.casefold()):
                out.append(re.escape(c)+"{1,3}")
            return "".join(out)
        pattern=r"(?<![\p{L}\p{N}])"+r"[^\p{L}\p{N}]+".join(word_pattern(t) for t in terms)+r"(?![\p{L}\p{N}])"
    return {"$and":[mongo_filter("all","",{},True),{"name":{"$regex":pattern,"$options":"i"}}]}

def catalogue_selections(params):
    return {field:params.get(field,"all") for field,_,values in FILTERS.values()
            if params.get(field,"all") in values and params.get(field,"all")!="all"}

def catalogue_filter_form(query,mode,selections):
    controls=[]
    for key in ("lg","ql","yr","sn","ep"):
        field,label,values=FILTERS[key]
        options="".join(f'<option value="{esc(v)}"{" selected" if selections.get(field,"all")==v else ""}>{esc(filter_label(key,v))}</option>' for v in values)
        controls.append(f'<label>{esc(label)}<select name="{field}">{options}</select></label>')
    reset="/cinema?"+urlencode({"q":query,"mode":mode})+"#catalogue"
    return f'<form class="catalogue-filters" action="/cinema#catalogue"><input type="hidden" name="q" value="{esc(query)}"><input type="hidden" name="mode" value="{esc(mode)}">'+"".join(controls)+f'<button class="button">Apply</button><a class="secondary" href="{esc(reset)}">Reset</a></form>'

def versions_panel(doc,variants):
    rows=[doc]+[r for r in variants if r["_id"]!=doc["_id"]]
    options=set();cards=[]
    for r in rows:
        quality,languages=media_labels(r["name"])
        options.update(languages)
        label=" · ".join(filter(None,[quality or "Original file",", ".join(languages) or "Language not specified","VIP" if r.get("access")=="vip" else ""]))
        cards.append(f'<a class="version-choice secondary" data-language="{esc("|".join(languages))}" data-quality="{esc(quality or "")}" href="/cinema/details/{r["_id"]}">{esc(label)}{" ✓" if r["_id"]==doc["_id"] else ""}</a>')
    langs='<option value="">All languages</option>'+''.join(f'<option>{esc(x)}</option>' for x in sorted(options))
    qualities='<option value="">All qualities</option>'+''.join(f'<option>{esc(x)}</option>' for x in sorted({media_labels(r["name"])[0] for r in rows if media_labels(r["name"])[0]}))
    return '<section class="version-panel"><h2>Choose quality / language</h2><div class="catalogue-filters"><label>Language<select id="version-language">'+langs+'</select></label><label>Quality<select id="version-quality">'+qualities+'</select></label></div><div class="profile-actions">'+''.join(cards)+'</div><p id="version-empty" hidden>No files match these filters.</p></section><script>(()=>{const l=document.getElementById("version-language"),q=document.getElementById("version-quality"),rows=[...document.querySelectorAll(".version-choice")];function filter(){let count=0;for(const row of rows){row.hidden=!!((l.value&&!row.dataset.language.split("|").includes(l.value))||(q.value&&row.dataset.quality!==q.value));if(!row.hidden)count++;}document.getElementById("version-empty").hidden=count>0;}l.addEventListener("change",filter);q.addEventListener("change",filter);})();</script>'

def card(row,botname,stream=False):
    ident=row["_id"]
    name=esc(row.get("name","Untitled"))
    thumb=f'<img src="/cinema/thumb/{ident}" loading="lazy" alt="" onerror="this.hidden=true">' if row.get("thumbnail_file_id") or row.get("thumb_source_message_id") else ""
    eligible=stream and mongo_stream.eligible(row.get("name"),row.get("kind"),row.get("file_size"))
    actions=f'<a class="watch" href="/cinema/watch/{ident}">▶ WATCH</a><a class="get" href="/cinema/download/{ident}">↓ DOWNLOAD</a>' if eligible else f'<a class="get" href="https://t.me/{esc(botname)}?start=f_{ident}" rel="noopener noreferrer">Open in Telegram</a>'
    actions+=episode_jump_button(row)
    # Keep the original Telegram fallback for non-browser-compatible media only.
    return f'<article class="card" data-file-id="{ident}"><a class="tile" href="/cinema/details/{ident}" aria-label="View details"><span aria-hidden="true">🎞</span>{thumb}</a><div class="item"><h3><a href="/cinema/details/{ident}">{name}</a></h3><p>{"VIP" if row.get("access")=="vip" else "Free"}</p></div><div class="file-actions">{actions}</div></article>'
def setup(store):
    token=store.files.name.removeprefix("files_")
    accounts=store.db["web_accounts_"+token]
    sessions=store.db["web_sessions_"+token]
    sessions.create_index("expires",expireAfterSeconds=0)
    return accounts,sessions

def public_origin(base):
    u=urlsplit(base)
    if u.scheme!="https" or not u.hostname or u.username or u.password:
        raise ValueError("Invalid public website URL")
    return f"https://{u.netloc}"

def public_landing(base,app_url):
    """The public root is a useful, database-free page for guests and crawlers."""
    import json
    canonical=public_origin(base)+"/"
    description="JK Cinema Club is the official home of the JK Cinema app. Discover the authorized media catalogue, music library, member tools and support."
    data=json.dumps({"@context":"https://schema.org","@type":"WebSite","name":"JK Cinema Club","alternateName":["JK Cinema","JK Cinema App"],"url":canonical},ensure_ascii=True).replace("<","\\u003c")
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="theme-color" content="#101827"><title>JK Cinema Club | JK Cinema App &amp; Official Website</title><meta name="description" content="{esc(description)}"><link rel="canonical" href="{esc(canonical)}"><meta property="og:title" content="JK Cinema Club"><meta property="og:description" content="{esc(description)}"><meta property="og:url" content="{esc(canonical)}"><script type="application/ld+json">{data}</script><style>
    *{{box-sizing:border-box}}body{{margin:0;background:#0b101a;color:#f5f0e6;font:16px/1.6 system-ui,sans-serif}}main,header,footer{{max-width:980px;margin:auto;padding:24px}}header{{display:flex;align-items:center;gap:12px;font-weight:800}}.mark{{display:grid;place-items:center;width:48px;height:48px;background:#efd18a;color:#14120e;border-radius:13px;font-size:23px}}.hero{{border:1px solid #6a5733;min-height:360px;display:flex;align-items:center;padding:clamp(25px,7vw,56px);border-radius:24px;background:linear-gradient(90deg,#101827 25%,#101827d9 58%,#10182755),url('/cinema/royal-hero.webp') center/cover}}.hero>div{{max-width:560px}}h1{{font-size:clamp(40px,7vw,64px);line-height:1.05;margin:0 0 18px;color:#f5d78b;letter-spacing:-1.5px}}h2{{font-size:25px;margin:0 0 8px}}p{{color:#c1c8d3;margin:0 0 18px}}a{{color:#f3d48b}}.actions{{display:flex;flex-wrap:wrap;gap:12px;margin-top:24px}}.button{{padding:13px 19px;border-radius:11px;background:#f1c86d;color:#1b160e;font-weight:750;text-decoration:none}}.secondary{{background:#1b2636;color:#f5d78b;border:1px solid #6a5733}}.features{{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:14px;margin-top:22px}}.features section{{padding:22px;border:1px solid #343c49;background:#141c29;border-radius:16px}}footer{{color:#a9b2bf;font-size:13px}}@media(max-width:540px){{main,header,footer{{padding:16px}}.hero{{min-height:320px}}}}
    </style></head><body><header><span class="mark">JK</span><span>JK CINEMA CLUB</span></header><main><section class="hero"><div><h1>JK Cinema Club</h1><p>{esc(description)}</p><div class="actions"><a class="button" href="/cinema">Open JK Cinema</a><a class="button secondary" href="{esc(app_url)}">Download Android app</a></div></div></section><div class="features"><section><h2>Movies &amp; series</h2><p>Browse authorized media in the catalogue and access available viewing options through your account.</p></section><section><h2>Music Zone</h2><p>Explore the music library and discover artist information.</p></section><section><h2>Member tools</h2><p>Manage your watchlist, viewing history, membership and support from the website.</p></section></div></main><footer>JK Cinema Club · Authorized content only</footer></body></html>"""

def register_public_routes(server,base,app_url,ready=lambda:True):
    from aiohttp import web
    origin=public_origin(base)
    async def homepage(req):
        if not ready():return web.Response(text="Starting",status=503,headers={"Retry-After":"30"})
        return web.Response(text=public_landing(origin,app_url),content_type="text/html",headers={"Cache-Control":"public, max-age=300","X-Content-Type-Options":"nosniff"})
    async def robots(req):
        return web.Response(text="User-agent: *\nDisallow: /cinema/\nDisallow: /cinema$\nDisallow: /watch/\nDisallow: /media/\nDisallow: /download/\nDisallow: /telegram\nDisallow: /health\nAllow: /cinema/royal-hero.webp\nSitemap: "+origin+"/sitemap.xml\n",content_type="text/plain")
    async def sitemap(req):
        return web.Response(text='<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>'+esc(origin)+'/</loc></url></urlset>',content_type="application/xml")
    server.router.add_get("/",homepage)
    server.router.add_get("/robots.txt",robots)
    server.router.add_get("/sitemap.xml",sitemap)

def register_routes(server,store,bot,base,stream=None):
    from aiohttp import web
    from datetime import datetime,timezone,timedelta
    from pymongo.errors import DuplicateKeyError
    from mongo_owner import check_origin,owner_session,owner_entitlement,COOKIE,OWNER_ID
    accounts,sessions=setup(store)
    # Use distinct cookie names; old website cookies never grant access.
    sid="jk_cinema_new_session"; csrf="jk_cinema_new_csrf"
    cache=OrderedDict()
    catalogue_count=(0,0)
    limits=OrderedDict()
    dbslots=asyncio.Semaphore(3)
    thumbslots=asyncio.Semaphore(2)
    authslots=asyncio.Semaphore(2)
    upcoming_movies=UpcomingMovies()
    async def db(fn,*args,**kwargs):
        try:await asyncio.wait_for(dbslots.acquire(),timeout=5)
        except TimeoutError:raise web.HTTPServiceUnavailable(text="Busy. Try again shortly.") from None
        try:return await asyncio.to_thread(fn,*args,**kwargs)
        finally:dbslots.release()
    def response(body,user=None,status=200,owner=False):
        return web.Response(text=page(body,user,owner),content_type="text/html",status=status,headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff","Referrer-Policy":"no-referrer","X-Frame-Options":"DENY"})
    async def user_of(req):
        raw=req.cookies.get(sid,"")
        if not re.fullmatch(r"[a-f0-9]{64}",raw):return None
        row=await db(sessions.find_one,{"_id":digest(raw),"expires":{"$gt":datetime.now(timezone.utc)}},{"user":1,"last_seen":1},max_time_ms=3000)
        if row and row.get("last_seen",0)<mf.now()-120:
            # At most one activity write per session per two minutes.
            try:await db(sessions.update_one,{"_id":digest(raw),"$or":[{"last_seen":{"$lt":mf.now()-120}},{"last_seen":{"$exists":False}}]},{"$set":{"last_seen":mf.now()}})
            except Exception:pass
        return row.get("user") if row else None
    def member_csrf(req):
        return digest("member-action:"+req.cookies.get(COOKIE if req.get("private_owner") else sid,""))
    async def checked_form(req):
        if not check_origin(req,base) or req.content_length is None or req.content_length>4096:raise web.HTTPForbidden()
        data=await req.post()
        if not hmac.compare_digest(str(data.get("csrf","")),member_csrf(req)):raise web.HTTPForbidden()
        return data
    def cookie(res,key,value,age):
        res.set_cookie(key,value,max_age=age,httponly=True,secure=True,samesite="Lax",path="/cinema")
    def form(signup,error="",token=None,status=None):
        token=token or secrets.token_hex(32)
        mode="signup" if signup else "login"
        title="Create new account" if signup else "Login"
        alternative='<a href="/cinema/login">Already registered? Login</a>' if signup else '<a href="/cinema/signup">Create new account</a>'
        title="Create New <em>Account.</em>" if signup else "Welcome <em>Back.</em>"
        alternative='<a class="secondary auth-switch" href="/cinema/login">Already have an account? LOGIN →</a>' if signup else '<a class="secondary auth-switch" href="/cinema/signup">New member? CREATE ACCOUNT →</a>'
        label="Choose Username" if signup else "Your Username"
        passlabel="Create Password" if signup else "Your Password"
        submit="CREATE NEW ACCOUNT →" if signup else "LOGIN →"
        description="Create your own cinema account. Telegram is not required." if signup else "Sign in with your existing MongoDB website account."
        body=f'<section id="login" class="login-panel cinema-entry"><header class="cinema-entry-banner"><span class="brand-mark">JK</span><div class="cinema-entry-name">JK CINEMA CLUB</div></header><div class="cinema-entry-body"><p id="login-kicker" class="eyebrow">YOUR CINEMA ACCOUNT</p><h1 id="login-title">{title}</h1><p id="login-description">{description}</p><div class="notice auth-notice">{esc(NOTICE)}</div><form id="auth" method="post" action="/cinema/{mode}">{alternative}<input type="hidden" name="csrf" value="{token}"><label for="username">{label}<input id="username" name="username" autocomplete="username" required minlength="3" maxlength="32" pattern="[A-Za-z0-9_]{{3,32}}" placeholder="e.g. rahul_2026"><small class="auth-help">3–32 letters, numbers or underscores</small></label><label for="password">{passlabel}<input id="password" name="password" type="password" autocomplete="{"new-password" if signup else "current-password"}" required minlength="10" maxlength="128" placeholder="Your password"><small class="auth-help">At least 10 characters.</small></label><button class="primary" type="submit">{submit}</button></form><p role="status" class="error">{esc(error)}</p><a class="secondary apk-download" href="https://github.com/sunil143786/vip-movie-bot/releases/download/jk-cinema-android-v1.0/JK-Cinema.apk" rel="noopener">↓ DOWNLOAD ANDROID APP</a><details class="owner-login"><summary>◆ Owner Login</summary><a class="secondary" href="/cinema/owner">PRIVATE OWNER LOGIN →</a></details></div></section>'
        res=response(body,status=status if status is not None else (400 if error else 200))
        cookie(res,csrf,token,1800)
        return res
    def permit(key,maximum=8):
        now=time.monotonic()
        while limits and next(iter(limits.values()))[0]<now-600:limits.popitem(last=False)
        start,count=limits.get(key,(now,0))
        if now-start>600:start,count=now,0
        if count>=maximum:return False
        if key not in limits and len(limits)>=2048:return False
        limits[key]=(start,count+1);limits.move_to_end(key)
        return True
    async def auth(req):
        signup=req.path.endswith("signup")
        if req.method=="GET":return form(signup)
        if req.content_length is None or req.content_length>4096:return form(signup,"Invalid request. Please open a fresh login or signup page.",status=400)
        if not check_origin(req,base):return form(signup,"Request blocked. Open the website directly and try again.",status=403)
        data=await req.post()
        token=req.cookies.get(csrf,"")
        supplied=data.get("csrf","")
        if not isinstance(supplied,str) or not re.fullmatch(r"[a-f0-9]{64}",token) or not hmac.compare_digest(token,supplied):return form(signup,"Login form expired or cookies disabled. Please try again, or open in Chrome. Old account? Choose Create New Account.",status=403)
        name=str(data.get("username","")).strip().lower()
        password=str(data.get("password",""))
        if not USERNAME.fullmatch(name) or not 10<=len(password)<=128:return form(signup,"Use 3–32 letters/numbers/underscores and a password of 10–128 characters.")
        if not permit("user:"+name) or not permit("ip:"+str(req.remote),120) or authslots.locked():raise web.HTTPTooManyRequests(text="Too many attempts. Try again later.")
        async with authslots:
            if signup:
                salt=secrets.token_hex(16)
                ph=await asyncio.to_thread(password_hash,password,salt)
                try:await db(accounts.insert_one,{"_id":name,"salt":salt,"password_hash":ph,"created":datetime.now(timezone.utc)})
                except DuplicateKeyError:return form(signup,"Username already taken. Choose another.")
            else:
                row=await db(accounts.find_one,{"_id":name},max_time_ms=3000)
                salt=row["salt"] if row else "0"*32
                ph=await asyncio.to_thread(password_hash,password,salt)
                if not row or not hmac.compare_digest(ph,row["password_hash"]):return form(signup,"Incorrect username or password. Old Neon account? Create a new account with a new username. Already using the new website? Check your password.")
        raw=secrets.token_hex(32)
        old=req.cookies.get(sid,"")
        if re.fullmatch(r"[a-f0-9]{64}",old):await db(sessions.delete_one,{"_id":digest(old)})
        await db(sessions.insert_one,{"_id":digest(raw),"user":name,"last_seen":mf.now(),"expires":datetime.now(timezone.utc)+timedelta(seconds=SESSION_AGE)})
        res=web.HTTPSeeOther("/cinema")
        cookie(res,sid,raw,SESSION_AGE)
        res.del_cookie(csrf,path="/cinema")
        if signup:await mf.event_log(bot,"👤 WEBSITE NEW MEMBER • #NewUser\n━━━━━━━━━━━━━━━━\nAccount: "+name+"\n"+mf.log_stamp())
        return res
    async def logout(req):
        if req.headers.get("Origin","").rstrip("/")!=base.rstrip("/"):raise web.HTTPForbidden()
        raw=req.cookies.get(sid,"")
        if re.fullmatch(r"[a-f0-9]{64}",raw):await db(sessions.delete_one,{"_id":digest(raw)})
        res=web.HTTPSeeOther("/cinema/login")
        res.del_cookie(sid,path="/cinema")
        return res
    async def catalog(req):
        user,member=await account(req)
        is_owner=user==OWNER_ID
        query=req.query.get("q","").strip()[:150]
        mode=req.query.get("mode","latest")
        if mode not in ("latest","trending","continue","history","watchlist"):mode="latest"
        try:p=max(1,min(1000,int(req.query.get("p","1"))))
        except ValueError:p=1
        selections={}
        match=website_search_match(query) if query else mongo_filter("all",query,selections,True)
        projection={"name":1,"access":1,"thumbnail_file_id":1,"thumb_source_message_id":1,"kind":1,"file_size":1}
        def fetch():
            if mode in ("continue","history","watchlist"):
                history=(member.get({"continue":"watch_history","history":"download_history","watchlist":"watchlist"}[mode]) or [])[:30]
                ids=list(dict.fromkeys(e["file"] for e in history))
                docs={r["_id"]:r for r in store.files.find({"$and":[match,{"_id":{"$in":ids}}]},projection).max_time_ms(3000)}
                return [docs[i] for i in ids if i in docs][(p-1)*PAGE:p*PAGE+1]
            if mode=="trending":match["web_views"]={"$gt":0}
            sort=[("web_views",-1),("_id",-1)] if mode=="trending" else [("live_uploaded_at",-1),("indexed_at",-1),("_id",-1)]
            return list(store.files.find(match,projection).sort(sort).skip((p-1)*PAGE).limit(PAGE+1).max_time_ms(5000))
        rows=await db(fetch)
        original=query
        suggestions=[]
        if not rows and query and p==1 and mode in ("latest","trending") and permit("spelling:"+user,12):
            fixed,suggestions=await db(spelling_candidates,store.files,query)
            if fixed and fixed!=query.casefold():
                old_match=match
                match=website_search_match(fixed)
                found=await db(fetch)
                if found:query,rows=fixed,found
                else:match=old_match
        now=time.monotonic()
        nonlocal catalogue_count
        if catalogue_count[0]<now:
            catalogue_count=(now+60,await db(store.files.estimated_document_count))
        policy=await db(mf.settings,store)
        vip=member.get("vip_expiry",0)>mf.now()
        verified=member.get("verified_until",0)>mf.now()
        access="Website free access" if policy.get("web_free_mode") else "VIP active • verification-free" if vip else "Free access active" if verified or not policy.get("verify_enabled") else "Verification required"
        verify_control='<a class="secondary" href="/cinema/verify">♻ VERIFY FREE ACCESS</a><a class="secondary" href="/cinema/vip">◆ GET VIP</a>' if access=="Verification required" else ""
        if verified and not (vip or policy.get("web_free_mode")):
            access+=" · "+str(max(1,(member["verified_until"]-mf.now()+59)//60))+" min remaining"
        if is_owner and not vip:access+=" · No active VIP"
        nav="".join(f'<a class="{"active" if mode==key else ""}" href="/cinema?mode={key}"><span>{symbol}</span>{label}</a>' for key,symbol,label in (("latest","▣","Movies"),("continue","▷","Continue Watching"),("history","↓","Download History"),("watchlist","★","Watchlist")))
        nav=nav.replace("</a><a", "</a><a href='/cinema/music'><span>♫</span>Music Zone</a><a",1)
        nav+='<a href="'+('/cinema/owner?view=support' if is_owner else '/cinema/support')+'"><span>☏</span>Live Chat</a>'
        logout_control=owner_logout(member) if is_owner else '<form method="post" action="/cinema/logout"><button class="secondary">↪ LOG OUT</button></form>'
        heading="Search results for "+esc(query) if query else {"latest":"Latest uploads","trending":"Trending movies","continue":"Continue watching","history":"Download history","watchlist":"Your watchlist"}[mode]
        body=f'<section class="royal-home"><section class="royal-hero"><div class="royal-hero-copy"><p class="eyebrow">WELCOME BACK, {("OWNER" if is_owner else esc(user.upper()))}</p><h1>Unlimited <em>Entertainment.</em></h1><p>Movies, series &amp; music. No Telegram required for supported browser media.</p><a class="primary royal-cta" href="#catalogue">▶ Explore Movies</a></div></section><div class="library-live royal-live"><span class="live-status static">CATALOGUE</span><div class="library-count"><span>Movies &amp; series files:</span><strong>{catalogue_count[1]:,}</strong></div></div><form class="search royal-search" action="/cinema#catalogue" role="search"><span aria-hidden="true">⌕</span><input name="q" value="{esc(query)}" placeholder="Search movie or series" maxlength="150" aria-label="Search"><button>FIND</button></form><nav class="royal-nav" aria-label="Cinema navigation">{nav}</nav><section class="royal-access"><div class="hero-bottom"><span class="muted">Your access</span><strong>{access}</strong></div>{verify_control}<a class="secondary" href="/cinema/coming">🗓 COMING SOON</a></section><div class="section-title" id="catalogue"><h2>{heading}</h2><div class="section-tools"><a class="text-button" href="/cinema?mode=trending">↗ Trending</a><a class="text-button" href="/cinema">↻ Refresh</a></div></div>'
        if query!=original:
            body+=f'<div class="notice">✨ Smart search: Showing results for <strong>{esc(query.title())}</strong> instead of {esc(original)}.</div>'
        elif not rows and suggestions:
            body+='<section class="notice"><h3>✨ Did you mean?</h3><div class="profile-actions">'+''.join(f'<a class="secondary" href="/cinema?{esc(urlencode({"q":s,"mode":mode}))}#catalogue">{esc(s.title())}</a>' for s in suggestions)+'</div></section>'
        if mode=="history":body+='<p class="small">Requested downloads, not confirmed completions.</p>'
        if mode=="continue":body+='<p class="small">Previously opened movies. Playback position is not stored.</p>'
        stream_enabled,_=mf.stream_policy(policy)
        body+='<div class="results" id="catalogue-results">'+''.join(card(r,bot.username,bool(stream_enabled and stream and mongo_stream.mtproto_configured())) for r in rows[:PAGE])+'</div>' if rows else '<p class="catalogue-empty">No results yet.</p>'
        path=lambda n:"/cinema?"+urlencode({"q":query,"mode":mode,"p":n,**selections})+"#catalogue"
        body+='<nav class="nav" id="catalogue-pagination">'+(f'<a class="button" href="{esc(path(p-1))}">Previous</a>' if p>1 else '<span></span>')+(f'<a class="button" data-catalogue-more href="{esc(path(p+1))}">Load more ↓</a>' if len(rows)>PAGE and p<1000 else '')+'</nav><p id="catalogue-load-status" class="small" role="status"></p><details class="royal-settings"><summary>App &amp; account options</summary><div class="profile-actions"><a class="secondary" href="/cinema/profile">My Account</a><a class="secondary" href="https://github.com/sunil143786/vip-movie-bot/releases/download/jk-cinema-android-v1.0/JK-Cinema.apk">↓ DOWNLOAD ANDROID APP</a>'+logout_control+'</div></details></section>'
        body+=CATALOGUE_PAGING_SCRIPT
        return response(body+access_popup(user,member),user)
    youtube_music=YoutubeMusic()
    async def music_page(req):
        user,_=await account(req)
        query=req.query.get("q","").strip()[:100]
        language=req.query.get("language","")
        if language not in ("Hindi","Bhojpuri","Punjabi","Tamil","Telugu","Marathi","Bengali","English","Other"):language=""
        mode=req.query.get("mode","search" if query else "trending")
        if mode not in ("latest","trending","search"):mode="trending"
        music=store.db["music_"+store.files.name.removeprefix("files_")]
        clauses=[]
        if query:clauses.append({"$or":[{key:{"$regex":re.escape(query),"$options":"i"}} for key in ("title","artist","name")]})
        if language:
            tagged={"language":language}
            if language!="Other":
                literal={"$regex":r"(^|[^a-zA-Z])"+re.escape(language)+r"([^a-zA-Z]|$)","$options":"i"}
                clauses.append({"$or":[tagged,{"title":literal},{"name":literal}]})
            else:clauses.append({"$or":[tagged,{"language":{"$exists":False}}]})
        if mode=="trending":clauses.append({"plays":{"$gt":0}})
        match={"$and":clauses} if clauses else {}
        try:p=max(1,min(1000,int(req.query.get("p",1))))
        except ValueError:p=1
        rows=await db(lambda:list(music.find(match,{"title":1,"artist":1,"name":1}).sort("created",-1).skip((p-1)*PAGE).limit(PAGE+1).max_time_ms(3000))) if mode=="latest" else []
        enabled=bool(stream and mongo_stream.mtproto_configured())
        results=""
        if mode=="latest" and not enabled:results+='<p class="notice">Audio streaming is not configured.</p>'
        for r in rows[:PAGE]:
            title=esc(r.get("title") or r.get("name") or "Untitled")
            artist=esc(r.get("artist") or "")
            if not is_mongo_id(r.get("_id")):continue
            play=f'<button type="button" class="button song-play" data-src="/cinema/music/audio/{r["_id"]}" data-title="{title}" data-artist="{artist}">▶ Play</button>' if enabled else ""
            results+=f'<article class="song-row"><div class="song-info"><b>{title}</b><p class="small">{artist}</p></div>{play}</article>'
        if not rows and mode=="latest":results+='<p class="catalogue-empty">'+("No matching songs." if query or language else "No trending library songs yet." if mode=="trending" else "No songs uploaded yet.")+'</p>'
        def link(n):return "/cinema/music?"+urlencode({"q":query,"language":language,"mode":mode,"p":n})
        results+='<nav class="nav">'+(f'<a class="button music-page" href="{esc(link(p-1))}">Previous</a>' if p>1 else '<span></span>')+(f'<a class="button music-page" href="{esc(link(p+1))}">Load more</a>' if len(rows)>PAGE and p<1000 else '')+'</nav>'
        youtube_key=os.getenv("YOUTUBE_API_KEY","").strip()
        if p==1 and youtube_key and mode!="latest":
            results+='<section class="youtube-results"><h2>'+("YouTube search" if query or language else "Trending on YouTube")+'</h2>'
            if permit("youtube:"+user,12):
                results+=await youtube_music.results(youtube_key,query,language)
            else:results+='<p class="small">Please wait before searching again.</p>'
            results+='</section>'
        elif mode!="latest" and not youtube_key:results+='<p class="notice">Online music search is not configured.</p>'
        if req.query.get("partial")=="1":return web.Response(text=results,content_type="text/html",headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff"})
        options='<option value="">All languages</option>'+''.join(f'<option{" selected" if x==language else ""}>{x}</option>' for x in ("Hindi","Bhojpuri","Punjabi","Tamil","Telugu","Marathi","Bengali","English","Other"))
        body='<section class="royal-home"><section class="royal-hero music-hero"><div class="royal-hero-copy"><p class="eyebrow">JK MUSIC ZONE</p><h1>Feel the <em>Music.</em></h1><p>Your music library.</p><a class="primary royal-cta" href="/cinema">← Movies</a></div></section>'
        body+=f'<form id="music-search" class="search royal-search" action="/cinema/music"><span>⌕</span><input name="q" value="{esc(query)}" maxlength="100" placeholder="Song, artist or movie"><button>FIND</button></form><div class="music-controls"><button type="button" class="button music-mode" data-mode="trending">↗ Trending</button><button type="button" class="button music-mode" data-mode="search">⌕ Search</button><button type="button" class="button music-mode" data-mode="latest">♫ Library</button><select id="music-language" aria-label="Language">{options}</select></div><p class="small" id="music-status" role="status"></p><section class="notice" id="youtube-now" hidden><strong id="youtube-title"></strong><button type="button" id="youtube-close" class="secondary">Close player</button><iframe id="youtube-frame" title="YouTube video player" style="width:100%;min-height:200px;aspect-ratio:16/9;border:0" allow="autoplay; encrypted-media; picture-in-picture; fullscreen" referrerpolicy="strict-origin-when-cross-origin" allowfullscreen></iframe><p class="small">If playback is restricted by the video owner, use the original link. <a id="youtube-open" target="_blank" rel="noopener noreferrer">Open on YouTube ↗</a></p></section><div id="music-results">{results}</div><section class="music-now" id="music-now" hidden><strong id="music-title"></strong><p class="small" id="music-artist"></p><audio id="music-audio" controls preload="none"></audio></section>'
        body+=MUSIC_SCRIPT
        return response(body+'</section>',user)
    async def music_audio(req):
        if not stream or not mongo_stream.mtproto_configured():raise web.HTTPServiceUnavailable()
        async def authorize(r):
            await account(r)
            if (await db(mf.settings,store)).get("maintenance"):raise web.HTTPServiceUnavailable()
            ident=r.match_info["ident"]
            if not re.fullmatch(r"[0-9]{18}",ident):raise web.HTTPNotFound()
            row=await db(store.db["music_"+store.files.name.removeprefix("files_")].find_one,{"_id":int(ident)},max_time_ms=3000)
            if not row or not mongo_stream.media_type(row["name"],"audio") or not isinstance(row["file_size"],int) or not 0<row["file_size"]<=100*1024**2:raise web.HTTPNotFound()
            return row["name"],row["file_id"],"audio",row["file_size"]
        result=await stream.transfer(req,authorize)
        if req.method=="GET" and result.status in (200,206) and (not req.headers.get("Range") or req.headers.get("Range","").startswith("bytes=0-")):
            try:await db(store.db["music_"+store.files.name.removeprefix("files_")].update_one,{"_id":int(req.match_info["ident"])},{"$inc":{"plays":1}})
            except Exception:pass
        return result
    def owner_logout(row):
        return f'<form method="post" action="/cinema/owner"><input type="hidden" name="csrf" value="{esc(row["owner_csrf"])}"><input type="hidden" name="action" value="logout"><button class="secondary">↪ LOG OUT</button></form>'
    async def profile(req):
        user,row=await account(req)
        if user==OWNER_ID:
            expiry=row.get("vip_expiry",0)
            active=expiry>mf.now()
            from zoneinfo import ZoneInfo
            label=("VIP until "+datetime.fromtimestamp(expiry,ZoneInfo("Asia/Kolkata")).strftime("%d %b %Y, %I:%M %p IST")) if active else "No active VIP"
            return response('<section class="auth"><h1>👤 My account</h1><p>◆ OWNER</p><div class="notice">'+esc(label)+'</div><div class="profile-actions"><a class="primary" href="/cinema/vip">◆ GET VIP</a><a class="secondary" href="/cinema/owner">◆ PRIVATE OWNER</a><a class="secondary" href="/cinema/owner?view=members">Manage members</a><a class="secondary" href="/cinema/owner?view=payments">Payment approvals</a><a class="secondary" href="https://github.com/sunil143786/vip-movie-bot/releases/download/jk-cinema-android-v1.0/JK-Cinema.apk">↓ DOWNLOAD ANDROID APP</a>'+owner_logout(row)+'<a class="secondary" href="/cinema">← HOME</a></div></section>',user)
        active=row.get("vip_expiry",0)>mf.now()
        from zoneinfo import ZoneInfo
        expiry=datetime.fromtimestamp(row["vip_expiry"],ZoneInfo("Asia/Kolkata")).strftime("%d %b %Y, %I:%M %p IST") if active else "Free member"
        policy=await db(mf.settings,store)
        trial_form='' if row.get("trial_used") or active or policy.get("web_free_mode") else f'<form method="post" action="/cinema/trial"><input type="hidden" name="csrf" value="{member_csrf(req)}"><button class="secondary">🎁 5-MINUTE FREE TRIAL</button></form>'
        return response(f'<section class="auth"><h1>👤 My account</h1><p>{esc(user)}</p><div class="notice">{"VIP until " if active else ""}{esc(expiry)}</div><div class="profile-actions"><a class="primary" href="/cinema/vip">◆ VIP MEMBERSHIP</a><a class="secondary" href="/cinema?mode=continue">Continue Watching</a><a class="secondary" href="/cinema?mode=history">Download History</a><a class="secondary" href="/cinema?mode=watchlist">Watchlist</a>{trial_form}<a class="secondary" href="/cinema/owner">Private owner login</a><a class="secondary" href="/cinema/support">💬 LIVE CHAT</a><a class="secondary" href="https://t.me/Mr_JkDev">Telegram Support</a><a class="secondary" href="https://github.com/sunil143786/vip-movie-bot/releases/download/jk-cinema-android-v1.0/JK-Cinema.apk">↓ DOWNLOAD ANDROID APP</a><form method="post" action="/cinema/logout"><button class="secondary">↪ LOG OUT</button></form><a class="secondary" href="/cinema">Back</a></div></section>',user)
    async def thumbnail(req):
        await account(req)
        ident=req.match_info["ident"]
        if not re.fullmatch(r"[0-9]{18}",ident) or not is_mongo_id(int(ident)):raise web.HTTPNotFound()
        key=int(ident)
        now=time.monotonic()
        item=cache.get(key)
        if item and item[0]>now:
            cache.move_to_end(key)
            return web.Response(body=item[1],content_type=item[2],headers={"Cache-Control":"private,max-age=300","X-Content-Type-Options":"nosniff"})
        try:await asyncio.wait_for(thumbslots.acquire(),timeout=25)
        except TimeoutError:raise web.HTTPServiceUnavailable() from None
        try:
            row=await db(store.files.find_one,{"_id":key},{"thumbnail_file_id":1,"file_id":1,"unique_file_id":1,"thumb_source_channel":1,"thumb_source_message_id":1},max_time_ms=3000)
            result=await load_catalogue_thumbnail(bot,stream,row)
            if not result:raise web.HTTPNotFound()
            data,mime=result
            cache[key]=(now+300,data,mime);cache.move_to_end(key)
            while len(cache)>24:cache.popitem(last=False)
        finally:thumbslots.release()
        return web.Response(body=data,content_type=mime,headers={"Cache-Control":"private,max-age=300","X-Content-Type-Options":"nosniff"})

    async def account(req):
        owner=await owner_session(req,store,db)
        if owner:
            req["private_owner"]=True
            row=await db(store.state.find_one,{"_id":OWNER_ID},{"watch_history":1,"download_history":1,"watchlist":1,"vip_expiry":1,"verified_until":1},max_time_ms=3000) or {}
            return OWNER_ID,{**row,"trial_used":True,"owner_csrf":owner["csrf"]}
        user=await user_of(req)
        if not user:raise web.HTTPSeeOther("/cinema/login")
        row=await db(accounts.find_one,{"_id":user},{"vip_expiry":1,"verified_until":1,"banned":1,"watch_history":1,"download_history":1,"watchlist":1,"trial_used":1},max_time_ms=3000)
        if not row:
            res=web.HTTPSeeOther("/cinema/login")
            res.del_cookie(sid,path="/cinema")
            raise res
        if row.get("banned"):raise web.HTTPForbidden()
        return user,row
    async def website_media(req,screen=False):
        user,row=await account(req)
        ident=req.match_info["ident"]
        if not re.fullmatch(r"[0-9]{18}",ident):raise web.HTTPNotFound()
        doc=await db(store.get_file,int(ident))
        if not doc or not mongo_stream.eligible(doc["name"],doc["kind"],doc.get("file_size")):raise web.HTTPNotFound()
        policy=await db(mf.settings,store)
        if not mf.stream_policy(policy)[0]:raise web.HTTPForbidden(text="Browser streaming is disabled.")
        reason=mf.web_access_reason(policy,row,doc)
        if reason=="maintenance":raise web.HTTPServiceUnavailable()
        if reason=="banned":raise web.HTTPForbidden()
        if reason:
            if screen:raise web.HTTPSeeOther("/cinema/"+reason)
            raise web.HTTPForbidden(text="VIP or verification required.")
        return user,doc
    async def remember(user,ident,field):
        # One per movie, 30 recent entries per account. This does not track completion.
        await db((store.state if user==OWNER_ID else accounts).update_one,{"_id":user},[{"$set":{field:{"$slice":[{"$concatArrays":[[{"file":ident,"at":mf.now()}],{"$filter":{"input":{"$ifNull":["$"+field,[]]},"as":"entry","cond":{"$ne":["$$entry.file",ident]}}}]},30]}}}],upsert=user==OWNER_ID)
    async def trial_page(req):
        user,_=await account(req)
        if user==OWNER_ID:raise web.HTTPForbidden()
        await checked_form(req)
        policy=await db(mf.settings,store)
        if policy.get("web_free_mode") or policy.get("maintenance"):raise web.HTTPForbidden()
        ok=await db(mf.web_trial,store,user)
        return response("<h1>"+("🎁 5-minute VIP trial activated" if ok else "Free trial already used")+"</h1><a class='button' href='/cinema/profile'>Back</a>",user)
    async def coming_page(req):
        user,_=await account(req)
        manual=await db(mf.coming_rows,store)
        rows=await upcoming_movies.rows()
        today=release_today()
        body=RELEASE_STYLE+'<section class="royal-home"><div class="release-top"><h1>🗓 Coming Soon</h1><a class="secondary" href="/cinema">← Movies</a></div><p class="release-note">Upcoming movies in India. Release dates may change. These are cinema release announcements, not promises of availability in JK Cinema.</p>'
        if manual:
            body+='<h2>JK Announcements</h2><div class="release-list">'+release_cards(manual,today)+'</div>'
        body+='<h2>Upcoming releases</h2><div class="release-list">'+(release_cards(rows,today) or '<p>No dated releases available right now. Check again later.</p>')+'</div>'
        if upcoming_movies.error:body+='<p class="release-note">Automatic calendar is temporarily unavailable. Showing available dated announcements.</p>'
        elif upcoming_movies.updated:body+=f'<p class="release-note">Public calendar checked: {esc(upcoming_movies.updated)} · Data from Wikidata. Refreshes every six hours when visited.</p>'
        else:body+='<p class="release-note">Automatic calendar is updating. Announced dates are shown in the meantime.</p>'
        return response(body+'<a class="button" href="/cinema/coming">↻ Refresh</a></section>',user)
    async def episode_jump(req):
        user,_=await account(req)
        value=req.match_info["ident"]
        if not re.fullmatch(r"[0-9]{18}",value):raise web.HTTPNotFound()
        doc=await db(store.get_file,int(value))
        context=episode_jump_context(doc.get("name")) if doc else None
        if not context:raise web.HTTPNotFound(text="This file has no identifiable series or episode.")
        identity,season,current=context
        series_name=" ".join(identity).title()
        target=req.query.get("episode","")
        season_arg=req.query.get("season",str(season))
        if not re.fullmatch(r"[0-9]{1,3}",season_arg) or not 0<=int(season_arg)<=999:raise web.HTTPBadRequest(text="Invalid season")
        chosen_season=int(season_arg)
        body=f'<section class="royal-home"><h1>↪ Episode Jump</h1><h2>{esc(series_name)}</h2><p class="small">Current: {"Season "+str(season) if season else "Season not labeled"} · {"Episode "+str(current) if current is not None else "Episode range or unknown"}</p><form class="catalogue-filters" action="/cinema/episode/{value}" method="get"><label>Season<input type="number" name="season" min="0" max="999" inputmode="numeric" value="{chosen_season}" required></label><label>Episode number<input type="number" name="episode" min="1" max="9999" inputmode="numeric" placeholder="e.g. 214" value="{esc(target)}" required></label><button class="button">GO TO EPISODE ➜</button></form><p class="small">Use season 0 for files without a season label.</p>'
        if target:
            if not re.fullmatch(r"[0-9]{1,4}",target) or not 1<=int(target)<=9999:raise web.HTTPBadRequest(text="Invalid episode number")
            try:
                rows=await db(episode_jump_rows,store,doc,chosen_season,int(target))
                if rows:
                    policy=await db(mf.settings,store)
                    can_stream=bool(mf.stream_policy(policy)[0] and stream and mongo_stream.mtproto_configured())
                    body+=f'<h2>Episode {int(target)} · Available files ({len(rows)})</h2><div class="results">'+''.join(card(row,bot.username,can_stream) for row in rows)+'</div>'
                else:body+='<p class="notice">No matching file for this series, season and episode was found. Try another episode number.</p>'
            except Exception:
                body+='<p class="notice">Episode lookup is temporarily unavailable. Please try again.</p>'
        return response(body+'<p><a class="secondary" href="/cinema">← Movies</a></p></section>',user)

    async def details_page(req):
        user,member=await account(req)
        value=req.match_info["ident"]
        if not re.fullmatch(r"[0-9]{18}",value):raise web.HTTPNotFound()
        ident=int(value)
        doc=await db(store.get_file,ident)
        if not doc:raise web.HTTPNotFound()
        saved=any(e.get("file")==ident for e in member.get("watchlist",[]))
        if req.method=="POST":
            form=await checked_form(req)
            action=form.get("action")
            if action=="save":await remember(user,ident,"watchlist")
            elif action=="remove":await db((store.state if user==OWNER_ID else accounts).update_one,{"_id":user},{"$pull":{"watchlist":{"file":ident}}})
            else:raise web.HTTPBadRequest()
            raise web.HTTPSeeOther("/cinema/details/"+value)
        policy=await db(mf.settings,store)
        body='<h1>'+esc(doc["name"])+'</h1>'+card(doc,bot.username,bool(mf.stream_policy(policy)[0] and stream and mongo_stream.mtproto_configured()))
        try:variants,episodes=await db(related_media,store,doc)
        except Exception:variants,episodes=[],[]
        body+=versions_panel(doc,variants)
        try:next_row=await db(next_episode_file,store,doc)
        except Exception:next_row=None
        body+=next_episode_button(next_row)
        if episodes:
            body+='<h2>Episodes</h2><div class="profile-actions">'
            for r in episodes:
                season,episode=series_tags(r["name"])
                quality,_=media_labels(r["name"])
                body+=f'<a class="button" href="/cinema/details/{r["_id"]}">S{season:02d} E{episode:02d} {esc(quality or "")}</a>'
            body+='</div>'
        body+=f'<form method="post"><input type="hidden" name="csrf" value="{member_csrf(req)}"><input type="hidden" name="action" value="{"remove" if saved else "save"}"><button class="secondary">{"Remove from watchlist" if saved else "⭐ Save to watchlist"}</button></form>'
        return response(body+'<p><a class="button" href="/cinema">Back</a></p>',user)
    async def issue_player(req,user,doc):
        # External apps have no browser cookies. Grant only this file and session.
        raw=req.cookies.get(COOKIE if user==OWNER_ID else sid,"")
        if not re.fullmatch(r"[a-f0-9]{64}",raw):return None
        policy=await db(mf.settings,store)
        enabled,epoch=mf.stream_policy(policy)
        if not enabled:return None
        token=secrets.token_urlsafe(32)
        await db(store.state.insert_one,{"_id":"webplayer:"+digest(token),"user":user,
            "session":digest(raw),"file":doc["_id"],"file_digest":digest(doc["file_id"]),
            "stream_epoch":epoch,"expire_at":datetime.now(timezone.utc)+timedelta(seconds=mongo_stream.LINK_TTL)})
        return token

    async def player_authorize(req):
        token=req.match_info["token"]
        if not mongo_stream.TOKEN_RE.fullmatch(token):raise web.HTTPNotFound()
        now=datetime.now(timezone.utc)
        grant=await db(store.state.find_one,{"_id":"webplayer:"+digest(token),"expire_at":{"$gt":now}},max_time_ms=3000)
        if not grant:raise web.HTTPNotFound(text="Private player link expired. Reopen the watch page.")
        user=grant["user"]
        if user==OWNER_ID:
            owner=await db(store.state.find_one,{"_id":"ownersession:"+grant["session"],"expire_at":{"$gt":now}},max_time_ms=3000)
            if not owner or not await db(store.state.find_one,{"_id":"owner:credential","version":owner["version"]},{"_id":1},max_time_ms=3000):raise web.HTTPForbidden()
            row=await db(owner_entitlement,store)
        else:
            session=await db(sessions.find_one,{"_id":grant["session"],"user":user,"expires":{"$gt":now}},max_time_ms=3000)
            if not session:raise web.HTTPForbidden(text="Session expired or signed out.")
            row=await db(accounts.find_one,{"_id":user},{"vip_expiry":1,"verified_until":1,"banned":1},max_time_ms=3000)
            if not row:raise web.HTTPForbidden()
        policy=await db(mf.settings,store)
        enabled,epoch=mf.stream_policy(policy)
        if not enabled or epoch!=grant["stream_epoch"]:raise web.HTTPForbidden(text="Player link revoked.")
        doc=await db(store.get_file,grant["file"])
        if not doc or digest(doc["file_id"])!=grant["file_digest"] or not mongo_stream.eligible(doc["name"],doc["kind"],doc.get("file_size")):raise web.HTTPNotFound()
        if mf.web_access_reason(policy,row,doc):raise web.HTTPForbidden(text="VIP or verification required.")
        return doc["name"],doc["file_id"],doc["kind"],doc["file_size"]

    async def external_player(req):
        if not stream or not mongo_stream.mtproto_configured():raise web.HTTPServiceUnavailable()
        return await stream.transfer(req,player_authorize)

    async def watch(req):
        if not stream or not mongo_stream.mtproto_configured():raise web.HTTPServiceUnavailable(text="Browser media not configured")
        user,doc=await website_media(req,screen=True)
        ident=doc["_id"]
        try:
            await remember(user,ident,"watch_history")
            await db(store.files.update_one,{"_id":ident},{"$inc":{"web_views":1}})
        except Exception:pass
        stream.warm(doc["file_id"])
        players=""
        try:
            origin=mongo_stream.browser_base()
            token=await issue_player(req,user,doc) if origin else None
            if token:
                players=mongo_stream.player_controls(origin+mongo_stream.player_path("/cinema/player",token,doc["name"],doc["kind"]),doc["name"],doc["kind"])
        except Exception:
            players='<p class="notice">External player link unavailable. Browser playback is still available.</p>'
        body=f'<h1>{esc(doc["name"])}</h1><video controls playsinline preload="none" style="width:100%;max-height:70vh;background:#000" src="/cinema/media/{ident}"></video>{players}<p><a class="button" href="/cinema/download/{ident}">Download file</a> <a class="button" href="/cinema">Back</a></p><p>Choose an installed player if the browser does not support this format.</p>'
        try:next_row=await db(next_episode_file,store,doc)
        except Exception:next_row=None
        return response(body+next_episode_button(next_row,True)+episode_jump_button(doc),user)
    async def stream_file(req):
        if not stream or not mongo_stream.mtproto_configured():raise web.HTTPServiceUnavailable()
        async def authorize(r):
            user,doc=await website_media(r,screen=r.path.startswith("/cinema/download/") and not r.headers.get("Range"))
            if r.path.startswith("/cinema/download/") and not r.headers.get("Range") and r.method=="GET":
                try:await remember(user,doc["_id"],"download_history")
                except Exception:pass
            return doc["name"],doc["file_id"],doc["kind"],doc["file_size"]
        return await stream.transfer(req,authorize)
    async def vip_page(req):
        user,row=await account(req)
        active=row.get("vip_expiry",0)>mf.now()
        qr,enabled=await db(mf.website_qr,store)
        policy=await db(mf.settings,store)
        if req.method=="POST":
            if not enabled or policy.get("web_free_mode"):raise web.HTTPForbidden()
            data=await checked_form(req)
            quote=await db(mf.web_quote,store,user,str(data.get("quote","")))
            if not quote:return response("<h1>Payment quote expired.</h1><p>Contact support if you have already paid.</p><a href='/cinema/vip'>Back</a>",user,400)
            key=await db(mf.submit_utr,store,str(data.get("utr","")),web_user=user,quote=quote)
            if not key:return response("<h1>Invalid or previously submitted receipt.</h1><a href='/cinema/vip'>Back</a>",user,400)
            # Saved receipt remains visible in the website owner panel even if Telegram delivery fails.
            await mf.notify_receipt(bot,int(os.environ["ADMIN_ID"]),key,quote,str(data["utr"]),user,website=True)
            return response("<h1>Receipt submitted</h1><p>VIP activates only after the owner checks actual payment.</p><a class='button' href='/cinema'>Back</a>",user)
        from zoneinfo import ZoneInfo
        expiry=datetime.fromtimestamp(row["vip_expiry"],ZoneInfo("Asia/Kolkata")).strftime("%d %b %Y, %I:%M %p IST") if active else ""
        body=f'<section class="vip-ticket-modal" style="max-width:560px;margin:20px auto;border:1px solid #9b773d;border-radius:16px;background:#101722;--ticket-dark:#101722"><div class="modal-head"><h2>VIP Membership</h2></div><p class="notice">{"Active until "+esc(expiry) if active else "Not active"} · Website VIP</p>'
        if policy.get("web_free_mode"):return response("<h1>Website access is free</h1><p>No VIP purchase is required right now. Existing receipts remain in the owner payment queue.</p><a class='button' href='/cinema'>Continue</a>",user)
        selected=req.query.get("plan","")
        quote=await db(mf.create_web_quote,store,user,selected) if selected in mf.PLAN_MAP and enabled else None
        if quote:
            token,label,days,price=quote
            body+=f'<div class="ticket-pay-view"><h2>📲 BharatPe payment</h2><div class="payment-ticket"><div class="payment-duration"><strong>{days} Day</strong><span>VIP Plan</span></div><strong class="payment-amount">₹{price}</strong></div><div class="payment-qr"><img class="qr" style="max-width:240px;width:100%;background:white;border:8px solid white;border-radius:10px" src="/cinema/paymentqr" alt="Payment QR unavailable" onload="document.getElementById(\'pay-submit\').disabled=false" onerror="this.hidden=true;this.nextElementSibling.hidden=false"><p hidden class="error">QR unavailable. Do not pay until the owner restores the correct QR.</p></div><ol class="payment-steps"><li>Check the merchant recipient and pay exactly ₹{price}.</li><li>Enter the actual 12-digit UTR / RRN.</li><li>Wait for admin approval. Never share your UPI PIN or OTP.</li></ol><form class="payform" method="post" action="/cinema/vip"><input type="hidden" name="csrf" value="{member_csrf(req)}"><input type="hidden" name="quote" value="{token}"><label>Payment UTR / RRN<input name="utr" pattern="[0-9]{12}" inputmode="numeric" minlength="12" maxlength="12" required placeholder="Enter 12-digit UTR"></label><button id="pay-submit" class="primary" disabled>SUBMIT FOR APPROVAL</button></form><a class="button" href="/cinema/vip">‹ Back to plans</a></div>'
        else:
            body+='<div class="ticket-view"><div class="notice">💎 No shortlink verification · Watch &amp; download · One-time payment</div><h3 class="ticket-heading">Choose plan</h3><div class="ticket-list">'
            for key,label,days,price in await db(mf.plans,store,"web"):
                body+=f'<div class="gold-ticket"><div class="ticket-duration"><span class="ticket-icon">▣</span><div class="ticket-label"><strong>{esc(label)}</strong><small>{days} days</small></div></div><strong class="ticket-price">₹{price}</strong>'
                body+=f'<a class="ticket-choose" href="/cinema/vip?plan={key}">Choose</a>' if enabled else '<span class="ticket-choose">Unavailable</span>'
                body+='</div>'
            body+='</div></div>'
            if not enabled:body+='<p>Website QR payment is not enabled. Contact the administrator.</p>'
        receipts=await db(lambda:list(store.state.find({"_id":{"$regex":"^utr:"},"web_user":user},{"status":1,"created":1,"days":1,"price":1}).sort("created",-1).limit(5)))
        if receipts:
            body+="<h2>Payment status</h2>"+"".join(f'<div class="notice">₹{r["price"]} · {r["days"]} days · {esc(r["status"].upper())}</div>' for r in receipts)
        body+='<p><a class="button" href="https://t.me/Mr_JkDev" rel="noopener noreferrer">Payment support</a></p>'
        return response(body+"<p><a class='button' href='/cinema'>Back</a></p></section>",user)
    async def paymentqr(req):
        await account(req)
        fid,enabled=await db(mf.website_qr,store)
        if not enabled:raise web.HTTPNotFound()
        try:
            f=await asyncio.wait_for(bot.get_file(fid),timeout=8)
            if not f.file_size or f.file_size>MAX_THUMB:raise ValueError()
            data=bytes(await asyncio.wait_for(f.download_as_bytearray(),timeout=8))
            mime=image_type(data)
            if not mime:raise ValueError()
        except Exception:raise web.HTTPNotFound() from None
        return web.Response(body=data,content_type=mime,headers={"Cache-Control":"private,max-age=300","X-Content-Type-Options":"nosniff"})
    verify_slots=asyncio.Semaphore(2)
    async def verify_page(req):
        user,row=await account(req)
        enabled,hours=await db(mf.verification_policy,store)
        json_request=req.method=="POST" and req.headers.get("Accept")=="application/json"
        def verify_json(data):
            return web.json_response(data,headers={"Cache-Control":"no-store","Referrer-Policy":"no-referrer","X-Content-Type-Options":"nosniff"})
        if (await db(mf.settings,store)).get("web_free_mode") or not enabled or row.get("vip_expiry",0)>mf.now() or row.get("verified_until",0)>mf.now():
            if json_request:return verify_json({"ok":True})
            remaining=max(0,(row.get("verified_until",0)-mf.now()+59)//60)
            note=f"<p>Verified access: {remaining} minutes remaining.</p>" if remaining else ""
            return response("<h1>✅ Access active</h1>"+note+"<a class='button' href='/cinema'>Continue</a>",user)
        if req.method=="GET":
            body=f'<section class="auth"><h1>🔐 Verification</h1><p>Free access for {hours} hours. Complete verification in your browser and return to JK Cinema. Never click advertisements, install unknown apps or enter passwords or OTPs.</p><form id="web-verify-form" method="post" action="/cinema/verify" target="_self"><input type="hidden" name="csrf" value="{member_csrf(req)}"><button id="web-verify-start" class="primary">♻ VERIFY NOW</button></form><p id="web-verify-status" role="status" aria-live="polite"></p><details class="notice"><summary>▶ HOW TO VERIFY</summary><video controls playsinline preload="none" style="width:100%;max-height:60vh;background:#000" src="/cinema/verification-guide.mp4"></video></details><div class="profile-actions"><a class="secondary" href="/cinema/vip">◆ GET VIP — SKIP VERIFICATION</a><a class="secondary" href="/cinema">← BACK</a></div></section>'
            # Same first-party JSON + location.assign flow as the original website.
            body+='''<script>(()=>{const form=document.getElementById("web-verify-form"),start=document.getElementById("web-verify-start"),status=document.getElementById("web-verify-status");form.addEventListener("submit",async e=>{e.preventDefault();if(start.disabled)return;start.disabled=true;status.textContent="Preparing verification…";try{const res=await fetch(form.action,{method:"POST",headers:{"Accept":"application/json"},body:new URLSearchParams(new FormData(form)),credentials:"same-origin",redirect:"error",cache:"no-store"});if(!res.ok)throw Error();const r=await res.json();if(r.ok){window.location.assign("/cinema");return;}const u=new URL(r.url);if(u.protocol!=="https:"||!["softurl.in","www.softurl.in"].includes(u.host)||u.username||u.password||!u.pathname.split("/").join(""))throw Error();window.location.assign(u.href);}catch(e){status.textContent="Verification link unavailable. Try again or open JK Cinema in Chrome.";}finally{start.disabled=false;}});})();</script>'''
            return response(body,user)
        await checked_form(req)
        # The pre-migration website and Telegram bot used the same SoftURL key.
        api=os.getenv("SOFTURL_API","").strip()
        if not api or verify_slots.locked():raise web.HTTPServiceUnavailable()
        if not permit("verify:"+user,3):raise web.HTTPTooManyRequests(text="Please wait before requesting another verification link.")
        token=secrets.token_urlsafe(32)
        import aiohttp
        from urllib.parse import urlparse
        async with verify_slots:
            try:
                origin=urlsplit(base)
                if origin.scheme!="https" or not origin.hostname or origin.username or origin.password or origin.query or origin.fragment:raise ValueError()
                destination=f"https://{origin.netloc}/cinema/verify/{token}"
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as client:
                    async with client.get("https://softurl.in/api",params={"api":api,"url":destination},allow_redirects=False) as r:
                        if r.status!=200:raise ValueError()
                        data=await r.json(content_type=None)
                link=data.get("shortenedUrl","")
                parsed=urlparse(link)
                if str(data.get("status","")).lower()!="success" or parsed.scheme!="https" or parsed.netloc.lower() not in ("softurl.in","www.softurl.in") or not parsed.path.strip("/"):raise ValueError()
                await db((store.state if user==OWNER_ID else accounts).update_one,{"_id":user},{"$set":{"verification":{"digest":digest(token),"expiry":mf.now()+1800}}},upsert=user==OWNER_ID)
            except Exception:raise web.HTTPServiceUnavailable(text="Verification unavailable. Retry shortly.") from None
        if json_request:return verify_json({"url":link})
        # Normal-browser fallback when JavaScript is disabled.
        raise web.HTTPSeeOther(link,headers={"Cache-Control":"no-store","Referrer-Policy":"no-referrer"})
    async def verify_return(req):
        user,_=await account(req)
        token=req.match_info["token"]
        if not re.fullmatch(r"(?:[A-Za-z0-9_-]{43}|[A-Za-z0-9_-]{32})",token):raise web.HTTPNotFound()
        enabled,hours=await db(mf.verification_policy,store)
        if enabled:
            result=await db((store.state if user==OWNER_ID else accounts).update_one,{"_id":user,"verification.digest":digest(token),"verification.expiry":{"$gt":mf.now()}},{"$max":{"verified_until":mf.now()+hours*3600},"$set":{"verified_at":mf.now()},"$unset":{"verification":""}})
            if not result.modified_count:raise web.HTTPForbidden(text="Verification expired.")
            await mf.event_log(bot,"✅ WEBSITE SHORTLINK VERIFIED • #Verification\n━━━━━━━━━━━━━━━━\nAccount: "+user+"\nVerified: "+mf.log_stamp()+"\nValid for "+str(hours)+" hours • SoftURL")
        if enabled:raise web.HTTPSeeOther("/cinema")
        return response("<h1>✅ Verification not required</h1><a class='button' href='/cinema'>Continue</a>",user)
    async def support(req):
        user,_=await account(req)
        if user==OWNER_ID:raise web.HTTPSeeOther("/cinema/owner?view=support")
        if req.method=="POST":
            data=await checked_form(req)
            message=str(data.get("message","")).strip()
            if not 1<=len(message)<=1500:raise web.HTTPBadRequest()
            if not permit("support:"+user,12):raise web.HTTPTooManyRequests(text="Please wait before sending another message.")
            await db(store.state.update_one,{"_id":"websupport:"+user},{"$push":{"messages":{"$each":[{"from_owner":False,"message":message,"created":mf.now()}],"$slice":-100}},"$set":{"updated":mf.now(),"unread":True}},upsert=True)
            raise web.HTTPSeeOther("/cinema/support")
        thread=await db(store.state.find_one,{"_id":"websupport:"+user},max_time_ms=3000)
        from zoneinfo import ZoneInfo
        out='<section class="auth"><h1>💬 Live chat</h1><p class="note">Message the JK Cinema owner. Never share passwords, OTPs or payment PINs.</p><div class="support-messages">'
        for item in (thread or {}).get("messages",[])[-100:]:
            stamp=datetime.fromtimestamp(item.get("created",0),ZoneInfo("Asia/Kolkata")).strftime("%d %b %I:%M %p")
            out+='<div class="support-bubble'+("" if item.get("from_owner") else " mine")+'"><small>'+("Owner" if item.get("from_owner") else "You")+' · '+esc(stamp)+'</small><p>'+esc(item.get("message",""))+'</p></div>'
        out+=f'</div><form method="post" class="support-compose"><input type="hidden" name="csrf" value="{member_csrf(req)}"><textarea name="message" rows="3" maxlength="1500" required placeholder="Write your message…"></textarea><button class="primary">SEND →</button></form><div class="account-tools"><a class="secondary" href="/cinema/support">↻ REFRESH</a><a class="secondary" href="/cinema/profile">← BACK</a></div></section>'
        return response(out,user)
    server.router.add_get("/cinema/support",support)
    server.router.add_post("/cinema/support",support)
    server.router.add_get("/cinema/watch/{ident}",watch)
    server.router.add_get("/cinema/media/{ident}",stream_file)
    server.router.add_get("/cinema/player/{token}/video.{ext:mp4|m4v|webm|mkv|mov}",external_player)
    server.router.add_get("/cinema/download/{ident}",stream_file)
    server.router.add_get("/cinema/vip",vip_page)
    server.router.add_post("/cinema/vip",vip_page)
    server.router.add_get("/cinema/paymentqr",paymentqr)
    server.router.add_get("/cinema/verify",verify_page)
    server.router.add_post("/cinema/verify",verify_page)
    server.router.add_get("/cinema/verify/{token}",verify_return)
    server.router.add_get("/cinema/verifyreturn/{token}",verify_return)
    from pathlib import Path
    assets={"verification-guide.mp4":"verification_guide.mp4","style.css":"web_portal.css","royal-hero.webp":"royal_hero.webp","cinema-entry.webp":"cinema_entry.webp","manifest.webmanifest":"web_manifest.json","icon-192.png":"royal_splash_192.png","icon-512.png":"royal_splash_512.png","royal-splash-192.png":"royal_splash_192.png","royal-splash-512.png":"royal_splash_512.png","cover-music.webp":"cover_music.webp"}
    async def asset(req):
        name=assets.get(req.match_info["asset"])
        if not name:raise web.HTTPNotFound()
        file=Path(__file__).with_name(name)
        if not file.is_file():raise web.HTTPNotFound()
        return web.FileResponse(file,headers={"Cache-Control":"public,max-age=3600","X-Content-Type-Options":"nosniff"})
    server.router.add_get("/cinema/music",music_page)
    server.router.add_get("/cinema/music/audio/{ident}",music_audio)
    server.router.add_get("/cinema/profile",profile)
    server.router.add_post("/cinema/trial",trial_page)
    server.router.add_get("/cinema/coming",coming_page)
    server.router.add_get("/cinema/episode/{ident}",episode_jump)
    server.router.add_get("/cinema/details/{ident}",details_page)
    server.router.add_post("/cinema/details/{ident}",details_page)
    server.router.add_get("/cinema",catalog)
    server.router.add_get("/cinema/",catalog)
    for path in ("/cinema/login","/cinema/signup"):
        server.router.add_get(path,auth);server.router.add_post(path,auth)
    server.router.add_post("/cinema/logout",logout)
    server.router.add_get("/cinema/thumb/{ident}",thumbnail)
    from mongo_owner import register
    register(server,store,base,response,db,bot)
    server.router.add_get("/cinema/{asset}",asset)
