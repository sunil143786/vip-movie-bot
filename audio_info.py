"""Bounded, read-only inspection of actual media headers; no decoded screenshots."""
import asyncio
import hashlib
import json
import logging
import re
import shutil
import time
from collections import OrderedDict

from media_stream import CHUNK, eligible, range_chunks

MAX_READ=12*CHUNK
MAX_HEADER=4*CHUNK
CACHE_TTL=3600
CACHE_LIMIT=128
INSPECT_TIMEOUT=30
LANGUAGES={"hin":"Hindi","hi":"Hindi","eng":"English","en":"English","tam":"Tamil","ta":"Tamil",
           "tel":"Telugu","te":"Telugu","mal":"Malayalam","kan":"Kannada","ben":"Bengali",
           "mar":"Marathi","pan":"Punjabi","urd":"Urdu","jpn":"Japanese","kor":"Korean",
           "zho":"Chinese","chi":"Chinese","spa":"Spanish","fra":"French","fre":"French"}


class AudioInfoError(Exception):
    pass


def language(value):
    code=str(value or "").lower().strip()
    if not re.fullmatch(r"[a-z]{2,3}",code) or code in ("und","mul","zxx"):
        return "Unspecified"
    return LANGUAGES.get(code,code.upper())


def safe_label(value):
    value=str(value or "")
    return value.upper()[:32] if re.fullmatch(r"[a-zA-Z0-9_.+ -]{1,32}",value) else "Unknown"


def format_info(metadata):
    lines=["🎧 𝐉𝐊 • 𝐀𝐔𝐃𝐈𝐎 𝐈𝐍𝐅𝐎","━━━━━━━━━━━━━━━━","🎵 Audio tracks"]
    audio=metadata["audio"]
    for i,stream in enumerate(audio,1):
        count=stream.get("channels")
        layout=stream.get("layout")
        sound=layout if layout else f"{count} channels" if count else "Channels unknown"
        lines.append(f"{i}. {stream['language']} • {stream['codec']} • {sound}")
    if not audio:
        lines.append("No audio track detected.")
    lines.append("")
    lines.append("💬 Subtitles")
    subs=metadata["subtitles"]
    for i,stream in enumerate(subs,1):
        lines.append(f"{i}. {stream['language']} • {stream['codec']}")
    if not subs:
        lines.append("No embedded subtitle track detected.")
    lines.append("\n✅ Read from actual file metadata. Unspecified language tags cannot be identified automatically.")
    return "\n".join(lines)


def filename_info(name):
    """Only show explicit filename tags, never pretend they describe actual tracks."""
    from catalogue_details import LANGUAGES, has_tag
    value=str(name or "")[:1000]
    langs=[label for label in LANGUAGES if has_tag(value,label.replace(" ","[ ._-]*"))]
    codecs=[label for label,pattern in (
        ("Dolby Digital Plus (E-AC-3)",r"ddp(?:[ ._-]*[257][ ._-]*[01])?|e[ ._-]*ac[ ._-]*3|dd\+"),
        ("Dolby Digital (AC-3)",r"ac[ ._-]*3|dd[ ._-]*[257][ ._-]*[01]"),
        ("AAC",r"aac(?:[ ._-]*[257][ ._-]*[01])?"),
        ("DTS",r"dts(?:[ ._-]*hd)?"),("TrueHD",r"true[ ._-]*hd"),
        ("Atmos",r"atmos"),("FLAC",r"flac"),("Opus",r"opus"),
    ) if has_tag(value,pattern)]
    layout=re.search(r"(?<![A-Za-z0-9])(?:ddp|dd|aac|e[ ._-]*ac[ ._-]*3|ac[ ._-]*3|dts)[ ._-]*([257])[ ._-]+([01])(?![0-9])",value,re.I)
    lines=["🎧 𝐉𝐊 • 𝐀𝐔𝐃𝐈𝐎 𝐈𝐍𝐅𝐎","━━━━━━━━━━━━━━━━","📋 Filename tags (unverified)"]
    lines+=["🌐 Language tags: "+(" • ".join(langs) or "Not specified"),
            "🎵 Audio format tags: "+(" • ".join(codecs) or "Not specified")]
    if layout:
        lines.append("🔊 Channel tag: "+layout.group(1)+"."+layout.group(2))
    if has_tag(value,r"e[ ._-]*sub|e[ ._-]*subs|eng[ ._-]*subs?"):
        lines.append("💬 Subtitle tag: English")
    return "\n".join(lines)


