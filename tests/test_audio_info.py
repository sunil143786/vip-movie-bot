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
    async def test_audio_button_visible_to_all_but_locked_for_free(self):
        for vip in (True,False):
            keys=await bot.file_action_keys(NS(bot_data={}),202,42,"movie.mkv","file","document",100,False,True,10,vip)
            button=next(b for row in keys for b in row if getattr(b,"callback_data",None)=="audioinfo:42")
            self.assertEqual("🔒" in button.text,not vip)

    async def test_nonpremium_cannot_use_forged_callback(self):
        m=NS(reply_text=AsyncMock())
        u=NS(effective_user=NS(id=202),effective_chat=NS(type="private"),effective_message=m)
        with patch.object(bot,"active",return_value=False),patch.object(bot,"db_query",AsyncMock()) as db:
            await bot.audio_info_request(u,NS(bot_data={}),42)
        db.assert_not_awaited()
        self.assertIn("Premium",m.reply_text.await_args.args[0])

    async def test_worker_rechecks_premium_before_sending(self):
        m=NS(reply_text=AsyncMock())
        u=NS(effective_user=NS(id=202),effective_message=m)
        svc=NS(busy=True,inspect=AsyncMock(return_value={"audio":[],"subtitles":[]}))
        with patch.object(bot,"db_query",AsyncMock(side_effect=[[(False,False,False)],[("file",)]])):
            await bot.audio_info_worker(u,NS(),42,("movie.mkv","file","document",20),svc,NS(file_id="file"))
        self.assertIn("cancelled",m.reply_text.await_args.args[0])
        self.assertFalse(svc.busy)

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

    async def test_worker_edits_status_after_failure(self):
        m=NS(reply_text=AsyncMock(),message_id=33)
        status=NS(edit_text=AsyncMock())
        u=NS(effective_user=NS(id=202),effective_message=m)
        service=NS(busy=True,inspect=AsyncMock(side_effect=TimeoutError))
        with patch.object(bot,"db_query",AsyncMock(side_effect=[[(True,False,False)],[("file",)]])),patch.object(bot,"subscription_ok",AsyncMock(return_value=True)):
            await bot.audio_info_worker(u,NS(),42,("Sample.Hindi.mkv","file","document",20),service,NS(file_id="fresh",file_unique_id="unique"),status)
        status.edit_text.assert_awaited_once()
        self.assertIn("unverified",status.edit_text.await_args.args[0])
        self.assertEqual(service.inspect.await_args.kwargs["delivery_ref"],(202,33,"unique"))
        m.reply_text.assert_not_awaited()
        self.assertFalse(service.busy)

    async def test_worker_never_outputs_fallback_after_access_revocation(self):
        m=NS(reply_text=AsyncMock(),message_id=33)
        status=NS(edit_text=AsyncMock())
        u=NS(effective_user=NS(id=202),effective_message=m)
        service=NS(busy=True,inspect=AsyncMock(side_effect=TimeoutError))
        with patch.object(bot,"db_query",AsyncMock(side_effect=[[(False,False,False)],[("file",)]])):
            await bot.audio_info_worker(u,NS(),42,("Sample.Hindi.mkv","file","document",20),service,NS(file_id="fresh"),status)
        self.assertEqual(status.edit_text.await_args.args[0],"Audio Info cancelled: access changed.")
        self.assertFalse(service.busy)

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

    async def test_request_uses_delivered_size_and_immediate_status(self):
        status=NS(edit_text=AsyncMock())
        m=NS(reply_text=AsyncMock(return_value=status),document=NS(file_id="fresh",file_unique_id="unique",file_size=4_000_000_000))
        u=NS(effective_chat=NS(type="private"),effective_user=NS(id=202),effective_message=m)
        service=NS(available=True,busy=False,cached=lambda *_:None)
        captured=[]
        def create_task(coro,**kwargs):
            captured.append(coro)
        ctx=NS(bot_data={"audio_info_service":service},application=NS(create_task=create_task))
        with patch.object(bot,"active",return_value=True),patch.object(bot,"subscription_ok",AsyncMock(return_value=True)),patch.object(bot,"db_query",AsyncMock(return_value=[("Sample.Hindi.mkv","old","document",1,"unique")])),patch.object(bot,"audio_info_worker",AsyncMock()) as worker:
            await bot.audio_info_request(u,ctx,42)
            self.assertEqual(worker.call_args.args[3][3],4_000_000_000)
            self.assertIn("Checking actual",m.reply_text.await_args.args[0])
            self.assertIn("Filename tags (unverified)",m.reply_text.await_args.args[0])
            for coro in captured:
                coro.close()
