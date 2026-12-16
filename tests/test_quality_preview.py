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

    async def test_worker_sends_protected_frame_and_schedules_deletion(self):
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
        self.assertIn("INSERT INTO pending_deletes",query.await_args.args[0])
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
                with Image.open(io.BytesIO(result.image)) as picture:
                    self.assertEqual(picture.format,"JPEG")
                    self.assertEqual(picture.size,(320,180))
                self.assertIn("30 seconds",svc.reserve(202))
                self.assertIsNone(svc.reserve(303))
                svc.release()
