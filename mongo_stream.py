"""Revocable browser links for authorized catalogue media.

The bot uses its existing bot-token MTProto session and fetches small chunks only.
No Telegram bot token, personal session, or public file directory is exposed.
"""
import asyncio
import hashlib
import hmac
import html
import logging
import os
import re
import signal
import time
from collections import OrderedDict
from contextlib import asynccontextmanager
from urllib.parse import quote,urlparse

from aiohttp import web

CHUNK=1024*1024
MAX_STREAMS=2
CACHE_CHUNKS=8
PREFETCH_CHUNKS=3
FIRST_CHUNK_TIMEOUT=45
OPEN_RANGE_BUDGET=65
RETRY_BACKOFF=0.35
LINK_TTL=3*3600
TOKEN_RE=re.compile(r"[A-Za-z0-9_-]{43}")
VIDEO_TYPES={".mp4":"video/mp4",".m4v":"video/mp4",".webm":"video/webm",".mkv":"video/x-matroska",".mov":"video/quicktime"}


def mtproto_configured():
    api_id=os.getenv("API_ID","").strip()
    return bool(api_id.isascii() and api_id.isdecimal() and int(api_id)>0
                and os.getenv("API_HASH","").strip())


def browser_base():
    """Normalize a public Koyeb hostname or an explicit HTTPS webhook URL.

    Do not accept arbitrary bare domains, credentials, query strings or paths.
    """
    try:
        raw=os.getenv("WEBHOOK_URL","").strip()
        if not raw:
            raw=os.getenv("KOYEB_PUBLIC_DOMAIN","").strip()
        if re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.koyeb\.app(?:/telegram)?/?",raw,re.IGNORECASE):
            raw="https://"+raw
        url=urlparse(raw)
        if (url.scheme=="https" and url.hostname and not url.username and not url.password
                and url.path.rstrip("/") in ("","/telegram") and not url.query and not url.fragment
                and not url.params):
            return f"https://{url.netloc}"
    except ValueError:
        pass
    return None


def configuration_issue(require_web=True):
    missing=[]
    api_id=os.getenv("API_ID","").strip()
    if not (api_id.isascii() and api_id.isdecimal() and int(api_id)>0):
        missing.append("API_ID")
    if not os.getenv("API_HASH","").strip():
        missing.append("API_HASH")
    if require_web and not browser_base():
        missing.append("HTTPS WEBHOOK_URL")
    if require_web and not os.getenv("WEBHOOK_SECRET","").strip():
        missing.append("WEBHOOK_SECRET")
    return ", ".join(missing)


def configured():
    return not configuration_issue()


AUDIO_TYPES={".mp3":"audio/mpeg",".m4a":"audio/mp4",".ogg":"audio/ogg",".wav":"audio/wav",".flac":"audio/flac"}

def media_type(name,kind):
    suffix=os.path.splitext((name or "").strip())[1].casefold()
    if kind=="audio":return AUDIO_TYPES.get(suffix)
    return VIDEO_TYPES.get(suffix) or ("video/mp4" if kind=="video" else None)


def video_candidate(name,kind):
    return kind in ("video","document") and bool(media_type(name,kind))


def eligible(name,kind,size):
    return video_candidate(name,kind) and isinstance(size,int) and size>0


PLAYER_PACKAGES=(("MX Player","com.mxtech.videoplayer.ad"),("PLAYit","com.playit.videoplayer"),("VLC","org.videolan.vlc"))

def player_path(prefix,token,name,kind):
    if not TOKEN_RE.fullmatch(token):raise ValueError("Invalid player grant")
    mime=media_type(name,kind)
    suffix=os.path.splitext(name or "")[1].casefold()
    ext=suffix if suffix in VIDEO_TYPES else next((e for e,t in VIDEO_TYPES.items() if t==mime),".mp4")
    return f"{prefix}/{token}/video{ext}"

