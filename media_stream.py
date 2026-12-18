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
from urllib.parse import quote,urlparse

from aiohttp import web

CHUNK=1024*1024
MAX_STREAMS=2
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


def sync_secret():
    """Separate, opt-in credential for trusted membership status readers."""
    value=os.getenv("VIP_SYNC_SECRET","").strip()
    return value if re.fullmatch(r"[A-Za-z0-9_-]{32,128}",value) else ""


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


class StreamService:
    def __init__(self,bot,sql,admin_id):
        self.bot=bot
        self.sql=sql
        self.admin_ids=frozenset((admin_id,) if isinstance(admin_id,int) else admin_id)
        self.mt=None
        self.lock=asyncio.Lock()
        self.slots=asyncio.Semaphore(MAX_STREAMS)

    async def get_client(self):
        async with self.lock:
            if self.mt is not None:
                return self.mt
            from pyrogram import Client
            client=Client("jk-browser-stream",api_id=int(os.environ["API_ID"]),api_hash=os.environ["API_HASH"].strip(),
                          bot_token=os.environ["BOT_TOKEN"],in_memory=True,no_updates=True)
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
            return client

    async def close(self):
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
             "EXISTS(SELECT 1 FROM verified_users WHERE uid=g.uid AND expiry>%s),fs.enabled,g.expiry IS NULL "
            "FROM stream_grants g JOIN catalogue c ON c.id=g.movie_id "
            "JOIN search_preferences sp ON sp.id=1 JOIN bot_preferences bp ON bp.id=1 "
            "JOIN verification_settings vs ON vs.id=1 JOIN fsub_settings fs ON fs.id=1 "
            "JOIN stream_settings ss ON ss.id=1 "
            "WHERE g.digest=%s AND (g.expiry>%s OR (g.expiry IS NULL AND ss.share_links AND g.share_epoch=ss.share_epoch)) AND ss.enabled",(now,now,digest(token),now))
        if not rows:
            raise web.HTTPNotFound(text="Link unavailable or expired. Request the file again in the bot.")
        name,fid,kind,size,uid,file_hash,protected,maintenance,banned,verify,premium,verified,fsub,shared=rows[0]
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

    async def transfer(self,request):
        name,fid,kind,size=await self.authorize(request.match_info["token"])
        try:
            start,end,partial=byte_range(request.headers.get("Range"),size)
        except ValueError:
            raise web.HTTPRequestRangeNotSatisfiable(headers={"Content-Range":f"bytes */{size}","Accept-Ranges":"bytes"})
        headers=media_headers(name,kind,size,start,end,partial,attachment=request.path.startswith("/download/"))
        response=web.StreamResponse(status=206 if partial else 200,headers=headers)
        if request.method=="HEAD":
            await response.prepare(request)
            await response.write_eof()
            return response
        if self.slots.locked():
            raise web.HTTPServiceUnavailable(text="Both stream slots are busy. Try again shortly.",headers={"Retry-After":"5"})
        async with self.slots:
            iterator=None
            try:
                client=await self.get_client()
                iterator=range_chunks(client,fid,size,start,end)
                first=await asyncio.wait_for(anext(iterator),timeout=40)
            except asyncio.CancelledError:
                if iterator is not None:
                    await iterator.aclose()
                raise
            except Exception:
                if iterator is not None:
                    await iterator.aclose()
                logging.warning("Browser media fetch unavailable")
                raise web.HTTPServiceUnavailable(text="Media unavailable. Try Telegram or request a new link.") from None
            try:
                await response.prepare(request)
                await asyncio.wait_for(response.write(first),timeout=40)
                while True:
                    try:
                        chunk=await asyncio.wait_for(anext(iterator),timeout=60)
                    except StopAsyncIteration:
                        break
                    await asyncio.wait_for(response.write(chunk),timeout=40)
                await response.write_eof()
            except Exception:
                if request.transport is not None:
                    request.transport.close()
                logging.warning("Browser media transfer interrupted")
            finally:
                await iterator.aclose()
            return response


