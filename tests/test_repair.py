import os
import sys
import time
import types
import unittest
from unittest.mock import AsyncMock, patch

from test_compat import bot
from history_index import history_worker

NS=types.SimpleNamespace


class TestSingleVerification(unittest.IsolatedAsyncioTestCase):
    async def test_admin_without_premium_must_verify(self):
        u=NS(effective_chat=NS(type="private"),effective_user=NS(id=bot.ADMIN),
             effective_message=NS(reply_text=AsyncMock(),reply_video=AsyncMock(),reply_document=AsyncMock(),reply_photo=AsyncMock()))
        with patch.object(bot,"sql",return_value=[("Authorized example","","file-id","document","free")]),patch.object(bot,"active",return_value=False),patch.object(bot,"subscription_ok",AsyncMock(return_value=True)),patch.object(bot,"verification_settings",return_value=(True,12)),patch.object(bot,"verified",return_value=False),patch.object(bot,"verification_link",AsyncMock()) as verify:
            self.assertIsNone(await bot.deliver_file(u,None,42))
            verify.assert_awaited_once_with(u,None,42)
            u.effective_message.reply_document.assert_not_awaited()

    def test_single_expiry_and_admin_policy(self):
        now=int(time.time())
        with patch.object(bot,"verification_settings",return_value=(True,12)),patch.object(bot,"sql",return_value=[]):
            self.assertEqual(bot.verification_policy(),(True,12,1,0,0))
            self.assertEqual(bot.next_verification(bot.ADMIN,now=now),1)
        with patch.object(bot,"verification_settings",return_value=(True,12)),patch.object(bot,"sql",return_value=[(now+12*3600,)]):
            self.assertEqual(bot.next_verification(bot.ADMIN,now=now),0)
        with patch.object(bot,"verification_settings",return_value=(True,12)),patch.object(bot,"sql",return_value=[(now-1,)]):
            self.assertEqual(bot.next_verification(bot.ADMIN,now=now),1)

    async def test_verification_status_shows_premium_bypass(self):
        u=NS(effective_chat=NS(type="private"),effective_user=NS(id=bot.ADMIN),effective_message=NS(reply_text=AsyncMock()))
        c=NS(bot_data={"verify_last_result":"Link created successfully"})
        with patch.object(bot,"verification_settings",return_value=(True,12)),patch.object(bot,"active",return_value=True),patch.object(bot,"sql",return_value=[]),patch.dict(os.environ,{"SOFTURL_API":"test-placeholder"}):
            await bot.show_verification_status(u,c)
        message=u.effective_message.reply_text.await_args.args[0]
        self.assertIn("Steps: 1",message)
        self.assertIn("ACTIVE (bypass)",message)
        self.assertNotIn("test-placeholder",message)


class TestNoKeysWizard(unittest.IsolatedAsyncioTestCase):
    async def test_index_starts_without_api_keys(self):
        m=NS(chat=NS(type="private"),reply_text=AsyncMock(),reply_to_message=None)
        u=NS(effective_user=NS(id=bot.ADMIN),effective_chat=m.chat,effective_message=m)
        c=NS(args=[],bot_data={},user_data={})
        with patch.dict(os.environ,{"API_ID":"","API_HASH":""}):
            self.assertEqual(bot.preferred_index_transport(),"botapi")
            await bot.index_command(u,c)
            self.assertEqual(c.user_data["index_wizard"]["stage"],"reference")
            with patch.object(bot,"sql",return_value=[]):
                await bot.index_confirm(m,c,NS(id=-10012345,title="Authorized sample"),1,5)
        self.assertIn("Temporary silent forwards",m.reply_text.await_args.args[0])
        self.assertEqual(c.user_data["index_wizard"]["transport"],"botapi")

    async def test_index_reply_enters_skip_without_keys(self):
        forwarded=NS(forward_origin=NS(chat=NS(type="channel",id=-10012345),message_id=5))
        m=NS(chat=NS(type="private"),reply_text=AsyncMock(),reply_to_message=forwarded)
        u=NS(effective_user=NS(id=bot.ADMIN),effective_chat=m.chat,effective_message=m)
        c=NS(args=[],bot_data={},user_data={})
        with patch.dict(os.environ,{"API_ID":"","API_HASH":""}),patch.object(bot,"authorized_index_channel",AsyncMock(return_value=NS(id=-10012345,title="Authorized sample"))):
            await bot.index_command(u,c)
        self.assertEqual(c.user_data["index_wizard"]["stage"],"skip")
        self.assertEqual(c.user_data["index_wizard"]["last"],5)


