import asyncio
import io
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image
from test_compat import bot
from media_stream import CHUNK
from quality_preview import Preview, PreviewService, PreviewError


class TestPremiumQuality(unittest.IsolatedAsyncioTestCase):
    def update(self,uid=202):
        message=NS(reply_text=AsyncMock(),reply_photo=AsyncMock(return_value=NS(chat_id=uid,message_id=71)))
        return NS(effective_chat=NS(type="private"),effective_user=NS(id=uid),effective_message=message)

    def test_button_only_for_premium_and_supported_video(self):
        context=NS(bot_data={"preview_service":NS(available=True)})
        row=bot.quality_button(context,True,42,"video.mkv","document",300)
        self.assertEqual(row[0].callback_data,"quality:42")
        self.assertEqual(bot.quality_button(context,False,42,"video.mkv","document",300),[])
        self.assertEqual(bot.quality_button(context,True,42,"photo.jpg","photo",300),[])
        self.assertEqual(bot.quality_button(context,True,42,"video.mp4","video",None)[0].callback_data,"quality:42")
        self.assertEqual(bot.quality_button(NS(bot_data={}),True,42,"video.mp4","video",300)[0].callback_data,"quality:42")

    async def test_forged_or_old_button_denied_for_nonpremium(self):
        user=self.update()
        svc=NS(reserve=Mock())
        ctx=NS(bot_data={"preview_service":svc})
        with patch.object(bot,"active",return_value=False),patch.object(bot,"subscription_ok",AsyncMock()) as sub:
            await bot.quality_request(user,ctx,42)
        self.assertIn("Premium",user.effective_message.reply_text.await_args.args[0])
        sub.assert_not_awaited()
        svc.reserve.assert_not_called()

    async def test_premium_request_starts_background_job(self):
        user=self.update()
        svc=NS(reserve=Mock(return_value=None),release=Mock())
        task=Mock(side_effect=lambda coroutine,**kw:coroutine.close())
        ctx=NS(bot_data={"preview_service":svc},application=NS(create_task=task))
        with patch.object(bot,"active",return_value=True),patch.object(bot,"subscription_ok",AsyncMock(return_value=True)),patch.object(bot,"db_query",AsyncMock(return_value=[("example.mp4","file","video",100)])):
            await bot.quality_request(user,ctx,42)
        svc.reserve.assert_called_once_with(202)
        task.assert_called_once()

    async def test_worker_rechecks_membership_before_photo(self):
        user=self.update()
        ctx=NS(bot_data={})
        svc=NS(generate=AsyncMock(return_value=Preview(b"image",1920,1080,"h264",65)),release=Mock())
        with patch.object(bot,"db_query",AsyncMock(side_effect=[[(False,False,False)],[("file",)]])),patch.object(bot,"subscription_ok",AsyncMock()) as sub:
            await bot.quality_worker(user,ctx,42,("example.mp4","file","video",100),svc)
        user.effective_message.reply_photo.assert_not_awaited()
        sub.assert_not_awaited()
        svc.release.assert_called_once()

    async def test_worker_sends_protected_frame(self):
        user=self.update()
        ctx=NS(bot_data={})
        svc=NS(generate=AsyncMock(return_value=Preview(b"image",1920,1080,"h264",65)),release=Mock())
        query=AsyncMock(side_effect=[[(True,False,False)],[("file",)],[(True,10)],[]])
        with patch.object(bot,"db_query",query),patch.object(bot,"subscription_ok",AsyncMock(return_value=True)):
            await bot.quality_worker(user,ctx,42,("example.mp4","file","video",100),svc)
        kwargs=user.effective_message.reply_photo.await_args.kwargs
        self.assertTrue(kwargs["protect_content"])
        self.assertIn("1920 × 1080",kwargs["caption"])
        self.assertIn("H264",kwargs["caption"])
        self.assertIn("00:01:05",kwargs["caption"])
        self.assertEqual(kwargs["photo"].getvalue(),b"image")
        svc.release.assert_called_once()

    async def test_worker_releases_when_decoder_fails(self):
        user=self.update()
        svc=NS(generate=AsyncMock(side_effect=PreviewError("unavailable")),release=Mock())
        await bot.quality_worker(user,NS(bot_data={}),42,("example.mp4","file","video",100),svc)
        user.effective_message.reply_photo.assert_not_awaited()
        svc.release.assert_called_once()


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"FFmpeg tools unavailable")
class TestRealVideoFrames(unittest.IsolatedAsyncioTestCase):
    async def test_generated_mp4_and_mkv_frame(self):
        with tempfile.TemporaryDirectory() as folder:
            for extension in ("mp4","mkv"):
                path=Path(folder)/("test."+extension)
                subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","testsrc2=size=320x180:rate=10","-t","6","-c:v","libx264","-threads","1",str(path)],check=True)
                source=path.read_bytes()
                async def chunks(file_id,offset,limit):
                    for index in range(offset,offset+limit):
                        yield source[index*CHUNK:(index+1)*CHUNK]
                svc=PreviewService(NS(slots=asyncio.Semaphore(2),get_client=AsyncMock(return_value=NS(stream_media=chunks))))
                self.assertIsNone(svc.reserve(202))
                self.assertIn("Another",svc.reserve(303))
                try:
                    result=await svc.generate(path.name,"test-file","document",len(source))
                finally:
                    svc.release()
                self.assertEqual((result.width,result.height,result.codec),(320,180,"h264"))
                self.assertGreater(result.timestamp,1)
                with patch.object(svc,"_generate",AsyncMock()) as decode:
                    self.assertIs(await svc.generate(path.name,"test-file","document",len(source)),result)
                    decode.assert_not_awaited()
                with Image.open(io.BytesIO(result.image)) as picture:
                    self.assertEqual(picture.format,"JPEG")
                    self.assertEqual(picture.size,(320,180))
                self.assertIn("8 seconds",svc.reserve(202))
                self.assertIsNone(svc.reserve(303))
                svc.release()


    async def test_multichunk_movie_scene_and_late_moov(self):
        # Genuine MP4 and MKV with enough bytes to force range reads.
        # Color changes prove the scene is taken after the opening frame.
        with tempfile.TemporaryDirectory() as folder:
            for suffix in ("mp4","mkv"):
                path=Path(folder)/("movie."+suffix)
                subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","color=red:size=640x360:rate=15:d=3",
                    "-f","lavfi","-i","testsrc2=size=640x360:rate=15:d=15",
                    "-filter_complex","[0:v][1:v]concat=n=2:v=1:a=0","-c:v","libx264","-crf","12",
                    "-g","30","-threads","2",str(path)],check=True)
                source=path.read_bytes()
                self.assertGreater(len(source),CHUNK)
                calls=[]
                async def chunks(file_id,offset,limit):
                    for index in range(offset,offset+limit):
                        calls.append(index)
                        await asyncio.sleep(0.005)
                        yield source[index*CHUNK:(index+1)*CHUNK]
                svc=PreviewService(NS(slots=asyncio.Semaphore(1),get_client=AsyncMock(return_value=NS(stream_media=chunks))))
                result=await svc.generate(path.name,"test-file","document",len(source))
                self.assertGreater(result.timestamp,3)
                if suffix=="mkv":
                    self.assertEqual(svc.last_stage,"sequential_decode")
                    self.assertGreaterEqual(result.timestamp,12)
                else:
                    self.assertEqual(svc.last_stage,"range_decode")
                self.assertEqual(calls.count(0),1)
                with Image.open(io.BytesIO(result.image)) as pic:
                    colors=pic.convert("RGB").getcolors(maxcolors=640*360)
                    self.assertGreater(len(colors),100)
                before=list(calls)
                self.assertEqual(await svc.generate(path.name,"test-file","document",len(source)),result)
                self.assertEqual(calls,before)


    async def test_large_virtual_mp4_skips_unneeded_media_ranges(self):
        # A valid MP4 with a large free atom before the trailing moov atom.
        # Offsets in the original mdat remain unchanged.
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"late-index.mp4"
            subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","testsrc2=size=320x180:rate=10",
                "-t","8","-c:v","libx264","-threads","1",str(path)],check=True)
            original=path.read_bytes()
            i=0
            while i<len(original):
                length=int.from_bytes(original[i:i+4],"big")
                if original[i+4:i+8]==b"moov":
                    break
                self.assertGreaterEqual(length,8)
                i+=length
            self.assertLess(i,len(original))
            filler=80*CHUNK
            prefix=original[:i]+filler.to_bytes(4,"big")+b"free"
            suffix=original[i:]
            suffix_at=i+filler
            size=suffix_at+len(suffix)
            calls=[]
            async def chunks(file_id,offset,limit):
                for index in range(offset,offset+limit):
                    start=index*CHUNK
                    stop=min(size,start+CHUNK)
                    data=bytearray(stop-start)
                    for base,part in ((0,prefix),(suffix_at,suffix)):
                        left,right=max(start,base),min(stop,base+len(part))
                        if left<right:
                            data[left-start:right-start]=part[left-base:right-base]
                    calls.append(index)
                    yield bytes(data)
            svc=PreviewService(NS(slots=asyncio.Semaphore(1),get_client=AsyncMock(return_value=NS(stream_media=chunks))))
            result=await svc.generate(path.name,"test-file","document",size)
            self.assertEqual(result.width,320)
            self.assertGreaterEqual(max(calls),80)
            self.assertLess(len(calls),16)

    async def test_hevc_mkv_screenshot_uses_single_sequential_download(self):
        encoders=subprocess.run(["ffmpeg","-hide_banner","-encoders"],capture_output=True,text=True,check=True).stdout
        if "libx265" not in encoders:
            self.skipTest("HEVC encoder unavailable")
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"hevc.mkv"
            subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","testsrc2=size=640x360:rate=15",
                "-t","22","-c:v","libx265","-preset","ultrafast","-crf","12",
                "-x265-params","pools=1:frame-threads=1:keyint=30:log-level=error",
                str(path)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            source=path.read_bytes()
            self.assertGreater(len(source),CHUNK)
            calls=[]
            async def chunks(file_id,offset,limit):
                calls.append((offset,limit))
                for index in range(offset,offset+limit):
                    await asyncio.sleep(.025)
                    yield source[index*CHUNK:(index+1)*CHUNK]
            svc=PreviewService(NS(slots=asyncio.Semaphore(1),get_client=AsyncMock(return_value=NS(stream_media=chunks))))
            result=await svc.generate(path.name,"hevc-id","document",len(source))
            self.assertEqual(result.codec,"hevc")
            self.assertEqual((result.width,result.height),(640,360))
            self.assertGreaterEqual(result.timestamp,12)
            self.assertEqual(svc.last_stage,"sequential_decode")
            self.assertEqual(len(calls),2)
            self.assertEqual(calls[0],(0,1))
            self.assertEqual(calls[1][0],1)
            self.assertLessEqual(svc.last_read_bytes,len(source))
