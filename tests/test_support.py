import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from test_compat import bot


class TestSupport(unittest.IsolatedAsyncioTestCase):
    def update(self,uid=202,text="Need help"):
        chat=NS(type="private",id=uid)
        message=NS(chat=chat,reply_text=AsyncMock(),text=text)
        user=NS(effective_user=NS(id=uid),effective_chat=chat,effective_message=message)
        context=NS(user_data={},bot=NS(send_message=AsyncMock()),bot_data={})
        return user,context

    def test_start_menu_has_support_button(self):
        keys=bot.home("example_bot").inline_keyboard
        self.assertTrue(any(getattr(key,"callback_data",None)=="support" for row in keys for key in row))

    async def test_member_can_send_without_premium_or_verification(self):
        u,c=self.update()
        with patch.object(bot,"active",side_effect=AssertionError("Premium not required")),patch.object(bot,"db_query",AsyncMock(return_value=[(202,)])) as db,patch.object(bot,"listing",AsyncMock()) as listing:
            await bot.support_begin(u,c)
            self.assertIn("support_mode",c.user_data)
            await bot.text_search(u,c)
        c.bot.send_message.assert_awaited_once()
        call=c.bot.send_message.await_args
        self.assertEqual(call.args[0],bot.ADMIN)
        self.assertIn("Need help",call.args[1])
        self.assertIn("202",call.args[1])
        self.assertTrue(call.kwargs["protect_content"])
        self.assertEqual(call.kwargs["reply_markup"].inline_keyboard[0][0].callback_data,"adm:ops_ticketreply:202")
        self.assertNotIn("Need help",str(db.await_args))
        self.assertNotIn("support_mode",c.user_data)
        listing.assert_not_awaited()

    async def test_admin_taps_reply_and_member_receives_it(self):
        u,c=self.update(bot.ADMIN,"Here is the answer")
        with patch.object(bot,"db_query",AsyncMock(return_value=[(202,)])):
            await bot.support_reply_begin(u,c,"202")
            await bot.text_search(u,c)
        call=c.bot.send_message.await_args
        self.assertEqual(call.args[0],202)
        self.assertIn("Here is the answer",call.args[1])
        self.assertEqual(call.kwargs["reply_markup"].inline_keyboard[0][0].callback_data,"support")
        self.assertNotIn("support_mode",c.user_data)

    async def test_non_admin_cannot_open_or_forge_reply_mode(self):
        u,c=self.update()
        with patch.object(bot,"db_query",AsyncMock()) as query:
            await bot.support_reply_begin(u,c,"203")
            query.assert_not_awaited()
            self.assertNotIn("support_mode",c.user_data)
            c.user_data["support_mode"]={"target":203,"until":time.time()+60}
            self.assertTrue(await bot.support_text(u,c,"forged reply"))
        c.bot.send_message.assert_not_awaited()

    async def test_rate_limited_and_failed_send_not_claimed_sent(self):
        u,c=self.update()
        await bot.support_begin(u,c)
        with patch.object(bot,"db_query",AsyncMock(return_value=[])):
            await bot.text_search(u,c)
        c.bot.send_message.assert_not_awaited()
        self.assertIn("30 seconds",u.effective_message.reply_text.await_args.args[0])
        c.bot.send_message.side_effect=RuntimeError("API unavailable")
        with patch.object(bot,"db_query",AsyncMock(return_value=[(202,)])):
            await bot.text_search(u,c)
        self.assertIn("Could not reach support",u.effective_message.reply_text.await_args.args[0])
        self.assertIn("support_mode",c.user_data)

    async def test_expired_or_cancelled_session(self):
        u,c=self.update()
        await bot.support_begin(u,c)
        c.user_data["support_mode"]["until"]=time.time()-1
        with patch.object(bot,"db_query",AsyncMock()) as query:
            self.assertTrue(await bot.support_text(u,c,"private question"))
            query.assert_not_awaited()
        self.assertNotIn("support_mode",c.user_data)
        await bot.support_begin(u,c)
        await bot.support_cancel(u,c)
        self.assertFalse(await bot.support_text(u,c,"ordinary movie search"))
        await bot.support_begin(u,c)
        await bot.support_reset_on_command(u,c)
        self.assertNotIn("support_mode",c.user_data)

    async def test_group_cannot_enter_private_support(self):
        u,c=self.update()
        u.effective_chat.type="group"
        await bot.support_begin(u,c)
        self.assertNotIn("support_mode",c.user_data)

    async def test_support_mode_clears_other_text_tools(self):
        u,c=self.update()
        c.user_data.update(font_until=time.time()+60,voice_until=time.time()+60,ai_photo={})
        await bot.support_begin(u,c)
        self.assertEqual(set(c.user_data),{"support_mode"})
