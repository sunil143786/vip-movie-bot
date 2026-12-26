"""Optional, licensed TMDB poster metadata. No movie media is fetched."""
import asyncio
import os
import re
import time
from collections import OrderedDict, deque
import httpx

PATH=re.compile(r"/[A-Za-z0-9_-]+\.(?:jpg|png)\Z")
def configured():
    # The owner must have rights for this paid website, not merely a free developer key.
    return os.getenv("TMDB_POSTERS_AUTHORIZED","").strip()=="1" and bool(os.getenv("TMDB_API_KEY","").strip())

def title_key(value):
    return " ".join(re.findall(r"[^\W_]+",value.casefold()))

def movie_title(filename):
    name=re.sub(r"^(?:\s*\[[^\]]{1,80}\]\s*)+","",str(filename))
    name=re.sub(r"\.(?:mkv|mp4|avi|mov|webm|m4v)$","",name,flags=re.I)
    name=re.sub(r"[._]+"," ",name)
    tv=re.search(r"\b(?:s\d{1,2}(?:e\d{1,3})?|season\s*\d{1,2})\b",name,re.I)
    year=re.search(r"(?<!\d)((?:19|20)\d{2})(?!\d)",name)
    quality=re.search(r"\b(?:\d{3,4}p|4k|web[ -]?(?:dl|rip)|bluray|hdrip|hdtc|hevc|x26[45]|dual audio)\b",name,re.I)
    end=min([x.start() for x in (tv,year,quality) if x]+[len(name)])
    title=name[:end].strip(" -()[]")
    if not 2<=len(title)<=100 or not title_key(title):return None
    return title_key(title),int(year.group(1)) if year and (not quality or year.start()<quality.start()) else None,"tv" if tv else None

def match_poster(key,results):
    title,year,kind=key;matches={}
    for item in results[:30]:
        if not isinstance(item,dict) or item.get("adult") is True:continue
        media=item.get("media_type")
        if media not in ("movie","tv") or kind and media!=kind:continue
        names=(item.get("title"),item.get("original_title")) if media=="movie" else (item.get("name"),item.get("original_name"))
        if not any(isinstance(name,str) and title_key(name)==title for name in names):continue
        date=item.get("release_date" if media=="movie" else "first_air_date") or ""
        if year and (not isinstance(date,str) or date[:4]!=str(year)):continue
        if type(item.get("id")) is not int:continue
        matches[(media,item["id"])]=item.get("poster_path")
    if len(matches)!=1:return None
    path=next(iter(matches.values()))
    return "https://image.tmdb.org/t/p/w342"+path if isinstance(path,str) and PATH.fullmatch(path) else None

class PosterLookup:
    def __init__(self):
        self.cache=OrderedDict()
        self.pending={}
        self.recent=deque()
        self.slots=asyncio.Semaphore(4)
    async def one(self,key):
        now=time.monotonic()
        cached=self.cache.get(key)
        if cached and cached[0]>now:
            self.cache.move_to_end(key)
            return cached[1]
        if key in self.pending:return await asyncio.shield(self.pending[key])
        while self.recent and self.recent[0]<now-60:self.recent.popleft()
        if len(self.recent)>=60 or len(self.pending)>=32:return None
        self.recent.append(now)
        task=asyncio.create_task(self.fetch(key));self.pending[key]=task
        return await asyncio.shield(task)
    async def fetch(self,key):
        value=None;ttl=300
        try:
            async with self.slots:
                async with httpx.AsyncClient(timeout=4,follow_redirects=False) as client:
                    response=await client.get("https://api.themoviedb.org/3/search/multi",params={"api_key":os.environ["TMDB_API_KEY"],"query":key[0],"include_adult":"false","language":"en-US","page":1})
                    response.raise_for_status();data=response.json()
                    if isinstance(data,dict) and isinstance(data.get("results"),list):
                        value=match_poster(key,data["results"])
                        ttl=86400 if value else 3600
        except Exception:
            pass
        finally:
            self.cache[key]=(time.monotonic()+ttl,value)
            self.cache.move_to_end(key)
            while len(self.cache)>3000:self.cache.popitem(last=False)
            self.pending.pop(key,None)
        return value
    async def many(self,rows):
        if not configured():return {}
        items=[(str(mid),movie_title(name)) for mid,name in rows]
        items=[(mid,key) for mid,key in items if key]
        values=await asyncio.gather(*(self.one(key) for _,key in items))
        return {mid:poster for (mid,_),poster in zip(items,values) if poster}
