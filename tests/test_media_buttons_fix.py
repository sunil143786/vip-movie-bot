import os
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from test_compat import bot
import media_stream

ENV={"API_ID":"100","API_HASH":"test-hash","WEBHOOK_URL":"https://example.invalid/telegram","WEBHOOK_SECRET":"secret","BOT_TOKEN":"test-token"}
FID="authorized-video-id"


def keydata(keys):
    return [getattr(b,"callback_data",None) for row in keys for b in row]


class TestVideoButtons(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_size_and_no_server_still_have_action_buttons(self):
        context=NS(bot_data={})
        with patch.object(bot,"db_query",AsyncMock()) as query:
            keys=await bot.file_action_keys(context,202,42,"example.mkv",FID,"video",None,False,True,10,True)
        self.assertEqual(keydata(keys),["browser:watch:42","browser:download:42","quality:42","plans"])
        query.assert_not_awaited()
        keys=await bot.file_action_keys(context,202,42,"example.mkv",FID,"video",None,False,True,10,False)
        self.assertNotIn("quality:42",keydata(keys))
        self.assertNotIn("home",keydata(keys))

    async def test_protected_does_not_offer_browser(self):
        keys=await bot.file_action_keys(NS(bot_data={}),202,42,"movie.mkv",FID,"video",500,True,True,10,True)
        self.assertEqual(keydata(keys),["quality:42","plans"])

    def test_webhook_endpoint_normalized(self):
        with patch.dict(os.environ,ENV):
            self.assertEqual(media_stream.browser_base(),"https://example.invalid")
            self.assertTrue(media_stream.configured())
        with patch.dict(os.environ,{**ENV,"API_HASH":""}):
            self.assertIn("API_HASH",media_stream.configuration_issue())
            self.assertFalse(media_stream.configured())

    def test_bare_koyeb_domain_normalizes_without_exposing_paths(self):
        with patch.dict(os.environ,{**ENV,"WEBHOOK_URL":"example-service-123.koyeb.app/"}):
            self.assertTrue(media_stream.configured())
            self.assertEqual(media_stream.browser_base(),"https://example-service-123.koyeb.app")
        for raw in ("example.invalid/","example.koyeb.app/private-path","example.koyeb.app?token=bad","http://example.koyeb.app"):
            with patch.dict(os.environ,{**ENV,"WEBHOOK_URL":raw}):
                self.assertIsNone(media_stream.browser_base())

    async def test_delivery_updates_size_and_refreshes_direct_urls(self):
        sent=NS(chat_id=202,message_id=4,video=NS(file_size=3_000_000_000),edit_reply_markup=AsyncMock())
        m=NS(reply_text=AsyncMock(),reply_video=AsyncMock(return_value=sent),reply_document=AsyncMock(),reply_photo=AsyncMock())
        u=NS(effective_chat=NS(type="private"),effective_user=NS(id=202),effective_message=m)
        c=NS(bot_data={"stream_server":True})
        async def sql(q,args=()):
            if q.startswith("SELECT name,description"): return [("sample.mkv","",FID,"video","free",None)]
            if q.startswith("SELECT enabled,minutes"): return [(True,10)]
            if q.startswith("SELECT protect"): return [(False,)]
            if q.startswith("UPDATE catalogue SET file_size"): return [(3_000_000_000,)]
            if q.startswith("INSERT INTO stream_grants"): return [("created",)]
            return []
        with patch.dict(os.environ,ENV),patch.object(bot,"db_query",AsyncMock(side_effect=sql)) as db,patch.object(bot,"active",return_value=True),patch.object(bot,"subscription_ok",AsyncMock(return_value=True)):
            self.assertTrue(await bot.deliver_file(u,c,42))
        initial=m.reply_video.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertIn("quality:42",keydata(initial))
        self.assertNotIn("home",keydata(initial))
        refreshed=sent.edit_reply_markup.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertTrue(refreshed[0][0].url.startswith("https://example.invalid/watch/"))
        self.assertTrue(refreshed[0][1].url.startswith("https://example.invalid/download/"))
        self.assertTrue(any(call.args[1]==(3_000_000_000,42,FID) for call in db.await_args_list if call.args[0].startswith("UPDATE catalogue SET file_size")))

    async def test_forged_metadata_rejected(self):
        u=NS(effective_message=NS(video=NS(file_id="different",file_unique_id="other",file_size=999)))
        with patch.object(bot,"db_query",AsyncMock()) as db:
            self.assertIsNone(await bot.recover_callback_size(u,42,("movie.mkv",FID,"video",None,"unique")))
            db.assert_not_awaited()

    async def test_missing_keys_has_admin_diagnostic(self):
        m=NS(reply_text=AsyncMock())
        u=NS(effective_chat=NS(type="private"),effective_user=NS(id=bot.ADMIN),effective_message=m)
        c=NS(bot_data={})
        with patch.dict(os.environ,{**ENV,"API_HASH":""}),patch.object(bot,"active",return_value=True),patch.object(bot,"subscription_ok",AsyncMock(return_value=True)),patch.object(bot,"db_query",AsyncMock(side_effect=[[("sample.mkv",FID,"video",100,None)],[(False,)]])):
            await bot.browser_request(u,c,42,"watch")
        self.assertIn("API_HASH",m.reply_text.await_args.args[0])

    async def test_browser_callback_checks_verification_before_link(self):
        m=NS(reply_text=AsyncMock())
        u=NS(effective_chat=NS(type="private"),effective_user=NS(id=202),effective_message=m)
        c=NS(bot_data={})
        with patch.object(bot,"active",return_value=False),patch.object(bot,"verification_settings",return_value=(True,12)),patch.object(bot,"verified",return_value=False),patch.object(bot,"subscription_ok",AsyncMock(return_value=True)),patch.object(bot,"verification_link",AsyncMock()) as verify,patch.object(bot,"db_query",AsyncMock()) as db:
            await bot.browser_request(u,c,42,"download")
        verify.assert_awaited_once()
        db.assert_not_awaited()

    async def test_previous_receipt_review_without_qr(self):
        m=NS(reply_text=AsyncMock())
        u=NS(effective_chat=NS(type="private"),effective_message=m)
        with patch.object(bot,"LOG_CHANNEL","-100123"),patch.dict(os.environ,{"BHARATPE_QR_FILE_ID":""}),patch.object(bot,"sql",return_value=[("month",29,30)]):
            await bot.previous_payment_help(u,NS())
        self.assertIn("not a new purchase",m.reply_text.await_args.args[0])
        self.assertIn("plans",keydata(m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard))