def create_web_app(ptb,service,secret):
    async def health(request):
        return web.Response(text="OK")

    async def telegram_webhook(request):
        presented=request.headers.get("X-Telegram-Bot-Api-Secret-Token","")
        if not secret or not hmac.compare_digest(secret.encode(),presented.encode()):
            raise web.HTTPForbidden()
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

    async def membership_status(request):
        # Read only: never expose credentials, payments, names, or access tokens.
        key=sync_secret()
        if not key:
            raise web.HTTPNotFound()
        auth=request.headers.get("Authorization","")
        if not hmac.compare_digest(("Bearer "+key).encode(),auth.encode()):
            raise web.HTTPForbidden()
        try:
            payload=await request.json()
            uid=payload["uid"]
            if type(uid) is not int or not 0<uid<2**52:
                raise ValueError()
        except Exception:
            raise web.HTTPBadRequest() from None
        rows=await service.sql(
            "SELECT COALESCE((SELECT expiry FROM members WHERE id=%s),0),"
            "COALESCE((SELECT expiry FROM verified_users WHERE uid=%s),0),"
            "EXISTS(SELECT 1 FROM banned_users WHERE uid=%s)",(uid,uid,uid))
        premium,verification,banned=rows[0]
        now=int(time.time())
        return web.json_response({"uid":uid,
            "premium_until":int(premium or 0) if not banned and (premium or 0)>now else 0,
            "verified_until":int(verification or 0) if not banned and (verification or 0)>now else 0},
            headers={"Cache-Control":"private, no-store","Referrer-Policy":"no-referrer","X-Robots-Tag":"noindex, nofollow"})

    @web.middleware
    async def safe_errors(request,handler):
        try:
            return await handler(request)
        except web.HTTPException as exc:
            exc.headers["Cache-Control"]="private, no-store"
            exc.headers["Referrer-Policy"]="no-referrer"
            exc.headers["X-Robots-Tag"]="noindex, nofollow"
            raise
        except Exception:
            logging.warning("Browser or webhook request failed")
            raise web.HTTPServiceUnavailable(text="Service temporarily unavailable.",headers={
                "Cache-Control":"private, no-store","Referrer-Policy":"no-referrer","X-Robots-Tag":"noindex, nofollow"}) from None

    application=web.Application(client_max_size=2*1024*1024,middlewares=[safe_errors])
    application.router.add_get("/",health)
    application.router.add_get("/healthz",health)
    application.router.add_post("/telegram",telegram_webhook)
    application.router.add_post("/internal/vip-sync/v1/status",membership_status)
    application.router.add_get("/watch/{token}",service.watch)
    application.router.add_get("/media/{token}",service.transfer)
    application.router.add_get("/download/{token}",service.transfer)
    return application


async def run_webhook_and_media(ptb,sql,admin_id,startup,shutdown):
    """Use the existing Koyeb HTTPS webhook and port with extra browser routes."""
    secret=os.environ["WEBHOOK_SECRET"]
    service=StreamService(ptb.bot,sql,admin_id)
    web_app=create_web_app(ptb,service,secret)
    runner=web.AppRunner(web_app,access_log=None,shutdown_timeout=5)
    stop=asyncio.Event()
    loop=asyncio.get_running_loop()
    for sig in (signal.SIGINT,signal.SIGTERM):
        loop.add_signal_handler(sig,stop.set)
    initialized=False
    try:
        await ptb.initialize()
        initialized=True
        ptb.bot_data["media_service"]=service
        ptb.bot_data["stream_server"]=configured()
        await startup(ptb)
        await ptb.start()
        await runner.setup()
        await web.TCPSite(runner,"0.0.0.0",int(os.getenv("PORT","8000"))).start()
        for attempt in range(5):
            try:
                await ptb.bot.set_webhook(
                    url=browser_base()+"/telegram",
                    secret_token=secret,drop_pending_updates=False,
                    allowed_updates=["message","edited_message","callback_query","channel_post","chat_join_request","chat_member","my_chat_member","pre_checkout_query"])
                break
            except Exception:
                if attempt==4:
                    raise
                await asyncio.sleep(2**attempt)
        await stop.wait()
    finally:
        await runner.cleanup()
        if ptb.running:
            await ptb.stop()
        await shutdown(ptb)
        await service.close()
        if initialized:
            await ptb.shutdown()
        for sig in (signal.SIGINT,signal.SIGTERM):
            loop.remove_signal_handler(sig)