def player_controls(url,name,kind):
    """Android VIEW intents with official app-store fallbacks and a manual URL."""
    parsed=urlparse(url)
    if parsed.scheme!="https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        return ""
    mime=media_type(name,kind) or "video/mp4"
    links=[]
    for label,pkg in PLAYER_PACKAGES:
        target=f"intent://{parsed.netloc}{parsed.path}#Intent;scheme=https;action=android.intent.action.VIEW;type={mime};package={pkg};S.browser_fallback_url={quote('https://play.google.com/store/apps/details?id='+pkg,safe='')};end"
        links.append(f'<a class="player-choice" href="{html.escape(target,quote=True)}">▶ {label}</a>')
    return ('<section class="player-options"><h2>Open in video player</h2><div class="player-grid">'+
        "".join(links)+'</div><details><summary>Player not opening? Copy private link</summary>'+
        '<input aria-label="Private player URL" readonly value="'+html.escape(url,quote=True)+'">'+
        '<p>Open Network Stream in your player. Keep this temporary link private.</p></details></section>')

PLAYER_CSS="""
.player-options{margin:18px 0}.player-options h2{font-size:1.05rem;color:inherit;margin-bottom:10px}
.player-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px}
.player-grid .player-choice{display:block;text-align:center;font-size:13px;font-weight:700;padding:12px 3px;color:#15171a;background:#f0cb76;border-radius:9px;text-decoration:none;margin:0;overflow-wrap:anywhere}
.player-options summary{cursor:pointer;margin:14px 0;color:inherit}.player-options input{box-sizing:border-box;width:100%;padding:10px;border:1px solid #545d70;border-radius:8px;background:#172032;color:#fff}
.player-options p{font-size:12px;line-height:1.4}
"""

def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def byte_range(header,size):
    """Return inclusive (start,end,partial), rejecting ambiguous/multiple ranges."""
    if size<=0:
        raise ValueError("No media")
    if not header:
        return 0,size-1,False
    match=re.fullmatch(r"bytes=(\d{0,20})-(\d{0,20})",header)
    if not match or not any(match.groups()):
        raise ValueError("Invalid range")
    first,last=match.groups()
    if not first:
        count=int(last)
        if count<=0:
            raise ValueError("Invalid suffix")
        return max(0,size-count),size-1,True
    start=int(first)
    end=min(int(last),size-1) if last else size-1
    if start>=size or end<start:
        raise ValueError("Unsatisfiable range")
    return start,end,True


def media_headers(name,kind,size,start,end,partial,attachment=False):
    filename=re.sub(r"[\x00-\x1f\x7f/\\]+","_",name or "video").strip()[:200] or "video"
    mime=media_type(filename,kind) or "application/octet-stream"
    if not os.path.splitext(filename)[1]:
        filename+=".mp4"
    headers={
        "Content-Type":mime,
        "Content-Length":str(end-start+1),
        "Accept-Ranges":"bytes",
        "Cache-Control":"private, no-store",
        "Referrer-Policy":"no-referrer",
        "X-Content-Type-Options":"nosniff",
        "X-Robots-Tag":"noindex, nofollow",
    }
    # The ASCII filename fallback is fixed, never include untrusted extension data.
    ext=next((ext for ext,typ in {**VIDEO_TYPES,**AUDIO_TYPES}.items() if typ==mime),".bin")
    headers["Content-Disposition"]=("attachment" if attachment else "inline")+f"; filename=\"media{ext}\"; filename*=UTF-8''"+quote(filename,safe="")
    if partial:
        headers["Content-Range"]=f"bytes {start}-{end}/{size}"
    return headers


async def while_connected(request,awaitable):
    """Cancel a slow read when a seek or tab close abandons the HTTP request."""
    task=asyncio.ensure_future(awaitable)
    try:
        while True:
            done,_=await asyncio.wait((task,),timeout=0.25)
            if done:
                return task.result()
            transport=request.transport
            if transport is None or transport.is_closing():
                raise asyncio.CancelledError()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)


