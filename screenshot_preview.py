"""Private, bounded video screenshots. Never substitute a thumbnail."""
import asyncio
import io
import json
import math
import os
import secrets
import shutil
import tempfile
import time
from collections import OrderedDict
from pathlib import Path

from aiohttp import web
from PIL import Image, ImageDraw, ImageFont
from media_stream import CHUNK, byte_range, range_chunks

COUNT = 5
SMALL_FILE = 20 * 1024 * 1024
READ_LIMIT = 96 * 1024 * 1024
TIME_LIMIT = 100
COOLDOWN = 30
FORMATS = {".mp4": "mov", ".m4v": "mov", ".mov": "mov",
           ".mkv": "matroska", ".webm": "matroska", ".avi": "avi"}


class ScreenshotError(Exception):
    pass


def candidate(name, kind):
    return kind == "video" or (kind == "document" and Path(name or "").suffix.lower() in FORMATS)


def demuxer(name, kind, prefix):
    if prefix.startswith(b"\x1a\x45\xdf\xa3"):
        return "matroska"
    if len(prefix) >= 12 and prefix[:4] == b"RIFF" and prefix[8:12] == b"AVI ":
        return "avi"
    if len(prefix) >= 8 and prefix[4:8] in (b"ftyp", b"moov", b"mdat", b"wide", b"free"):
        return "mov"
    # Do not hand untrusted playlists or container names to an autodetector.
    raise ScreenshotError("Unsupported video container.")


def input_args(fmt, remote):
    args = ["-f", fmt, "-protocol_whitelist", "http,tcp" if remote else "file,pipe",
            "-probesize", "3000000", "-analyzeduration", "3000000"]
    if remote:
        args += ["-rw_timeout", "10000000"]
    if fmt == "mov":
        args += ["-enable_drefs", "0"]
    return args


async def run_tool(args, timeout):
    # No bot token, API credentials, or DB URL in the decoder environment.
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C"})
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
        if proc.returncode or not out:
            raise ScreenshotError("Video could not be decoded.")
        return out
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.communicate()


def timestamps(duration):
    if not math.isfinite(duration) or duration <= 0:
        raise ScreenshotError("Video duration unavailable.")
    return [duration * f for f in (0.1, 0.3, 0.5, 0.7, 0.9)]


