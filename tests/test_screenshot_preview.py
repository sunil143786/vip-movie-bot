import asyncio
import ast
import io
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch
from types import SimpleNamespace

from PIL import Image
import screenshot_preview as preview


class ScreenshotTests(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg not installed")
    async def test_actual_frames_local_and_mtproto_range(self):
        with tempfile.TemporaryDirectory() as folder:
            source=Path(folder)/"video.mp4"
            # Original test clip: changing source frames, no cover art.
            subprocess.run(["ffmpeg","-y","-v","error","-f","lavfi","-i",
                "testsrc2=size=320x180:rate=12:duration=5","-c:v","mpeg4","-threads","1",str(source)],check=True)
            data=source.read_bytes()
            fmt=preview.demuxer(source.name,"video",data[:16])
            self.assertEqual(fmt,"mov")
            jpeg,count,width,height=await preview.extract(source,fmt)
            self.assertEqual((count,width,height),(5,320,180))
            with Image.open(io.BytesIO(jpeg)) as im:
                self.assertEqual(im.format,"JPEG")
                self.assertNotEqual(im.crop((8,44,648,404)).tobytes(), im.crop((656,44,1296,404)).tobytes())
            # Fake Telegram transfers, using the real HTTP range and FFmpeg code.
            class Client:
                async def stream_media(self,fid,offset,limit):
                    for i in range(offset,offset+limit):
                        yield data[i*preview.CHUNK:(i+1)*preview.CHUNK]
            stream=SimpleNamespace(get_client=AsyncMock(return_value=Client()),slots=asyncio.Semaphore(2))
            old=preview.SMALL_FILE
            try:
                preview.SMALL_FILE=0
                jpeg,count,width,height=await preview.read_screenshots(None,stream,"fake",source.name,"video",len(data))
            finally:
                preview.SMALL_FILE=old
            self.assertEqual((count,width,height),(5,320,180))
            self.assertGreater(len(jpeg),1000)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg not installed")
    async def test_streamed_partial_kept_on_timeout(self):
        with tempfile.TemporaryDirectory() as folder:
            source=Path(folder)/"long.mp4"
            # Multiple MiB with sparse keyframes. Stall Telegram after four
            # chunks so FFmpeg cannot complete all five screenshots.
            subprocess.run(["ffmpeg","-y","-v","error","-f","lavfi","-i",
                "testsrc2=size=960x540:rate=15:duration=22","-c:v","mpeg4",
                "-g","75","-q:v","2","-threads","1","-movflags","+faststart",
                str(source)],check=True)
            data=source.read_bytes()
            self.assertGreater(len(data),4*preview.CHUNK)
            class SlowClient:
                def __init__(self):
                    self.requests=[]
                async def stream_media(self,fid,offset,limit):
                    self.requests.append((offset,limit))
                    for index in range(offset,offset+limit):
                        if index>=4:
                            await asyncio.sleep(30)
                        yield data[index*preview.CHUNK:(index+1)*preview.CHUNK]
            client=SlowClient()
            slots=asyncio.Semaphore(2)
            stream=SimpleNamespace(get_client=AsyncMock(return_value=client),slots=slots)
            with patch.object(preview,"SMALL_FILE",0), patch.object(preview,"SCAN_TIMEOUT",2):
                jpeg,count,width,height=await preview.read_screenshots(None,stream,"test",source.name,"video",len(data))
            self.assertGreaterEqual(count,1)
            self.assertLess(count,5)
            self.assertEqual((width,height),(960,540))
            self.assertTrue(any(limit>1 for _,limit in client.requests))
            self.assertEqual(slots._value,2)
            with Image.open(io.BytesIO(jpeg)) as im:
                self.assertEqual(im.format,"JPEG")
                im.verify()

    async def test_rejects_nonvideo_and_busy_requests(self):
        self.assertFalse(preview.candidate("x.pdf","document"))
        with self.assertRaises(preview.ScreenshotError):
            preview.demuxer("fake.mp4","video",b"#EXTM3U\n")
        with self.assertRaises(preview.ScreenshotError):
            await preview.read_screenshots(None,None,"fake","x.pdf","document",10)
        if shutil.which("ffmpeg"):
            jobs=preview.JobLimit()
            self.assertIsNone(jobs.reserve(1))
            self.assertIn("busy",jobs.reserve(2))
            jobs.release()
            self.assertIn("30 seconds",jobs.reserve(1))
            self.assertIsNone(jobs.reserve(2))

    async def test_nonpremium_never_starts_processing(self):
        tree=ast.parse(Path("bot.py").read_text())
        funcs=[n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name in
               ("screenshot_menu","screenshot_upload","screenshot_delivery")]
        no_access=AsyncMock(return_value=False)
        start=AsyncMock()
        ns={"support_private":lambda u:True,"premium_tool_access":no_access,"start_screenshot_job":start}
        exec(compile(ast.Module(body=funcs,type_ignores=[]),"bot.py","exec"),ns)
        update=SimpleNamespace(effective_message=Mock())
        ctx=SimpleNamespace(user_data={"screenshot_until":100})
        await ns["screenshot_menu"](update,ctx)
        await ns["screenshot_upload"](update,ctx)
        await ns["screenshot_delivery"](update,ctx,1)
        self.assertEqual(no_access.await_count,3)
        start.assert_not_awaited()
        self.assertNotIn("screenshot_until",ctx.user_data)

if __name__ == "__main__":
    unittest.main()