async def range_chunks(client,file_id,size,start,end):
    """Slice an inclusive HTTP byte interval from fixed MTProto chunks."""
    first=start//CHUNK
    last=end//CHUNK
    remaining=end-start+1
    chunks=client.stream_media(file_id,offset=first,limit=last-first+1)
    try:
        index=first
        async for chunk in chunks:
            expected=min(CHUNK,size-index*CHUNK)
            if len(chunk)!=expected:
                raise IOError("Unexpected media chunk")
            offset=start%CHUNK if index==first else 0
            data=chunk[offset:offset+remaining]
            if data:
                remaining-=len(data)
                yield data
            if not remaining:
                return
            index+=1
        if remaining:
            raise IOError("Incomplete media stream")
    finally:
        await chunks.aclose()


class PersistentMediaReader:
    """Reuse authorized per-DC document sessions on Pyrofork 2.3.45.

    The pinned library's stream_media creates a new DC auth/session for each
    range. Keep one in memory per DC instead; no keys persist or leave the bot.
    """
    def __init__(self,client):
        self.client=client
        self.sessions={}
        self.locks={}
        self.rpc_slots=asyncio.Semaphore(6)
        self.pending=set()
        self.closed=False

    async def create_session(self,dc):
        from pyrogram import raw
        from pyrogram.session import Auth,Session
        client=self.client
        home=await client.storage.dc_id()
        test=await client.storage.test_mode()
        key=await client.storage.auth_key() if dc==home else await Auth(client,dc,test).create()
        session=Session(client,dc,key,test,is_media=True)
        try:
            await session.start()
            if dc!=home:
                auth=await client.invoke(raw.functions.auth.ExportAuthorization(dc_id=dc))
                await session.invoke(raw.functions.auth.ImportAuthorization(id=auth.id,bytes=auth.bytes),retries=1,timeout=10)
            return session
        except BaseException:
            await self.stop_session(session)
            raise

    @staticmethod
    async def stop_session(session):
        try:
            if getattr(session,"connection",None) is not None:
                await asyncio.wait_for(session.stop(),timeout=5)
        except Exception:
            logging.debug("Media session cleanup unavailable")

    async def get_session(self,dc):
        if self.closed:raise IOError("Media service closed")
        lock=self.locks.setdefault(dc,asyncio.Lock())
        async with lock:
            session=self.sessions.get(dc)
            if session is None:
                session=await asyncio.wait_for(self.create_session(dc),timeout=25)
                self.sessions[dc]=session
            return session

    async def invalidate(self,dc,session):
        async with self.locks.setdefault(dc,asyncio.Lock()):
            if self.sessions.get(dc) is session:
                self.sessions.pop(dc,None)
                await self.stop_session(session)

    async def rpc(self,dc,query):
        from pyrogram.errors import Unauthorized
        await self.rpc_slots.acquire()
        async def perform():
            try:
                session=await self.get_session(dc)
                try:
                    return await session.invoke(query,retries=1,timeout=10,sleep_threshold=0)
                except Unauthorized:
                    await self.invalidate(dc,session)
                    session=await self.get_session(dc)
                    return await session.invoke(query,retries=0,timeout=10,sleep_threshold=0)
            finally:
                self.rpc_slots.release()
        task=asyncio.create_task(perform())
        self.pending.add(task)
        def done(future):
            self.pending.discard(future)
            if not future.cancelled():future.exception()
        task.add_done_callback(done)
        # Pyrofork 2.3.45 leaves pending RPC results on cancellation.
        # Bound and shield each request so an abandoned HTTP seek cannot leak
        # request state or tear down a media session used by other viewers.
        return await asyncio.shield(task)

    async def stream_media(self,file_id,offset=0,limit=0):
        from pyrogram import raw
        from pyrogram.file_id import FileId,FileType
        decoded=FileId.decode(file_id)
        if decoded.dc_id not in range(1,6) or decoded.file_type not in (FileType.VIDEO,FileType.DOCUMENT,FileType.ANIMATION,FileType.DOCUMENT_AS_FILE,FileType.AUDIO):
            async for chunk in self.client.stream_media(file_id,offset=offset,limit=limit):
                yield chunk
            return
        location=raw.types.InputDocumentFileLocation(id=decoded.media_id,access_hash=decoded.access_hash,file_reference=decoded.file_reference,thumb_size=decoded.thumbnail_size)
        # Keep a small pipeline, bounded by rpc_slots across all HTTP streams.
        tasks=[]
        index=offset
        end=offset+limit
        def enqueue(part):
            query=raw.functions.upload.GetFile(location=location,offset=part*CHUNK,limit=CHUNK,cdn_supported=False)
            tasks.append(asyncio.create_task(self.rpc(decoded.dc_id,query)))
        try:
            while index<end:
                while len(tasks)<PREFETCH_CHUNKS and index+len(tasks)<end:enqueue(index+len(tasks))
                result=await tasks[0]
                tasks.pop(0)
                if not isinstance(result,raw.types.upload.File):
                    # Preserve the library's verified CDN handling when needed.
                    for task in tasks:task.cancel()
                    await asyncio.gather(*tasks,return_exceptions=True)
                    tasks.clear()
                    async for chunk in self.client.stream_media(file_id,offset=index,limit=end-index):
                        yield chunk
                    return
                yield result.bytes
                if len(result.bytes)<CHUNK:return
                index+=1
        finally:
            for task in tasks:task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)

    async def close(self):
        self.closed=True
        pending=list(self.pending)
        if pending:
            _,waiting=await asyncio.wait(pending,timeout=5)
            for task in waiting:task.cancel()
            await asyncio.gather(*waiting,return_exceptions=True)
        for session in list(self.sessions.values()):
            await self.stop_session(session)
        self.sessions.clear()


