import asyncio
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image
from test_compat import bot
from media_stream import CHUNK
from quality_preview import PreviewService, PreviewError, input_options, failure_code


class TestPreviewRecovery(unittest.IsolatedAsyncioTestCase):
    def test_signature_overrides_mislabelled_container(self):
        self.assertEqual(input_options("clip.mp4","video",b"\x1a\x45\xdf\xa3")[1],"matroska")
        self.assertEqual(input_options("clip.mkv","document",b"\x00\x00\x00\x18ftyp")[1],"mov")

    async def test_fresh_reference_is_tried_first(self):
        data=b"\x1a\x45\xdf\xa3"+b"x"*80
        calls=[]
        async def chunks(fid,offset,limit):
            calls.append(fid)
            yield data
        client=NS(stream_media=chunks)
        service=PreviewService(NS(slots=asyncio.Semaphore(2),get_client=AsyncMock(return_value=client)))
        with patch("quality_preview.extract_frame",AsyncMock(return_value="frame")) as decode:
            result=await service.generate("example.mkv","original","document",len(data),fresh_id="fresh")
        self.assertEqual(result,"frame")
        self.assertEqual(calls,["fresh"])
        self.assertEqual(decode.await_args.args[-1],data)

    async def test_refreshed_mtproto_message_must_match(self):
        data=b"x"*50
        calls=[]
        async def chunks(fid,offset,limit):
            calls.append(fid)
            if fid=="new-mtproto": yield data
            else: raise OSError("unavailable")
        client=NS(stream_media=chunks,get_messages=AsyncMock(return_value=NS(document=NS(file_id="new-mtproto",file_unique_id="unique",file_size=len(data)))))
        service=PreviewService(NS(slots=asyncio.Semaphore(2),get_client=AsyncMock(return_value=client)))
        with patch("quality_preview.extract_frame",AsyncMock(return_value="frame")):
            result=await service.generate("example.mkv","original","document",len(data),delivery=(202,100,"unique"))
            self.assertEqual(result,"frame")
            self.assertEqual(calls,["original","new-mtproto"])
            with self.assertRaises(PreviewError) as exc:
                await service.generate("example.mkv","original","document",len(data),delivery=(202,100,"wrong"))
            self.assertEqual(exc.exception.code,"file_read")

    async def test_connection_failure_is_safe_and_specific(self):
        service=PreviewService(NS(slots=asyncio.Semaphore(2),get_client=AsyncMock(side_effect=RuntimeError("secret transport details"))))
        with self.assertRaises(PreviewError) as exc:
            await service.generate("example.mkv","original","document",80)
        self.assertEqual(failure_code(exc.exception),"mtproto_connect")
        self.assertNotIn("secret",str(exc.exception))

    async def test_decoder_failure_never_fetches_or_sends_thumbnail(self):
        image=io.BytesIO()
        Image.new("RGB",(32,32)).save(image,format="JPEG")
        data=image.getvalue()
        thumb=NS(file_id="thumbnail-id",file_size=len(data))
        media=NS(file_id="fresh",file_unique_id="unique",thumbnail=thumb,width=1920,height=1080)
        m=NS(message_id=45,reply_photo=AsyncMock(return_value=NS(chat_id=202,message_id=7)),reply_text=AsyncMock())
        u=NS(effective_user=NS(id=202),effective_message=m)
        svc=NS(generate=AsyncMock(side_effect=PreviewError("secret","file_read")),release=Mock())
        c=NS(bot_data={},bot=NS(get_file=AsyncMock(return_value=NS(file_size=len(data),download_as_bytearray=AsyncMock(return_value=bytearray(data))))))
        with patch.object(bot,"subscription_ok",AsyncMock(return_value=True)),patch.object(bot,"db_query",AsyncMock(side_effect=[[(True,False,False)],[("file",)],[(False,10)]])):
            await bot.quality_worker(u,c,42,("clip.mkv","file","video",100),svc,media)
        m.reply_photo.assert_not_awaited()
        c.bot.get_file.assert_not_awaited()
        self.assertIn("Real movie screenshot unavailable",m.reply_text.await_args.args[0])
        self.assertNotIn("secret",m.reply_text.await_args.args[0])
        self.assertIn("media data",c.bot_data["last_preview_status"])
        self.assertIn("file_read",c.bot_data["last_preview_diagnostic"])
        svc.release.assert_called_once()
