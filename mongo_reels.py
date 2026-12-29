"""Bounded public, authorized Reel downloads; no credentials or cookies."""
import asyncio,os,time,logging,json
from urllib.parse import urlparse
from telegram import InlineKeyboardMarkup,InlineKeyboardButton
REEL_MAX_BYTES=45*1024*1024
REEL_DOWNLOAD_TIMEOUT=50
REEL_COOLDOWN=30
REEL_HELP=(
    "📸 𝐉𝐊 • INSTAGRAM REELS\n"
    "━━━━━━━━━━━━━━━━\n"
    "✅ Copy a public Reel link from Instagram.\n"
    "✅ Paste the link directly into this private chat.\n"
    "✅ Receive the MP4 video with source audio when available (up to 45 MB).\n\n"
    "Example: https://www.instagram.com/reel/EXAMPLE_ID/\n"
    "Or: /reel https://www.instagram.com/reel/EXAMPLE_ID/\n\n"
    "Download only your own or authorized Reels. Private, login-required "
    "and unavailable videos are not supported."
)
REEL_UNAVAILABLE=(
    "❌ Reel unavailable. Instagram may require login or restrict access, "
    "or the video may exceed 45 MB. Try a different authorized public Reel. "
    "Private and restricted videos are not supported."
)


def reel_enabled():
    return os.getenv("REELS_ENABLED","1").strip().lower() not in ("0","false","off","no")


def instagram_url(value):
    # Recognize only the exact Instagram host. Never treat an arbitrary
    # website, redirect link or user-supplied URL as a download target.
    try:
        parsed=urlparse(value.strip())
        return parsed.scheme.lower()=="https" and parsed.netloc.lower() in (
            "instagram.com","www.instagram.com","m.instagram.com")
    except (TypeError,ValueError,AttributeError):
        return False


def canonical_reel(value):
    import re
    if not isinstance(value,str) or len(value)>2048 or not instagram_url(value):
        return None
    parsed=urlparse(value.strip())
    if any(ch.isspace() for ch in value.strip()):
        return None
    match=re.fullmatch(r"/(?:reel|reels)/([A-Za-z0-9_-]{1,64})/?",parsed.path)
    if not match:
        return None
    # Drop all tracking parameters and fragments; only the post code leaves
    # the bot. No credentials, host overrides, ports or user info are accepted.
    return f"https://www.instagram.com/reel/{match.group(1)}/"


async def reel_menu(u,c):
    if u.effective_chat.type!="private":
        await u.effective_message.reply_text("Open the private bot to download Reels.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Open Bot",url=f"https://t.me/{c.bot.username}")]]))
        return
    if not reel_enabled():
        await u.effective_message.reply_text("Reel downloader is temporarily unavailable.")
        return
    await u.effective_message.reply_text(REEL_HELP,disable_web_page_preview=True,
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("‹ Back",callback_data="home",style="success")]]))


async def fetch_public_reel(url,folder):
    """Run an isolated, bounded downloader, without inherited secrets."""
    import sys
    from pathlib import Path
    if url!=canonical_reel(url):
        raise ValueError("Invalid Reel URL")
    folder=Path(folder)
    path=folder/"reel.mp4"
    # Linux/Koyeb child file-size limit also covers servers with missing
    # Content-Length. Prefer original separate video/audio streams when
    # available (some Instagram MP4 variants omit sound), otherwise use
    # the original direct MP4. FFmpeg merges by stream copy, no re-encoding.
    runner=("import resource,runpy;"
        f"resource.setrlimit(resource.RLIMIT_FSIZE,({REEL_MAX_BYTES},{REEL_MAX_BYTES}));"
        "runpy.run_module('yt_dlp',run_name='__main__')")
    argv=[sys.executable,"-c",runner,
        "--ignore-config","--no-plugin-dirs","--no-cache-dir",
        "--no-cookies","--no-cookies-from-browser","--no-js-runtimes",
        "--use-extractors","instagram","--no-playlist","--playlist-items","1",
        "--socket-timeout","8","--retries","0","--fragment-retries","0","--extractor-retries","0",
        "--format",("bestvideo[ext=mp4][protocol^=http][url^='https://']+"
            "bestaudio[ext~='^(m4a|mp4|aac)$'][protocol^=http][url^='https://']/"
            "best[ext=mp4][protocol=https][acodec^=mp4a]/"
            "best[ext=mp4][protocol=https][acodec=aac]/"
            "best[ext=mp4][protocol=https]/bestvideo[ext=mp4][protocol=https]"),
        "--merge-output-format","mp4",
        "--max-filesize",str(REEL_MAX_BYTES),"--fixup","never",
        "--no-progress","--no-warnings","--output","reel.%(ext)s","--",url]
    env={"PATH":os.environ.get("PATH","/usr/local/bin:/usr/bin:/bin"),
         "HOME":str(folder),"LANG":"C.UTF-8"}
    proc=await asyncio.create_subprocess_exec(*argv,cwd=str(folder),env=env,start_new_session=True,
        stdin=asyncio.subprocess.DEVNULL,stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL)
    try:
        rc=await asyncio.wait_for(proc.wait(),REEL_DOWNLOAD_TIMEOUT)
    finally:
        if proc.returncode is None:
            # Kill FFmpeg descendants as well on timeouts or shutdown.
            import signal
            try:
                os.killpg(proc.pid,signal.SIGKILL)
            except ProcessLookupError:
                pass
            await proc.wait()
    if rc or not path.is_file() or not (0<path.stat().st_size<=REEL_MAX_BYTES):
        raise ValueError("Reel unavailable")
    # Verify the expected ISO base media file signature before sending.
    with path.open("rb") as media:
        header=media.read(12)
    if len(header)<12 or header[4:8]!=b"ftyp":
        raise ValueError("Invalid MP4")
    return path


