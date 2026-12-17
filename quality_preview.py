"""Generate a real video frame for premium-only Telegram delivery.

The temporary byte-range reader listens only on loopback, uses a one-time path
and shares the existing MTProto transfer pool. No public preview URL, whole-file
download, copied movie, or credentials are sent to an external service.
"""
import asyncio
import hashlib
from collections import OrderedDict
import json
import math
import os
import secrets
import shutil
import time
from dataclasses import dataclass

from aiohttp import web
from media_stream import CHUNK, byte_range, media_headers, range_chunks, eligible

MAX_FETCH_BYTES=64*1024*1024
MAX_REQUEST_SECONDS=65
COOLDOWN=8
CACHE_TTL=600
CACHE_BYTES=12*1024*1024
CACHE_ENTRIES=24
READ_CACHE_BYTES=16*1024*1024
FORMATS={".mp4":"mov",".m4v":"mov",".mov":"mov",".mkv":"matroska",".webm":"matroska"}


class PreviewError(Exception):
    """Only predefined diagnostic codes are passed to the user."""
    def __init__(self,message="Preview failed",code="decode_failed"):
        super().__init__(message)
        self.code=code


PREVIEW_REASONS={
    "mtproto_connect":"Telegram media connection failed. Check API_ID/API_HASH and hosting connectivity.",
    "file_read":"Telegram did not return media data. The file reference may be stale or unavailable.",
    "media_timeout":"Reading/decoding the video timed out.",
    "busy":"Media transfer slots are busy. Try again shortly.",
    "decode_failed":"FFmpeg could not decode a frame from this video.",
    "unsupported":"This video container is not supported.",
    "metadata":"The video metadata could not be read.",
    "budget":"Preview reached the bounded media-read limit.",
}


def failure_code(exc):
    if isinstance(exc,asyncio.TimeoutError):
        return "media_timeout"
    if isinstance(exc,PreviewError) and exc.code in PREVIEW_REASONS:
        return exc.code
    return "decode_failed"


@dataclass(frozen=True)
class Preview:
    image: bytes
    width: int
    height: int
    codec: str
    timestamp: float


def input_options(name,kind,prefix=b""):
    suffix=os.path.splitext((name or "").strip())[1].lower()
    demuxer=FORMATS.get(suffix,"mov" if kind=="video" else None)
    # Real file signatures are more reliable than a possibly inaccurate label.
    if prefix.startswith(b"\x1a\x45\xdf\xa3"):
        demuxer="matroska"
    elif len(prefix)>=8 and prefix[4:8] in (b"ftyp",b"moov",b"mdat",b"wide",b"free"):
        demuxer="mov"
    if not demuxer:
        raise PreviewError("Unsupported file","unsupported")
    # Force a local video container demuxer instead of interpreting arbitrary
    # playlists/manifests, and disallow external data references in MOV/MP4.
    args=["-f",demuxer,"-protocol_whitelist","http,tcp","-rw_timeout","12000000",
          "-probesize","1500000","-analyzeduration","1500000"]
    if demuxer=="mov":
        args+=["-enable_drefs","0"]
    return args


async def run_media_tool(args,timeout):
    proc=await asyncio.create_subprocess_exec(*args,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL)
    try:
        output,_=await asyncio.wait_for(proc.communicate(),timeout=timeout)
        if proc.returncode or not output:
            raise PreviewError("Media could not be decoded")
        return output
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.communicate()