def fallback_info(name,reason="Actual tracks could not be read."):
    return filename_info(name)+"\n\n⚠️ "+reason+" These are filename labels, not verified audio/subtitle tracks."


async def refreshed_file_id(client,delivery_ref):
    """Resolve only the already validated delivery; never inspect another user's file."""
    if not delivery_ref or not hasattr(client,"get_messages"):
        return None
    chat_id,message_id,unique_id=delivery_ref
    if not unique_id or not isinstance(message_id,int) or message_id<=0:
        return None
    try:
        message=await asyncio.wait_for(client.get_messages(chat_id,message_id),timeout=4)
        for kind in ("video","document"):
            media=getattr(message,kind,None)
            if getattr(media,"file_unique_id",None)==unique_id:
                return getattr(media,"file_id",None)
    except Exception as exc:
        logging.debug("Audio delivery reference refresh failed (%s)",type(exc).__name__)
    return None


def extract_metadata(data):
    streams=data.get("streams")
    if not isinstance(streams,list) or not any(isinstance(x,dict) and x.get("codec_type") in ("video","audio","subtitle") for x in streams):
        raise AudioInfoError("No readable tracks")
    result={"audio":[],"subtitles":[]}
    for stream in streams:
        if not isinstance(stream,dict):
            continue
        kind=stream.get("codec_type")
        if kind not in ("audio","subtitle"):
            continue
        tags=stream.get("tags") or {}
        entry={"language":language(tags.get("language")) if isinstance(tags,dict) else "Unspecified",
               "codec":safe_label(stream.get("codec_name"))}
        if kind=="audio":
            channels=stream.get("channels")
            entry["channels"]=channels if isinstance(channels,int) and 0<channels<=128 else None
            layout=stream.get("channel_layout")
            entry["layout"]=str(layout) if isinstance(layout,str) and re.fullmatch(r"[A-Za-z0-9.()+ -]{1,24}",layout) else None
        group=result["audio" if kind=="audio" else "subtitles"]
        if len(group)<24:
            group.append(entry)
    return result


async def probe(header,demuxer):
    args=["ffprobe","-v","error","-f",demuxer,"-protocol_whitelist","pipe",
          "-probesize","1000000","-analyzeduration","1000000"]
    if demuxer=="mov":
        args+=["-enable_drefs","0"]
    args+=["-show_entries","stream=codec_type,codec_name,channels,channel_layout:stream_tags=language","-of","json","pipe:0"]
    proc=await asyncio.create_subprocess_exec(*args,stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL)
    try:
        output,_=await asyncio.wait_for(proc.communicate(header),timeout=8)
        if proc.returncode or len(output)>512*1024:
            raise AudioInfoError("Unable to inspect tracks")
        return extract_metadata(json.loads(output))
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.communicate()