def make_sheet(frames, width, height):
    # Run image composition off the bot's event loop.
    tile_w, tile_h, label_h, gap = 640, 360, 28, 8
    rows = (len(frames) + 1) // 2
    sheet = Image.new("RGB", (2 * tile_w + 3 * gap, rows * (tile_h + label_h + gap) + 48), "#11141a")
    draw = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.truetype("DejaVuSans.ttf", 20)
    except OSError:
        font = ImageFont.load_default()
    draw.text((gap, 10), f"JK VIP  |  ACTUAL VIDEO FRAMES  |  {width} x {height}", fill="#e6e9ee", font=font)
    for i, (stamp, data) in enumerate(frames):
        with Image.open(io.BytesIO(data)) as original:
            if original.format != "JPEG" or original.width > tile_w or original.height > tile_h:
                raise ScreenshotError("Invalid decoded image.")
            frame = original.convert("RGB")
        x = gap + (i % 2) * (tile_w + gap)
        y = 44 + (i // 2) * (tile_h + label_h + gap)
        sheet.paste(frame, (x + (tile_w - frame.width)//2, y + (tile_h - frame.height)//2))
        seconds = int(stamp)
        draw.text((x + 6, y + tile_h + 3), f"{seconds//3600:02d}:{seconds//60%60:02d}:{seconds%60:02d}", fill="#e6e9ee", font=font)
    result = io.BytesIO()
    sheet.save(result, "JPEG", quality=92)
    return result.getvalue()


async def extract(source, fmt, remote=False):
    opts = input_args(fmt, remote)
    raw = await run_tool(["ffprobe", "-v", "error", "-max_alloc", "134217728",
        *opts, "-select_streams", "V:0",
        "-show_entries", "stream=width,height,duration:format=duration",
        "-of", "json", str(source)], 18)
    try:
        meta = json.loads(raw)
        stream = meta["streams"][0]
        width, height = int(stream["width"]), int(stream["height"])
        if width < 1 or height < 1 or width * height > 16_800_000:
            raise ValueError()
        duration = float(meta.get("format", {}).get("duration") or stream["duration"])
        points = timestamps(duration)
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise ScreenshotError("Video metadata unavailable.") from exc
    frames = []
    for point in points:
        try:
            image = await run_tool(["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error",
                "-max_alloc", "134217728", "-threads", "1", "-filter_threads", "1",
                "-ss", f"{point:.3f}", *opts, "-i", str(source),
                "-map", "0:V:0", "-an", "-sn", "-dn", "-frames:v", "1",
                "-vf", "scale=640:360:force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1",
                "-c:v", "mjpeg", "-q:v", "2", "-threads", "1", "-f", "image2pipe", "pipe:1"], 12)
            if not (image.startswith(b"\xff\xd8") and image.endswith(b"\xff\xd9") and len(image) <= 1024*1024):
                raise ScreenshotError("Invalid decoded frame.")
            frames.append((point, image))
        except (ScreenshotError, TimeoutError):
            # A partial result is explicitly labelled, never replaced by a cover.
            continue
    if not frames:
        raise ScreenshotError("No actual frames decoded.")
    return await asyncio.to_thread(make_sheet, frames, width, height), len(frames), width, height


class RangeReader:
    """Read on demand without downloading a multi-GB video or exposing a public URL."""
    def __init__(self, stream, client, file_id, size):
        self.stream, self.client, self.file_id, self.size = stream, client, file_id, size
        self.remaining = READ_LIMIT
        self.cache = OrderedDict()
        self.lock = asyncio.Lock()

    async def block(self, index):
        async with self.lock:
            if index in self.cache:
                self.cache.move_to_end(index)
                return self.cache[index]
            start = index * CHUNK
            length = min(CHUNK, self.size - start)
            if length <= 0 or self.remaining < length or self.stream.slots.locked():
                raise ScreenshotError("Media read budget reached or server busy.")
            self.remaining -= length
            async with self.stream.slots:
                chunks = range_chunks(self.client, self.file_id, self.size, start, start + length - 1)
                try:
                    chunk = await asyncio.wait_for(anext(chunks), timeout=10)
                finally:
                    await chunks.aclose()
            if len(chunk) != length:
                raise ScreenshotError("Incomplete media data.")
            self.cache[index] = chunk
            while len(self.cache) > 8:
                self.cache.popitem(last=False)
            return chunk

    async def serve(self, request):
        try:
            start, end, partial = byte_range(request.headers.get("Range"), self.size)
        except ValueError:
            raise web.HTTPRequestRangeNotSatisfiable(headers={"Content-Range": f"bytes */{self.size}"})
        headers = {"Accept-Ranges": "bytes", "Content-Type": "application/octet-stream",
                   "Content-Length": str(end-start+1)}
        if partial:
            headers["Content-Range"] = f"bytes {start}-{end}/{self.size}"
        response = web.StreamResponse(status=206 if partial else 200, headers=headers)
        await response.prepare(request)
        try:
            if request.method != "HEAD":
                while start <= end:
                    chunk = await self.block(start // CHUNK)
                    offset = start % CHUNK
                    piece = chunk[offset:offset + end-start+1]
                    if not piece:
                        raise ScreenshotError("Incomplete range.")
                    await asyncio.wait_for(response.write(piece), timeout=5)
                    start += len(piece)
            await response.write_eof()
        except asyncio.CancelledError:
            raise
        except Exception:
            # FFmpeg closes an old range while seeking. Terminate interrupted
            # responses instead of reporting a false successful full read.
            if request.transport is not None:
                request.transport.close()
        return response


async def read_screenshots(bot, stream, file_id, name, kind, size, delivery_ref=None):
    if not candidate(name, kind) or not isinstance(size, int) or not 0 < size <= 4 * 1024**3:
        raise ScreenshotError("Unsupported file or missing size.")
    async with asyncio.timeout(TIME_LIMIT):
        if size <= SMALL_FILE:
            try:
                with tempfile.TemporaryDirectory(prefix="jk-shot-") as temp:
                    path = Path(temp) / "input"
                    media = await bot.get_file(file_id, read_timeout=15, connect_timeout=5)
                    await media.download_to_drive(custom_path=path, read_timeout=25, connect_timeout=5)
                    if path.stat().st_size != size:
                        raise ScreenshotError("Incomplete download.")
                    with path.open("rb") as f:
                        fmt = demuxer(name, kind, f.read(16))
                    return await extract(path, fmt)
            except (ScreenshotError, TimeoutError):
                raise
            except Exception:
                if stream is None:
                    raise ScreenshotError("Telegram media download unavailable.") from None
        if stream is None:
            raise ScreenshotError("Large videos need the existing Telegram media service.")
        client = await asyncio.wait_for(stream.get_client(), timeout=30)
        reader = RangeReader(stream, client, file_id, size)
        try:
            prefix = await reader.block(0)
        except Exception:
            # Refresh a stale file reference only using the same verified message.
            if not delivery_ref:
                raise
            from audio_info import refreshed_file_id
            fresh = await refreshed_file_id(client, delivery_ref)
            if not fresh or fresh == file_id:
                raise
            reader.file_id = fresh
            prefix = await reader.block(0)
        fmt = demuxer(name, kind, prefix)
        app = web.Application()
        route = "/" + secrets.token_urlsafe(24)
        app.router.add_get(route, reader.serve)
        runner = web.AppRunner(app, access_log=None, handler_cancellation=True, shutdown_timeout=1)
        try:
            await runner.setup()
            await web.TCPSite(runner, "127.0.0.1", 0).start()
            return await extract(f"http://127.0.0.1:{runner.addresses[0][1]}{route}", fmt, remote=True)
        finally:
            await runner.cleanup()


class JobLimit:
    def __init__(self):
        self.busy = False
        self.last = {}

    def reserve(self, uid):
        now = time.monotonic()
        self.last = {key: expiry for key, expiry in self.last.items() if expiry > now}
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            return "Screenshot service is temporarily unavailable."
        if self.busy:
            return "⏳ Screenshot service is busy. Try again shortly."
        if uid in self.last:
            return "Please wait 30 seconds before requesting another screenshot."
        self.busy = True
        self.last[uid] = now + COOLDOWN
        return None

    def release(self):
        self.busy = False