async def extract_frame(url,name,kind,prefix=b""):
    options=input_options(name,kind,prefix)
    probe=await run_media_tool(["ffprobe","-v","error",*options,"-select_streams","V:0",
        "-show_entries","stream=width,height,codec_name:format=duration","-of","json",url],18)
    try:
        metadata=json.loads(probe)
        video=metadata["streams"][0]
        width,height=int(video["width"]),int(video["height"])
        if not (0<width<=16384 and 0<height<=16384 and width*height<=40_000_000):
            raise ValueError()
        codec=str(video.get("codec_name","unknown"))[:30]
        try:
            duration=float(metadata.get("format",{}).get("duration",0))
        except (ValueError,TypeError):
            duration=0
        if not math.isfinite(duration) or duration<=0:
            duration=0
    except (KeyError,IndexError,TypeError,ValueError) as exc:
        raise PreviewError("Video metadata unavailable","metadata") from exc
    # Start well inside the movie, rather than the opening logos or poster.
    # Seek to an earlier scene if a large or damaged container cannot seek far.
    # Short clips use proportional times and never intentionally seek past EOF.
    target=min(120,duration*0.35,max(0,duration-0.2)) if duration else 30
    fallback=min(15,duration*0.15,max(0,duration-0.2)) if duration else 8
    timestamps=list(dict.fromkeys([round(target,2),round(fallback,2)]))
    for stamp in timestamps:
        try:
            jpeg=await run_media_tool(["ffmpeg","-hide_banner","-nostdin","-loglevel","error",
                "-max_alloc","134217728","-threads","1","-filter_threads","1",
                "-ss",str(stamp),*options,"-i",url,"-map","0:V:0","-an","-sn","-dn",
                "-frames:v","1","-vf","scale='min(1280,iw)':'min(960,ih)':force_original_aspect_ratio=decrease,setsar=1",
                "-c:v","mjpeg","-q:v","2","-threads","1","-f","image2pipe","pipe:1"],18)
            if not (jpeg.startswith(b"\xff\xd8") and jpeg.endswith(b"\xff\xd9") and len(jpeg)<=5*1024*1024):
                raise PreviewError("Invalid frame")
            return Preview(jpeg,width,height,codec,stamp)
        except PreviewError:
            continue
        except asyncio.TimeoutError:
            continue
    raise PreviewError("No video frame available")


