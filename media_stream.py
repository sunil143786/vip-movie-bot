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
MAX_STREAMS=3
CACHE_CHUNKS=16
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
        if not raw and os.getenv("CLONE_MODE","").strip().lower() in ("1","true","yes","on"):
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


def media_type(name,kind):
    suffix=os.path.splitext((name or "").strip())[1].casefold()
    return VIDEO_TYPES.get(suffix) or ("video/mp4" if kind=="video" else None)


def video_candidate(name,kind):
    return kind in ("video","document") and bool(media_type(name,kind))


def eligible(name,kind,size):
    return video_candidate(name,kind) and isinstance(size,int) and size>0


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
    ext=next((ext for ext,typ in VIDEO_TYPES.items() if typ==mime),".bin")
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
        if decoded.dc_id not in range(1,6) or decoded.file_type not in (FileType.VIDEO,FileType.DOCUMENT,FileType.ANIMATION,FileType.DOCUMENT_AS_FILE):
            async for chunk in self.client.stream_media(file_id,offset=offset,limit=limit):
                yield chunk
            return
        location=raw.types.InputDocumentFileLocation(id=decoded.media_id,access_hash=decoded.access_hash,file_reference=decoded.file_reference,thumb_size=decoded.thumbnail_size)
        # Keep one request ahead, bounded by rpc_slots across all HTTP streams.
        tasks=[]
        index=offset
        end=offset+limit
        def enqueue(part):
            query=raw.functions.upload.GetFile(location=location,offset=part*CHUNK,limit=CHUNK,cdn_supported=False)
            tasks.append(asyncio.create_task(self.rpc(decoded.dc_id,query)))
        try:
            while index<end:
                while len(tasks)<2 and index+len(tasks)<end:enqueue(index+len(tasks))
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
    def __init__(self,bot,sql,admin_id):
        self.bot=bot
        self.sql=sql
        self.admin_ids=frozenset((admin_id,) if isinstance(admin_id,int) else admin_id)
        self.mt=None
        self.reader=None
        self.lock=asyncio.Lock()
        self.slots=asyncio.Semaphore(MAX_STREAMS)
        self.chunk_cache=OrderedDict()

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
        """Cache at most sixteen aligned chunks in memory, after authorization."""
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

    async def close(self):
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
        if not TOKEN_RE.fullmatch(token):
            raise web.HTTPNotFound(text="Link unavailable or expired.")
        now=int(time.time())
        rows=await self.sql(
            "SELECT c.name,c.file_id,c.kind,c.file_size,g.uid,g.file_digest,"
            "sp.protect,bp.maintenance,EXISTS(SELECT 1 FROM banned_users WHERE uid=g.uid),"
            "vs.enabled,EXISTS(SELECT 1 FROM members WHERE id=g.uid AND expiry>%s),"
             "EXISTS(SELECT 1 FROM verified_users WHERE uid=g.uid AND expiry>%s),fs.enabled,g.expiry IS NULL,g.mini_app,sp.private_enabled "
            "FROM stream_grants g JOIN catalogue c ON c.id=g.movie_id "
            "JOIN search_preferences sp ON sp.id=1 JOIN bot_preferences bp ON bp.id=1 "
            "JOIN verification_settings vs ON vs.id=1 JOIN fsub_settings fs ON fs.id=1 "
            "JOIN stream_settings ss ON ss.id=1 "
            "WHERE g.digest=%s AND (g.expiry>%s OR (g.expiry IS NULL AND ss.share_links AND g.share_epoch=ss.share_epoch)) AND ss.enabled",(now,now,digest(token),now))
        if not rows:
            raise web.HTTPNotFound(text="Link unavailable or expired. Request the file again in the bot.")
        name,fid,kind,size,uid,file_hash,protected,maintenance,banned,verify,premium,verified,fsub,shared=rows[0][:14]
        if len(rows[0])>=16 and rows[0][14] and not rows[0][15] and uid not in self.admin_ids:
            raise web.HTTPForbidden(text="Private searching is disabled.")
        if protected or not fid or digest(fid)!=file_hash or not eligible(name,kind,size):
            raise web.HTTPForbidden(text="This file is not available for browser access.")
        if shared:
            # This is an explicitly shareable bearer link, authorized at issuance.
            # Even an administrator-issued share remains blocked in maintenance.
            if maintenance or banned:
                raise web.HTTPForbidden(text="Browser access has been disabled.")
            return name,fid,kind,size
        if (uid not in self.admin_ids and (maintenance or banned)) or (verify and not premium and not verified):
            raise web.HTTPForbidden(text="Access expired. Return to the bot.")
        if fsub and uid not in self.admin_ids:
            required=await self.sql(
                "SELECT f.id, EXISTS(SELECT 1 FROM fsub_requests r WHERE r.channel=f.id AND r.uid=%s) FROM fsub_channels f ORDER BY f.id",(uid,))
            try:
                for channel,requested in required:
                    member=await self.bot.get_chat_member(channel,uid)
                    if requested and member.status=="left":
                        continue
                    if member.status not in ("creator","administrator","member") and not (member.status=="restricted" and member.is_member):
                        raise web.HTTPForbidden(text="Join the required channels in Telegram first.")
            except web.HTTPException:
                raise
            except Exception:
                raise web.HTTPServiceUnavailable(text="Membership check unavailable. Try again.")
        return name,fid,kind,size

    async def watch(self,request):
        token=request.match_info["token"]
        name,_,kind,_=await self.authorize(token)
        title=html.escape(name or "Video")
        # Only server-generated opaque tokens appear in URLs. No scripts or external resources.
        page=f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title><style>
        :root{{color-scheme:dark;font-family:system-ui,sans-serif}}body{{margin:0;background:#10131b;color:#eef0f5}}main{{max-width:860px;margin:auto;padding:24px 16px}}h1{{font-size:clamp(1.15rem,4vw,1.6rem);overflow-wrap:anywhere}}video{{display:block;width:100%;max-height:70vh;background:#000;border-radius:10px}}a{{display:inline-block;background:#2785da;color:white;padding:12px 18px;border-radius:8px;text-decoration:none;font-weight:600;margin:16px 0}}p{{color:#b6bac5;line-height:1.5}}
        </style></head><body><main><h1>{title}</h1><video controls playsinline preload="metadata" src="/media/{token}"></video><a href="/download/{token}">Download file</a><p>If your browser cannot play the format or codec, use Download. Shared links have no scheduled expiry, but access can be revoked by the bot administrator. Private links expire.</p></main></body></html>"""
        return web.Response(text=page,content_type="text/html",headers={
            "Cache-Control":"private, no-store","Referrer-Policy":"no-referrer","X-Content-Type-Options":"nosniff",
            "X-Robots-Tag":"noindex, nofollow","Content-Security-Policy":"default-src 'none'; style-src 'unsafe-inline'; media-src 'self'; frame-ancestors 'none'"})

    async def refresh_candidates(self,client,fid,kind,size):
        """Use only references recorded for this exact authorized catalogue file."""
        try:
            rows=await self.sql(
                "SELECT stream_reference,stream_reference_chat,stream_reference_message,unique_file_id "
                "FROM catalogue WHERE file_id=%s AND stream_reference_source=%s AND file_size=%s "
                "AND stream_reference IS NOT NULL LIMIT 1",(fid,fid,size))
            if not rows or len(rows[0])!=4:
                return []
            fresh,chat,message,unique=rows[0]
            result=[]
            if unique and chat and message and hasattr(client,"get_messages"):
                try:
                    delivered=await asyncio.wait_for(client.get_messages(chat,message),timeout=5)
                    media=getattr(delivered,kind,None)
                    if (not getattr(delivered,"has_protected_content",False)
                            and getattr(media,"file_unique_id",None)==unique
                            and getattr(media,"file_size",None)==size):
                        result.append(getattr(media,"file_id",None))
                except Exception:
                    logging.debug("Browser delivery reference refresh unavailable")
            result.append(fresh)
            return list(dict.fromkeys(item for item in result if isinstance(item,str) and item and item!=fid))
        except Exception:
            logging.debug("Browser saved reference unavailable")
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
        headers=media_headers(name,kind,size,start,end,partial,attachment=request.path.startswith(("/download/","/webdownload/")))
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


def create_web_app(ptb,service,secret,factory=None,catalogue=None,portal=None,webhook_ready=None):
    async def health(request):
        return web.Response(text="OK")

    async def telegram_webhook(request):
        presented=request.headers.get("X-Telegram-Bot-Api-Secret-Token","")
        if not secret or not hmac.compare_digest(secret.encode(),presented.encode()):
            raise web.HTTPForbidden()
        if webhook_ready is not None and not webhook_ready.is_set():
            raise web.HTTPServiceUnavailable(text="Telegram worker is starting; retry shortly.")
        try:
            from telegram import Update
            payload=await request.json()
            if not isinstance(payload,dict) or "update_id" not in payload:
                raise ValueError()
            update=Update.de_json(payload,ptb.bot)
        except Exception:
            raise web.HTTPBadRequest() from None
        await ptb.update_queue.put(update)
        return web.Response(text="OK")

    @web.middleware
    async def safe_errors(request,handler):
        try:
            return await handler(request)
        except web.HTTPException as exc:
            exc.headers["Cache-Control"]="private, no-store"
            exc.headers["Referrer-Policy"]="no-referrer"
            exc.headers["X-Robots-Tag"]="noindex, nofollow"
            raise
        except Exception as exc:
            logging.warning("Browser or webhook request failed (%s)",type(exc).__name__)
            raise web.HTTPServiceUnavailable(text="Service temporarily unavailable.",headers={
                "Cache-Control":"private, no-store","Referrer-Policy":"no-referrer","X-Robots-Tag":"noindex, nofollow"}) from None

    application=web.Application(client_max_size=2*1024*1024,middlewares=[safe_errors])
    application.router.add_get("/",health)
    application.router.add_get("/healthz",health)
    application.router.add_post("/telegram",telegram_webhook)
    if service is not None:
        application.router.add_get("/watch/{token}",service.watch)
        application.router.add_get("/media/{token}",service.transfer)
        application.router.add_get("/download/{token}",service.transfer)
    if factory is not None:
        factory.attach(application)
    if catalogue is not None:
        catalogue.attach(application)
    if portal is not None:
        portal.attach(application)
    return application


async def register_webhook(bot,secret,stop):
    """A transient Telegram outage must not shut down the HTTP listener."""
    delay=2
    while not stop.is_set():
        try:
            ok=await bot.set_webhook(
                url=browser_base()+"/telegram",secret_token=secret,drop_pending_updates=False,
                allowed_updates=["message","edited_message","callback_query","channel_post","chat_join_request","chat_member","my_chat_member","pre_checkout_query"])
            if ok is False:raise RuntimeError("Webhook not registered")
            logging.info("Telegram webhook registered")
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            retry_after=getattr(exc,"retry_after",0)
            if hasattr(retry_after,"total_seconds"):retry_after=retry_after.total_seconds()
            wait=max(delay,float(retry_after or 0)+1)
            logging.warning("Telegram webhook registration failed (%s); retrying in %ss",type(exc).__name__,wait)
            try:
                await asyncio.wait_for(stop.wait(),timeout=wait)
            except asyncio.TimeoutError:
                pass
            delay=min(delay*2,60)


async def run_webhook_and_media(ptb,sql,admin_id,startup,shutdown):
    """Use the existing Koyeb HTTPS webhook and port with extra browser routes."""
    secret=os.environ["WEBHOOK_SECRET"]
    import group_clone
    import mini_app
    import web_portal
    service=StreamService(ptb.bot,sql,admin_id) if configured() else None
    # CLONE_FACTORY_KEY enables the factory only on this original service.
    factory=None
    if group_clone.configured(browser_base()):
        main_id=int(os.environ["BOT_TOKEN"].split(":")[0])
        factory=group_clone.Factory(sql,browser_base(),group_clone.factory_key(),main_id,ptb.bot)
        ptb.bot_data["group_clone_factory"]=factory
    catalogue=mini_app.Catalogue(ptb.bot,sql,admin_id,os.environ["BOT_TOKEN"],browser_base(),service) if mini_app.configured(browser_base()) else None
    portal=web_portal.Portal(ptb.bot,sql,browser_base(),service) if web_portal.enabled(browser_base()) else None
    webhook_ready=asyncio.Event()
    web_app=create_web_app(ptb,service,secret,factory,catalogue,portal,webhook_ready)
    runner=web.AppRunner(web_app,access_log=None,shutdown_timeout=5)
    stop=asyncio.Event()
    loop=asyncio.get_running_loop()
    for sig in (signal.SIGINT,signal.SIGTERM):
        loop.add_signal_handler(sig,stop.set)
    initialized=False
    webhook_task=None
    try:
        # Database setup is complete before this function. Start HTTP before
        # Telegram's network initialization and optional startup operations.
        await runner.setup()
        await web.TCPSite(runner,"0.0.0.0",int(os.getenv("PORT","8000"))).start()
        logging.info("HTTP listener ready")
        await ptb.initialize()
        initialized=True
        if service is not None:
            ptb.bot_data["media_service"]=service
            ptb.bot_data["stream_server"]=True
        await startup(ptb)
        await ptb.start()
        webhook_ready.set()
        webhook_task=asyncio.create_task(register_webhook(ptb.bot,secret,stop))
        await stop.wait()
    finally:
        webhook_ready.clear()
        if webhook_task is not None:
            webhook_task.cancel()
            await asyncio.gather(webhook_task,return_exceptions=True)
        await runner.cleanup()
        if ptb.running:
            await ptb.stop()
        await shutdown(ptb)
        if service is not None:
            await service.close()
        if factory is not None:
            await factory.close()
        if initialized:
            await ptb.shutdown()
        for sig in (signal.SIGINT,signal.SIGTERM):
            loop.remove_signal_handler(sig)