class TestBotApiIndex(unittest.IsolatedAsyncioTestCase):
    def modules(self):
        try:
            from telegram.error import BadRequest,Forbidden,RetryAfter
            return {},BadRequest,Forbidden,RetryAfter
        except ImportError:
            errors=types.ModuleType("telegram.error")
            errors.BadRequest=type("BadRequest",(Exception,),{})
            errors.Forbidden=type("Forbidden",(Exception,),{})
            errors.RetryAfter=type("RetryAfter",(Exception,),{})
            return {"telegram.error":errors},errors.BadRequest,errors.Forbidden,errors.RetryAfter

    async def test_bot_api_fallback_saves_and_cleans_private_forward(self):
        modules,BadRequest,Forbidden,RetryAfter=self.modules()
        job="botapi-test"
        media=NS(mime_type="video/mp4",file_name="example.mp4",file_id="test-file",file_unique_id="test-unique",file_size=100)
        forward=NS(message_id=55,video=media,caption="Authorized example")
        api=NS(forward_message=AsyncMock(side_effect=[forward,BadRequest("Message to forward not found"),BadRequest("Message can't be forwarded")]),delete_message=AsyncMock())
        c=NS(bot_data={"index_stop":False,"index_running":True,"index_job":job},bot=api)
        progress=NS(edit_text=AsyncMock())
        queries=[]
        def sql(q,args=()):
            queries.append((q,args))
            if q.startswith("INSERT INTO catalogue"):return [(1,)]
            if q.startswith("SELECT paused"):return [(False,)]
            return []
        # Mock the clock instead of real per-message delays.
        import history_index
        ticks=iter(range(10000))
        with patch.dict(sys.modules,modules),patch.dict(os.environ,{"API_ID":"","API_HASH":""}),patch.object(history_index.time,"monotonic",side_effect=lambda:next(ticks)),patch.object(history_index.asyncio,"sleep",AsyncMock()):
            await history_worker(c,1,3,sql,"-10012345","","free",bot.ADMIN,AsyncMock(),job,progress,"botapi")
        self.assertEqual(api.forward_message.await_count,3)
        self.assertEqual(api.forward_message.await_args_list[0].kwargs,dict(chat_id=bot.ADMIN,from_chat_id=-10012345,message_id=1,disable_notification=True))
        api.delete_message.assert_awaited_once_with(chat_id=bot.ADMIN,message_id=55)
        final=progress.edit_text.await_args.args[0]
        self.assertIn("INDEXING COMPLETE",final)
        self.assertIn("Bot API (no API keys)",final)
        self.assertIn("Files saved: 1",final)
        self.assertIn("Deleted / missing messages skipped: 1",final)
        self.assertIn("Unsupported media skipped: 1",final)
        self.assertTrue(any(args==(4,job) for q,args in queries if q.startswith("UPDATE index_checkpoint SET next_id")))
        self.assertFalse(c.bot_data["index_running"])

    async def test_denied_access_pauses_without_advancing(self):
        modules,BadRequest,Forbidden,RetryAfter=self.modules()
        job="denied"
        api=NS(forward_message=AsyncMock(side_effect=Forbidden("Forbidden")),delete_message=AsyncMock())
        c=NS(bot=api,bot_data={"index_running":True,"index_stop":False,"index_job":job})
        progress=NS(edit_text=AsyncMock())
        queries=[]
        def sql(q,args=()):
            queries.append((q,args))
            return [(True,)] if q.startswith("SELECT paused") else []
        with patch.dict(sys.modules,modules),patch.dict(os.environ,{"API_ID":"","API_HASH":""}):
            await history_worker(c,5,10,sql,"-10012345","","free",bot.ADMIN,AsyncMock(),job,progress,"botapi")
        self.assertFalse(any(q.startswith("UPDATE index_checkpoint SET next_id") for q,_ in queries))
        self.assertIn("INDEXING PAUSED",progress.edit_text.await_args.args[0])
        api.delete_message.assert_not_awaited()