class HeaderReader:
    def __init__(self,client,stream,fid,size):
        self.client,self.stream,self.fid,self.size=client,stream,fid,size
        self.blocks={}
        self.remaining=MAX_READ

    async def read(self,start,length):
        if start<0 or length<1 or start+length>self.size or length>MAX_HEADER:
            raise AudioInfoError("Invalid header range")
        pieces=[]
        pos=start
        while pos<start+length:
            index=pos//CHUNK
            if index not in self.blocks:
                base=index*CHUNK
                count=min(CHUNK,self.size-base)
                if count>self.remaining or self.stream.slots.locked():
                    raise AudioInfoError("Read budget or transfer slots")
                self.remaining-=count
                async with self.stream.slots:
                    chunks=range_chunks(self.client,self.fid,self.size,base,base+count-1)
                    try:
                        self.blocks[index]=await asyncio.wait_for(anext(chunks),timeout=8)
                    finally:
                        await chunks.aclose()
            data=self.blocks[index]
            offset=pos%CHUNK
            piece=data[offset:offset+start+length-pos]
            if not piece:
                raise AudioInfoError("Incomplete media header")
            pieces.append(piece)
            pos+=len(piece)
        return b"".join(pieces)

    async def mp4_header(self):
        # Walk top-level atoms, skipping large media payloads without reading
        # them. moov contains track descriptions even when at the end of MP4.
        pos=0
        ftyp=b""
        for _ in range(64):
            if pos+8>self.size:
                break
            raw=await self.read(pos,min(16,self.size-pos))
            size=int.from_bytes(raw[:4],"big")
            kind=raw[4:8]
            minimum=8
            if size==1:
                if len(raw)<16: break
                size=int.from_bytes(raw[8:16],"big")
                minimum=16
            elif size==0:
                size=self.size-pos
            if size<minimum or pos+size>self.size:
                break
            if kind==b"ftyp" and size<=4096:
                ftyp=await self.read(pos,size)
            if kind==b"moov":
                return ftyp+await self.read(pos,size)
            pos+=size
        raise AudioInfoError("MP4 metadata unavailable")


class AudioInfoService:
    def __init__(self,stream):
        self.stream=stream
        self.cache=OrderedDict()
        self.busy=False

    @property
    def available(self):
        return bool(shutil.which("ffprobe"))

    def cached(self,fid,size):
        key=(hashlib.sha256(fid.encode()).digest(),size)
        entry=self.cache.get(key)
        if entry and entry[0]>time.monotonic():
            self.cache.move_to_end(key)
            return entry[1]
        self.cache.pop(key,None)
        return None

    async def inspect(self,name,fid,kind,size,fresh_id=None,delivery_ref=None):
        if not eligible(name,kind,size):
            raise AudioInfoError("Unsupported media")
        cached=self.cached(fid,size)
        if cached is not None:
            return cached
        async with asyncio.timeout(INSPECT_TIMEOUT):
            client=await self.stream.get_client()
            result=None
            candidates=list(dict.fromkeys(item for item in (fresh_id,fid) if item))
            tried=set()
            last_error=None
            # The Bot API's freshly delivered ID normally works immediately.
            # If it is stale, resolve the same delivery via MTProto and retry.
            while candidates:
                candidate=candidates.pop(0)
                tried.add(candidate)
                try:
                    reader=HeaderReader(client,self.stream,candidate,size)
                    prefix=await reader.read(0,min(CHUNK,size))
                    if prefix.startswith(b"\x1a\x45\xdf\xa3"):
                        try:
                            result=await probe(prefix,"matroska")
                        except (AudioInfoError,ValueError):
                            if size<=len(prefix):
                                raise
                            result=await probe(await reader.read(0,min(MAX_HEADER,size)),"matroska")
                    elif prefix[4:8] in (b"ftyp",b"moov",b"mdat",b"wide",b"free"):
                        result=await probe(await reader.mp4_header(),"mov")
                    else:
                        raise AudioInfoError("Unknown media signature")
                    break
                except Exception as exc:
                    last_error=exc
                    logging.info("Audio metadata read failed (%s)",type(exc).__name__)
                    if delivery_ref:
                        refreshed=await refreshed_file_id(client,delivery_ref)
                        delivery_ref=None
                        if refreshed and refreshed not in tried:
                            candidates=[refreshed]+[item for item in candidates if item!=refreshed]
            if result is None:
                raise AudioInfoError("Could not inspect the media headers") from last_error
        key=(hashlib.sha256(fid.encode()).digest(),size)
        self.cache[key]=(time.monotonic()+CACHE_TTL,result)
        while len(self.cache)>CACHE_LIMIT:
            self.cache.popitem(last=False)
        return result
