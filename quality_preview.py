"""Generate a real video frame for premium-only Telegram delivery.

The temporary byte-range reader listens only on loopback, uses a one-time path
and shares the existing MTProto transfer pool. No public preview URL, whole-file
download, copied movie, or credentials are sent to an external service.
"""
import asyncio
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
MAX_REQUEST_SECONDS=60
COOLDOWN=30
FORMATS={".mp4":"mov",".m4v":"mov",".mov":"mov",".mkv":"matroska",".webm":"matroska"}


class PreviewError(Exception):
    pass


@dataclass(frozen=True)
class Preview:
    image: bytes
    width: int
    height: int
    codec: str
    timestamp: float


def input_options(name,kind):
    suffix=os.path.splitext(name or "")[1].lower()
    demuxer=FORMATS.get(suffix,"mov" if kind=="video" else None)
    if not demuxer:
        raise PreviewError("Unsupported file")
    # Force a local video container demuxer instead of interpreting arbitrary
    # playlists/manifests, and disallow external data references in MOV/MP4.
    args=["-f",demuxer,"-protocol_whitelist","http,tcp","-rw_timeout","8000000",
          "-probesize","5000000","-analyzeduration","5000000"]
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


async def extract_frame(url,name,kind):
    options=input_options(name,kind)
    probe=await run_media_tool(["ffprobe","-v","error",*options,"-select_streams","V:0",
        "-show_entries","stream=width,height,codec_name:format=duration","-of","json",url],15)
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
        raise PreviewError("Video metadata unavailable") from exc
    # Prefer a frame from within the film (not a cover or title). A near-start
    # frame is a genuine fallback for containers that cannot seek accurately.
    target=min(duration*0.18,max(0,duration-0.2)) if duration else 5
    fallback=min(1,max(0,duration/2)) if duration else 0
    timestamps=list(dict.fromkeys([round(target,2),round(fallback,2)]))
    for stamp in timestamps:
        try:
            jpeg=await run_media_tool(["ffmpeg","-hide_banner","-nostdin","-loglevel","error",
                "-max_alloc","134217728","-threads","1","-filter_threads","1",
                "-ss",str(stamp),*options,"-i",url,"-map","0:V:0","-an","-sn","-dn",
                "-frames:v","1","-vf","scale='min(1280,iw)':'min(960,ih)':force_original_aspect_ratio=decrease,setsar=1",
                "-c:v","mjpeg","-q:v","2","-threads","1","-f","image2pipe","pipe:1"],20)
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
            return "Please wait 30 seconds before requesting another quality preview."
        self.busy=True
        self.cooldown[uid]=now+COOLDOWN
        return None

    def release(self):
        self.busy=False

    async def generate(self,name,fid,kind,size):
        if not eligible(name,kind,size) or not fid:
            raise PreviewError("Unsupported media")
        async with asyncio.timeout(MAX_REQUEST_SECONDS):
            return await self._generate(name,fid,kind,size)

    async def _generate(self,name,fid,kind,size):
        # One ephemeral local-only endpoint per preview. It is neither a public
        # route nor a browser grant. Budget counts actual MTProto chunk reads.
        path="/"+secrets.token_urlsafe(24)
        remaining=MAX_FETCH_BYTES

        async def read(request):
            nonlocal remaining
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
            if self.stream.slots.locked() or remaining<CHUNK:
                raise web.HTTPServiceUnavailable()
            async with self.stream.slots:
                chunks=None
                try:
                    client=await self.stream.get_client()
                    chunks=range_chunks(client,fid,size,start,end)
                    await response.prepare(request)
                    while remaining>=CHUNK:
                        # Reserve a whole MTProto chunk before fetching it.
                        remaining-=CHUNK
                        try:
                            piece=await asyncio.wait_for(anext(chunks),timeout=10)
                        except StopAsyncIteration:
                            await response.write_eof()
                            return response
                        await asyncio.wait_for(response.write(piece),timeout=10)
                    if request.transport is not None:
                        request.transport.close()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    if response.prepared:
                        if request.transport is not None:
                            request.transport.close()
                    else:
                        raise web.HTTPServiceUnavailable() from None
                finally:
                    if chunks is not None:
                        await chunks.aclose()
            return response

        app=web.Application()
        app.router.add_get(path,read)
        runner=web.AppRunner(app,access_log=None,handler_cancellation=True,shutdown_timeout=2)
        try:
            await runner.setup()
            site=web.TCPSite(runner,"127.0.0.1",0)
            await site.start()
            address=runner.addresses[0]
            return await extract_frame(f"http://127.0.0.1:{address[1]}{path}",name,kind)
        finally:
            await runner.cleanup()