class PreviewService:
    def __init__(self,stream):
        self.stream=stream
        self.busy=False
        self.cooldown={}
        self.cache=OrderedDict()
        self.cache_bytes=0

    @property
    def available(self):
        return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))

    def reserve(self,uid):
        now=time.monotonic()
        self.cooldown={key:expiry for key,expiry in self.cooldown.items() if expiry>now}
        if not self.available:
            return "Quality preview is temporarily unavailable."
        if self.busy:
            return "Another quality preview is being prepared. Try again shortly."
        if uid in self.cooldown:
            return "Please wait 8 seconds before requesting another quality preview."
        self.busy=True
        self.cooldown[uid]=now+COOLDOWN
        return None

    def release(self):
        self.busy=False

    async def generate(self,name,fid,kind,size,fresh_id=None,delivery=None):
        if not eligible(name,kind,size) or not fid:
            raise PreviewError("Unsupported media","unsupported")
        # Identity includes the exact catalogue file ID and size. Never use a
        # title or filename alone to serve a cached screenshot of a different file.
        key=(hashlib.sha256(fid.encode()).digest(),size,kind)
        now=time.monotonic()
        for old,(expires,frame) in list(self.cache.items()):
            if expires<=now:
                self.cache_bytes-=len(frame.image)
                del self.cache[old]
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key][1]
        async with asyncio.timeout(MAX_REQUEST_SECONDS):
            frame=await self._generate(name,fid,kind,size,fresh_id,delivery)
        if isinstance(frame,Preview):
            self.cache[key]=(time.monotonic()+CACHE_TTL,frame)
            self.cache_bytes+=len(frame.image)
            while self.cache_bytes>CACHE_BYTES or len(self.cache)>CACHE_ENTRIES:
                _,(_,evicted)=self.cache.popitem(last=False)
                self.cache_bytes-=len(evicted.image)
        return frame

    async def _first_chunk(self,client,fid,size):
        if self.stream.slots.locked():
            raise PreviewError("Transfer slots busy","busy")
        async with self.stream.slots:
            chunks=range_chunks(client,fid,size,0,min(size,CHUNK)-1)
            try:
                return await asyncio.wait_for(anext(chunks),timeout=20)
            finally:
                await chunks.aclose()

    async def _generate(self,name,fid,kind,size,fresh_id=None,delivery=None):
        # Authenticate before FFprobe's HTTP reader starts, so a slow first
        # Telegram login doesn't consume the decoder's short network timeout.
        try:
            client=await asyncio.wait_for(self.stream.get_client(),timeout=35)
        except (Exception,asyncio.TimeoutError) as exc:
            raise PreviewError("MTProto startup failed","mtproto_connect") from exc
        remaining=MAX_FETCH_BYTES
        chosen=None
        prefix=None
        # Read the freshest verified delivery id first; fall back to catalogue id.
        for candidate in dict.fromkeys(x for x in (fresh_id,fid) if x):
            remaining-=CHUNK
            try:
                prefix=await self._first_chunk(client,candidate,size)
                chosen=candidate
                break
            except PreviewError as exc:
                if exc.code=="busy":
                    raise
            except Exception:
                pass
        if chosen is None and delivery:
            # Obtain a fresh MTProto reference from the bot's own delivered
            # message; only use it if its identity matches the expected file.
            chat_id,message_id,unique_id=delivery
            if unique_id and hasattr(client,"get_messages"):
                try:
                    msg=await asyncio.wait_for(client.get_messages(chat_id,message_id),timeout=12)
                    media=getattr(msg,kind,None)
                    if media and getattr(media,"file_unique_id",None)==unique_id and getattr(media,"file_size",None)==size:
                        chosen_id=media.file_id
                        remaining-=CHUNK
                        prefix=await self._first_chunk(client,chosen_id,size)
                        chosen=chosen_id
                except Exception:
                    pass
        if chosen is None or not prefix:
            raise PreviewError("Telegram media read failed","file_read")
        # Only loopback sees the temporary reader, and the prefetched chunk
        # answers metadata reads immediately without repeating network I/O.
        path="/"+secrets.token_urlsafe(24)
        last_error=None

        # FFmpeg frequently seeks back to headers or abandons a previous HTTP
        # request. Cache aligned blocks and release the Telegram transfer slot
        # before writing HTTP data. This prevents duplicate fetches and FFmpeg
        # seeks competing with a long-running MTProto generator.
        blocks=OrderedDict([(0,prefix)])
        block_bytes=len(prefix)
        fetch_lock=asyncio.Lock()

        async def block_at(index):
            nonlocal remaining,block_bytes
            async with fetch_lock:
                if index in blocks:
                    blocks.move_to_end(index)
                    return blocks[index]
                start=index*CHUNK
                length=min(CHUNK,size-start)
                if remaining<length:
                    raise PreviewError("Preview read budget","budget")
                remaining-=length
                if self.stream.slots.locked():
                    raise PreviewError("Transfer slots busy","busy")
                async with self.stream.slots:
                    chunks=range_chunks(client,chosen,size,start,start+length-1)
                    try:
                        piece=await asyncio.wait_for(anext(chunks),timeout=10)
                    finally:
                        await chunks.aclose()
                blocks[index]=piece
                block_bytes+=len(piece)
                while block_bytes>READ_CACHE_BYTES:
                    oldest=next(iter(blocks))
                    if oldest==0 and len(blocks)>1:
                        blocks.move_to_end(0)
                    _,evicted=blocks.popitem(last=False)
                    block_bytes-=len(evicted)
                return piece

        async def read(request):
            nonlocal last_error
            try:
                start,end,partial=byte_range(request.headers.get("Range"),size)
            except ValueError:
                raise web.HTTPRequestRangeNotSatisfiable(headers={"Content-Range":f"bytes */{size}"})
            response=web.StreamResponse(status=206 if partial else 200,
                headers=media_headers(name,kind,size,start,end,partial))
            if request.method=="HEAD":
                await response.prepare(request)
                await response.write_eof()
                return response
            try:
                await response.prepare(request)
                pos=start
                while pos<=end:
                    if request.transport is None or request.transport.is_closing():
                        break
                    chunk=await block_at(pos//CHUNK)
                    offset=pos%CHUNK
                    piece=chunk[offset:offset+end-pos+1]
                    if not piece:
                        raise PreviewError("Incomplete media","file_read")
                    await asyncio.wait_for(response.write(piece),timeout=10)
                    pos+=len(piece)
                if pos>end:
                    await response.write_eof()
            except asyncio.CancelledError:
                raise
            except (ConnectionError,BrokenPipeError):
                # Closing a range is normal during FFmpeg seeking.
                pass
            except Exception as exc:
                last_error=(failure_code(exc) if isinstance(exc,(PreviewError,asyncio.TimeoutError)) else "file_read")
                if request.transport is not None:
                    request.transport.close()
            return response

        app=web.Application()
        app.router.add_get(path,read)
        runner=web.AppRunner(app,access_log=None,handler_cancellation=True,shutdown_timeout=2)
        try:
            await runner.setup()
            site=web.TCPSite(runner,"127.0.0.1",0)
            await site.start()
            address=runner.addresses[0]
            try:
                return await extract_frame(f"http://127.0.0.1:{address[1]}{path}",name,kind,prefix)
            except (PreviewError,asyncio.TimeoutError) as exc:
                if last_error:
                    raise PreviewError("Preview read interrupted",last_error) from exc
                raise
        finally:
            await runner.cleanup()
