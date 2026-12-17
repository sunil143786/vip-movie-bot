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
            if q.startswith("WITH checkpoint AS (SELECT"):return [(1,)]
            if q.startswith("SELECT paused"):return [(False,)]
            return []
        # Mock the clock instead of real per-message delays.
        import history_index
        ticks=iter(range(10000))
        with patch.dict(sys.modules,modules),patch.dict(os.environ,{"API_ID":"","API_HASH":""}),patch.object(history_index,"time",NS(monotonic=lambda:next(ticks),time=time.time)),patch.object(history_index.asyncio,"sleep",AsyncMock()):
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



class TestAccessReason(unittest.IsolatedAsyncioTestCase):
    def update(self):
        m=NS(reply_text=AsyncMock())
        u=NS(effective_chat=NS(type="private"),effective_user=NS(id=202),effective_message=m)
        c=NS(bot=NS(username="test_catalogue_bot"),bot_data={})
        return u,c,m

    async def test_premium_button_explains_bypass_without_home_keyboard(self):
        u,c,m=self.update()
        with patch.object(bot,"verification_policy",return_value=(True,12,1,0,0)),patch.object(bot,"active",return_value=True),patch.object(bot,"next_verification") as next_step:
            await bot.verification_link(u,c)
        next_step.assert_not_called()
        self.assertIn("Your Premium is active",m.reply_text.await_args.args[0])
        self.assertNotIn("reply_markup",m.reply_text.await_args.kwargs)

    async def test_off_message_is_distinct(self):
        u,c,m=self.update()
        with patch.object(bot,"verification_policy",return_value=(False,12,1,0,0)),patch.object(bot,"active",return_value=False):
            await bot.verification_link(u,c)
        self.assertIn("Verification is OFF",m.reply_text.await_args.args[0])
        self.assertNotIn("reply_markup",m.reply_text.await_args.kwargs)

    async def test_already_verified_shows_remaining_validity(self):
        u,c,m=self.update()
        with patch.object(bot,"verification_policy",return_value=(True,12,1,0,0)),patch.object(bot,"active",return_value=False),patch.object(bot,"sql",return_value=[(int(time.time())+3600,)]):
            await bot.verification_link(u,c)
        self.assertIn("Already verified",m.reply_text.await_args.args[0])
        self.assertIn("1h",m.reply_text.await_args.args[0])

    async def test_unverified_free_user_offered_all_access_options(self):
        u,c,m=self.update()
        response=NS(raise_for_status=lambda:None,json=lambda:{"status":"success","shortenedUrl":"https://softurl.in/test-link"})
        client=NS(get=AsyncMock(return_value=response))
        from unittest.mock import MagicMock
        factory=MagicMock()
        factory.return_value.__aenter__=AsyncMock(return_value=client)
        factory.return_value.__aexit__=AsyncMock(return_value=False)
        queries=[]
        def sql(q,args=()):
            queries.append((q,args))
            return []
        with patch.object(bot,"verification_policy",return_value=(True,12,1,0,0)),patch.object(bot,"active",return_value=False),patch.object(bot,"sql",side_effect=sql),patch.object(bot.httpx,"AsyncClient",factory),patch.dict(os.environ,{"SOFTURL_API":"test-placeholder"}):
            await bot.verification_link(u,c,42)
        text=m.reply_text.await_args.args[0]
        self.assertIn("One step",text)
        rows=m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertEqual(rows[0][0].url,"https://softurl.in/test-link")
        self.assertEqual(rows[2][0].callback_data,"plans")
        self.assertEqual(rows[3][0].callback_data,"extra:trial")
        self.assertIn("5 min",rows[3][0].text)
        self.assertTrue(any("INSERT INTO verification_tokens" in q and args[3:5]==(1,42) for q,args in queries))


    def test_trial_offered_in_all_verification_keyboards(self):
        for kwargs in ({}, {"movie_id":42}, {"batch_key":"example"}):
            with self.subTest(kwargs=kwargs):
                rows=bot.verification_buttons(**kwargs)
                self.assertEqual(rows[-1][0].callback_data,"extra:trial")
                self.assertEqual(rows[-1][0].text,"🎁 Free Trial • 5 min")

    async def test_verification_trial_button_opens_existing_claim_flow(self):
        u,c,m=self.update()
        m.chat=u.effective_chat
        u.callback_query=NS(data=bot.verification_buttons()[-1][0].callback_data,
                            message=m,answer=AsyncMock())
        with patch.object(bot,"db_query",AsyncMock(return_value=[(True,False,False,True)])):
            await bot.buttons(u,c)
        self.assertIn("5 minutes",m.reply_text.await_args.args[0])
        rows=m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertEqual(rows[0][0].callback_data,"extra:claim")

    async def test_verification_trial_button_respects_disabled_setting(self):
        u,c,m=self.update()
        m.chat=u.effective_chat
        u.callback_query=NS(data=bot.verification_buttons()[-1][0].callback_data,
                            message=m,answer=AsyncMock())
        with patch.object(bot,"db_query",AsyncMock(return_value=[(False,False,False,True)])):
            await bot.buttons(u,c)
        self.assertIn("currently unavailable",m.reply_text.await_args.args[0])
        rows=m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertFalse(any(b.callback_data=="extra:claim" for row in rows for b in row))