async def reel_has_audio(path):
    """Return True/False for an actual audio stream, or None if probing failed."""
    proc=None
    try:
        proc=await asyncio.create_subprocess_exec(
            "ffprobe","-v","error","-protocol_whitelist","file,pipe",
            "-show_entries","stream=codec_type","-of","json","-i",str(path),
            stdin=asyncio.subprocess.DEVNULL,stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env={"PATH":os.environ.get("PATH","/usr/local/bin:/usr/bin:/bin"),"LANG":"C.UTF-8"})
        output,_=await asyncio.wait_for(proc.communicate(),5)
        if proc.returncode:
            return None
        streams=json.loads(output).get("streams",[])
        if not any(stream.get("codec_type")=="video" for stream in streams):
            return None
        return any(stream.get("codec_type")=="audio" for stream in streams)
    except asyncio.CancelledError:
        raise
    except Exception:
        logging.debug("Reel audio check unavailable")
        return None
    finally:
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()


def reel_audio_caption(has_audio):
    if has_audio is True:
        return "🔊 Audio track included • Tap the video to unmute."
    if has_audio is False:
        return "🔇 No audio track available from Instagram."
    return "🎧 Audio could not be checked • Tap the video to unmute."


async def reel_worker(m,url,state,uid):
    import tempfile
    progress=None
    failure=None
    try:
        try:
            progress=await m.reply_text("⏳ Please wait... Downloading your Reel.",
                disable_notification=True,read_timeout=5,connect_timeout=3,write_timeout=5,pool_timeout=1)
        except Exception:
            # An optional notification must not prevent a successful result.
            logging.debug("Reel progress unavailable")
        with tempfile.TemporaryDirectory(prefix="jk-reel-") as folder:
            path=await fetch_public_reel(url,folder)
            has_audio=await reel_has_audio(path)
            from telegram import InputFile
            with path.open("rb") as media:
                # Stream the file handle rather than allocating an entire
                # additional video-sized bytes object on a small instance.
                video=InputFile(media,filename="Instagram_Reel.mp4",read_file_handle=False)
                await m.reply_video(video=video,supports_streaming=True,
                    caption="✅ 𝐉𝐊 • REEL DOWNLOAD\n📸 Instagram Reel\n"+reel_audio_caption(has_audio)+"\n💾 Save authorized content only.",
                    connect_timeout=5,pool_timeout=2,read_timeout=30,write_timeout=45)
    except asyncio.CancelledError:
        raise
    except asyncio.TimeoutError:
        failure="⏳ Reel download timed out. Try a shorter public Reel later."
    except Exception:
        # Do not expose the original URL, downloader stderr, or internal details.
        logging.debug("Reel download unavailable")
        failure=REEL_UNAVAILABLE
    finally:
        try:
            if failure:
                if progress:
                    try:
                        await progress.edit_text(failure,read_timeout=5,connect_timeout=3,pool_timeout=1)
                    except Exception:
                        await m.reply_text(failure,read_timeout=5,connect_timeout=3,pool_timeout=1)
                else:
                    await m.reply_text(failure,read_timeout=5,connect_timeout=3,pool_timeout=1)
            elif progress:
                await progress.delete(read_timeout=5,connect_timeout=3,pool_timeout=1)
        except Exception:
            logging.debug("Reel status update unavailable")
        finally:
            state["active"].discard(uid)


async def start_reel_download(u,c,value):
    m=u.effective_message
    if u.effective_chat.type!="private":
        await reel_menu(u,c)
        return
    if not reel_enabled():
        await m.reply_text("Reel downloader is temporarily unavailable.")
        return
    url=canonical_reel(value)
    if not url:
        await m.reply_text("Send a full public Instagram Reel link.\n"
            "Example: https://www.instagram.com/reel/EXAMPLE_ID/\n"
            "Open the Reel first; short share redirects and profiles are not supported.",
            disable_web_page_preview=True)
        return
    uid=u.effective_user.id
    state=c.bot_data.setdefault("_reel_jobs",{"active":set(),"last":{}})
    now=time.monotonic()
    if uid in state["active"]:
        await m.reply_text("⏳ Your Reel is already being downloaded.")
        return
    if state["active"]:
        await m.reply_text("⏳ Reel downloader is busy. Try again shortly. Movie search is still available.")
        return
    remaining=REEL_COOLDOWN-(now-state["last"].get(uid,now-REEL_COOLDOWN))
    if remaining>0:
        await m.reply_text(f"Please wait {int(remaining)+1} seconds before another Reel.")
        return
    state["active"].add(uid)
    state["last"].pop(uid,None)
    state["last"][uid]=now
    while len(state["last"])>256:
        state["last"].pop(next(iter(state["last"])))
    task=reel_worker(m,url,state,uid)
    try:
        c.application.create_task(task,update=u)
    except Exception:
        task.close()
        state["active"].discard(uid)
        await m.reply_text("Reel downloader is temporarily unavailable.")


async def reel_command(u,c):
    if not c.args:
        await reel_menu(u,c)
    else:
        await start_reel_download(u,c," ".join(c.args))

