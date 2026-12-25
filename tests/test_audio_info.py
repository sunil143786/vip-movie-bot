import asyncio
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from test_compat import bot
import audio_info as ai
from media_stream import CHUNK


class AudioButtonTests(unittest.IsolatedAsyncioTestCase):
    def test_untagged_language_is_not_guessed(self):
        result=ai.extract_metadata({"streams":[{"codec_type":"audio","codec_name":"aac","channels":6,"channel_layout":"5.1"}]})
        self.assertIn("Unspecified • AAC • 5.1",ai.format_info(result))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"FFmpeg missing")
class RealAudioTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_mkv_and_mp4_audio_tags_and_subtitles(self):
        with tempfile.TemporaryDirectory() as folder:
            sub=Path(folder)/"sub.srt"
            sub.write_text("1\n00:00:00,000 --> 00:00:01,000\nTest\n")
            for ext in ("mkv","mp4"):
                path=Path(folder)/("movie."+ext)
                subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","color=size=160x90:rate=10:d=2",
                    "-f","lavfi","-i","sine=frequency=440:duration=2","-f","lavfi","-i","sine=frequency=880:duration=2",
                    "-i",str(sub),"-map","0:v","-map","1:a","-map","2:a","-map","3:s",
                    "-c:v","libx264","-threads","1","-c:a","aac","-c:s","srt" if ext=="mkv" else "mov_text",
                    "-metadata:s:a:0","language=hin","-metadata:s:a:1","language=eng","-metadata:s:s:0","language=eng",str(path)],check=True)
                data=path.read_bytes()
                calls=[]
                async def chunks(fid,offset,limit):
                    calls.append(offset)
                    for i in range(offset,offset+limit):
                        yield data[i*CHUNK:(i+1)*CHUNK]
                service=ai.AudioInfoService(NS(slots=asyncio.Semaphore(1),get_client=AsyncMock(return_value=NS(stream_media=chunks))))
                result=await service.inspect(path.name,"file","document",len(data))
                self.assertEqual([a["language"] for a in result["audio"]],["Hindi","English"])
                self.assertEqual([a["codec"] for a in result["audio"]],["AAC","AAC"])
                self.assertEqual(result["subtitles"][0]["language"],"English")
                before=list(calls)
                self.assertEqual(await service.inspect(path.name,"file","document",len(data)),result)
                self.assertEqual(calls,before)

    async def test_large_mp4_reads_only_header_ranges(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"clip.mp4"
            subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","color=size=160x90:rate=10:d=2",
                            "-f","lavfi","-i","sine=duration=2","-c:v","libx264","-threads","1",
                            "-c:a","aac","-metadata:s:a:0","language=hin",str(path)],check=True)
            data=path.read_bytes()
            pos=0
            while pos<len(data) and data[pos+4:pos+8]!=b"moov":
                length=int.from_bytes(data[pos:pos+4],"big")
                self.assertGreaterEqual(length,8)
                pos+=length
            self.assertLess(pos,len(data))
            filler=80*CHUNK
            head=data[:pos]+filler.to_bytes(4,"big")+b"free"
            tail=data[pos:]
            tail_start=pos+filler
            size=tail_start+len(tail)
            calls=[]
            async def chunks(fid,offset,limit):
                for index in range(offset,offset+limit):
                    start=index*CHUNK
                    stop=min(size,start+CHUNK)
                    block=bytearray(stop-start)
                    for base,part in ((0,head),(tail_start,tail)):
                        left,right=max(start,base),min(stop,base+len(part))
                        if left<right:
                            block[left-start:right-start]=part[left-base:right-base]
                    calls.append(index)
                    yield bytes(block)
            service=ai.AudioInfoService(NS(slots=asyncio.Semaphore(1),get_client=AsyncMock(return_value=NS(stream_media=chunks))))
            result=await service.inspect(path.name,"file","document",size)
            self.assertEqual(result["audio"][0]["language"],"Hindi")
            self.assertGreaterEqual(max(calls),80)
            self.assertLessEqual(len(calls),3)


class AudioRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def test_filename_fallback_does_not_claim_verified_tracks(self):
        message=ai.fallback_info("Sample_2022_HEVC_DDP5_1_Hindi.mkv")
        self.assertIn("Language tags: Hindi",message)
        self.assertIn("Dolby Digital Plus",message)
        self.assertIn("Channel tag: 5.1",message)
        self.assertIn("unverified",message)
        self.assertNotIn("Read from actual file metadata",message)
        self.assertIn("Language tags: Not specified",ai.filename_info("Unknown.mp4"))

    async def test_retries_validated_refreshed_id_for_gigabyte_file(self):
        header=b"\x1a\x45\xdf\xa3"+b"\x00"*(CHUNK-4)
        calls=[]
        async def chunks(fid,offset,limit):
            calls.append(fid)
            if fid!="refreshed":
                raise IOError("stale reference")
            yield header
        medium=NS(file_id="refreshed",file_unique_id="unique")
        client=NS(stream_media=chunks,get_messages=AsyncMock(return_value=NS(document=medium)))
        service=ai.AudioInfoService(NS(slots=asyncio.Semaphore(1),get_client=AsyncMock(return_value=client)))
        actual={"audio":[{"language":"Hindi","codec":"AAC","channels":2,"layout":"stereo"}],"subtitles":[]}
        with patch.object(ai,"probe",AsyncMock(return_value=actual)):
            result=await service.inspect("Sample.mkv","old","document",4_000_000_000,fresh_id="fresh",delivery_ref=(202,33,"unique"))
        self.assertEqual(result,actual)
        self.assertEqual(calls,["fresh","refreshed"])
        self.assertEqual(client.get_messages.await_args.args,(202,33))
        self.assertEqual(await ai.refreshed_file_id(client,(202,33,"different")),None)