class StreamService:
    def __init__(self,bot,store,admin_id):
        self.bot=bot
        self.store=store
        self.admin_ids=frozenset((admin_id,) if isinstance(admin_id,int) else admin_id)
        self.mt=None
        self.reader=None
        self.lock=asyncio.Lock()
        self.slots=asyncio.Semaphore(MAX_STREAMS)
        self.chunk_cache=OrderedDict()
        self.warm_task=None

    @asynccontextmanager
    async def stream_slot(self):
        try:
            await asyncio.wait_for(self.slots.acquire(),timeout=10)
        except TimeoutError:
            raise web.HTTPServiceUnavailable(text="Stream slots are busy. Try again shortly.",headers={"Retry-After":"3"})
        try:
            yield
        finally:
            self.slots.release()

    async def cached_range(self,client,candidate,fid,size,start,end):
        """Cache a bounded number of aligned chunks in memory, after authorization."""
        key=digest(fid)
        index=start//CHUNK
        last=end//CHUNK
        while index<=last:
            cached=self.chunk_cache.get((key,index))
            if cached is not None:
                self.chunk_cache.move_to_end((key,index))
                yield cached[max(0,start-index*CHUNK):min(len(cached),end-index*CHUNK+1)]
                index+=1
                continue
            # Read aligned full chunks, so a nearby seek can reuse them.
            reader=self.reader if self.reader is not None and client is self.mt else client
            upstream=range_chunks(reader,candidate,size,index*CHUNK,min(size-1,(last+1)*CHUNK-1))
            try:
                async for chunk in upstream:
                    self.chunk_cache[(key,index)]=chunk
                    self.chunk_cache.move_to_end((key,index))
                    while len(self.chunk_cache)>CACHE_CHUNKS:
                        self.chunk_cache.popitem(last=False)
                    yield chunk[max(0,start-index*CHUNK):min(len(chunk),end-index*CHUNK+1)]
                    index+=1
            finally:
                await upstream.aclose()
            return

    async def get_client(self):
        async with self.lock:
            if self.mt is not None:
                return self.mt
            from pyrogram import Client
            client=Client("jk-browser-stream",api_id=int(os.environ["API_ID"]),api_hash=os.environ["API_HASH"].strip(),
                          bot_token=os.environ["BOT_TOKEN"],in_memory=True,no_updates=True,
                          max_concurrent_transmissions=MAX_STREAMS)
            try:
                await asyncio.wait_for(client.start(),timeout=30)
            except BaseException:
                if getattr(client,"is_connected",False):
                    try:
                        await client.disconnect()
                    except Exception:
                        pass
                raise
            self.mt=client
            self.reader=PersistentMediaReader(client)
            return client

    def warm(self,fid):
        """One background warmup, only after a viewer has been authorized."""
        if self.warm_task is not None and not self.warm_task.done():return
        async def prepare():
            try:
                from pyrogram.file_id import FileId
                dc=FileId.decode(fid).dc_id
                await self.get_client()
                if self.reader is not None and dc in range(1,6):
                    await self.reader.get_session(dc)
            except Exception as exc:
                logging.debug("Media warmup unavailable (%s)",type(exc).__name__)
        self.warm_task=asyncio.create_task(prepare())

    async def close(self):
        if self.warm_task is not None:
            self.warm_task.cancel()
            await asyncio.gather(self.warm_task,return_exceptions=True)
        if self.reader is not None:
            await self.reader.close()
            self.reader=None
        if self.mt is not None:
            try:
                await self.mt.stop()
            except Exception:
                logging.warning("Media client shutdown failed")
            self.mt=None

    async def authorize(self,token):
        if not TOKEN_RE.fullmatch(token):raise web.HTTPNotFound()
        grant=await asyncio.to_thread(self.store.state.find_one,{"_id":"stream:"+digest(token),"expiry":{"$gt":int(time.time())}})
        if not grant:raise web.HTTPNotFound(text="Link expired. Request the file again.")
        from mongo_features import settings,stream_policy
        enabled,epoch=stream_policy(await asyncio.to_thread(settings,self.store))
        if not enabled or grant.get("stream_epoch",0)!=epoch:raise web.HTTPForbidden(text="Browser link revoked. Return to the bot.")
        doc=await asyncio.to_thread(self.store.get_file,grant["file"])
        if not doc or digest(doc["file_id"])!=grant["file_digest"]:raise web.HTTPNotFound()
        from mongo_features import access_reason
        if await access_reason(self.store,self.bot,grant["uid"],doc):raise web.HTTPForbidden(text="Access expired. Return to the bot.")
        if not eligible(doc["name"],doc["kind"],doc["file_size"]):raise web.HTTPForbidden()
        return doc["name"],doc["file_id"],doc["kind"],doc["file_size"]

    async def issue(self,uid,doc):
        if not eligible(doc["name"],doc["kind"],doc.get("file_size")):return None
        from mongo_features import settings,stream_policy
        enabled,epoch=stream_policy(await asyncio.to_thread(settings,self.store))
        if not enabled:return None
        import secrets
        from datetime import datetime,timezone,timedelta
        token=secrets.token_urlsafe(32)
        await asyncio.to_thread(self.store.state.insert_one,{"_id":"stream:"+digest(token),"uid":uid,"file":doc["_id"],"file_digest":digest(doc["file_id"]),"stream_epoch":epoch,"expiry":int(time.time())+LINK_TTL,"expire_at":datetime.now(timezone.utc)+timedelta(seconds=LINK_TTL)})
        return token

    async def watch(self,request):
        token=request.match_info["token"]
        name,fid,kind,_=await self.authorize(token)
        self.warm(fid)
        title=html.escape(name or "Video")
        base=browser_base()
        players=player_controls(base+player_path("/media",token,name,kind),name,kind) if base else ""
        # Only server-generated opaque tokens appear in URLs. No scripts or external resources.
        page=f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title><style>
        :root{{color-scheme:dark;font-family:system-ui,sans-serif}}body{{margin:0;background:#10131b;color:#eef0f5}}main{{max-width:860px;margin:auto;padding:24px 16px}}h1{{font-size:clamp(1.15rem,4vw,1.6rem);overflow-wrap:anywhere}}video{{display:block;width:100%;max-height:70vh;background:#000;border-radius:10px}}a{{display:inline-block;background:#2785da;color:white;padding:12px 18px;border-radius:8px;text-decoration:none;font-weight:600;margin:16px 0}}p{{color:#b6bac5;line-height:1.5}}
        {PLAYER_CSS}</style></head><body><main><h1>{title}</h1><video controls playsinline preload="none" src="/media/{token}"></video>{players}<a href="/download/{token}">Download file</a><p>If the browser cannot play this format, choose an installed player or download. Private access links expire.</p></main></body></html>"""
        return web.Response(text=page,content_type="text/html",headers={
            "Cache-Control":"private, no-store","Referrer-Policy":"no-referrer","X-Content-Type-Options":"nosniff",
            "X-Robots-Tag":"noindex, nofollow","Content-Security-Policy":"default-src 'none'; style-src 'unsafe-inline'; media-src 'self'; frame-ancestors 'none'"})

    async def refresh_candidates(self,client,fid,kind,size):
        # The new catalogue retains original authorized file IDs; no legacy SQL references.
        return []

    async def open_range(self,client,fid,kind,size,start,end):
        """Allow cold media-DC auth to finish, with a bounded retry before headers."""
        deadline=asyncio.get_running_loop().time()+OPEN_RANGE_BUDGET
        candidates=[fid]
        refreshed=False
        while candidates:
            remaining=deadline-asyncio.get_running_loop().time()
            if remaining<=0:
                break
            candidate=candidates.pop(0)
            iterator=self.cached_range(client,candidate,fid,size,start,end)
            try:
                first=await asyncio.wait_for(anext(iterator),timeout=min(FIRST_CHUNK_TIMEOUT,remaining))
                return iterator,first
            except asyncio.CancelledError:
                await iterator.aclose()
                raise
            except Exception as exc:
                await iterator.aclose()
                logging.warning("Browser media reference failed (%s)",type(exc).__name__)
                if not refreshed:
                    refreshed=True
                    remaining=deadline-asyncio.get_running_loop().time()
                    if remaining>0:
                        try:
                            candidates.extend(await asyncio.wait_for(
                                self.refresh_candidates(client,fid,kind,size),timeout=min(6,remaining)))
                        except TimeoutError:
                            pass
                    # A network timeout is not proof the file ID is stale.
                    # Retry the original once after a transient first-byte failure.
                    if isinstance(exc,(TimeoutError,OSError)):
                        candidates.append(fid)
                    if candidates:
                        remaining=deadline-asyncio.get_running_loop().time()
                        if remaining>0:
                            await asyncio.sleep(min(RETRY_BACKOFF,remaining))
        raise IOError("No readable media reference")

    async def transfer(self,request,authorize=None):
        name,fid,kind,size=await (authorize(request) if authorize else self.authorize(request.match_info["token"]))
        try:
            start,end,partial=byte_range(request.headers.get("Range"),size)
        except ValueError:
            raise web.HTTPRequestRangeNotSatisfiable(headers={"Content-Range":f"bytes */{size}","Accept-Ranges":"bytes"})
        headers=media_headers(name,kind,size,start,end,partial,attachment=request.path.startswith(("/download/","/webdownload/","/cinema/download/")))
        response=web.StreamResponse(status=206 if partial else 200,headers=headers)
        if request.method=="HEAD":
            await response.prepare(request)
            await response.write_eof()
            return response
        async with self.stream_slot():
            iterator=None
            try:
                client=await self.get_client()
                iterator,first=await while_connected(request,self.open_range(client,fid,kind,size,start,end))
            except asyncio.CancelledError:
                if iterator is not None:
                    await iterator.aclose()
                raise
            except Exception:
                if iterator is not None:
                    await iterator.aclose()
                logging.warning("Browser media fetch unavailable")
                raise web.HTTPServiceUnavailable(text="Telegram media is temporarily unavailable. Retry shortly or download the file in Telegram.",headers={"Retry-After":"10"}) from None
            try:
                await response.prepare(request)
                await asyncio.wait_for(response.write(first),timeout=40)
                while True:
                    try:
                        chunk=await while_connected(request,asyncio.wait_for(anext(iterator),timeout=60))
                    except StopAsyncIteration:
                        break
                    await asyncio.wait_for(response.write(chunk),timeout=40)
                await response.write_eof()
            except (ConnectionResetError,BrokenPipeError):
                logging.debug("Media player closed its range")
            except Exception as exc:
                if request.transport is not None:
                    request.transport.close()
                logging.warning("Browser media transfer interrupted (%s)",type(exc).__name__)
            finally:
                await iterator.aclose()
            return response

