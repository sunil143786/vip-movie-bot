import os
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from test_compat import bot


class PaymentClubTests(unittest.IsolatedAsyncioTestCase):
    def update(self, uid=None, chat="private"):
        m=NS(chat=NS(type=chat), reply_text=AsyncMock(), reply_photo=AsyncMock())
        u=NS(effective_user=NS(id=bot.ADMIN if uid is None else uid), effective_chat=m.chat, effective_message=m)
        return u, NS(user_data={},bot_data={}), m

    async def test_colorful_plans_with_saved_amounts_no_public_qr(self):
        u,c,m=self.update(bot.ADMIN+1)
        with patch.dict(os.environ,{"BHARATPE_QR_FILE_ID":"example_file_id","BHARATPE_CHECKOUT":"off"}),patch.object(bot,"LOG_CHANNEL","-100123"),patch.object(bot.price_settings,"stars_plans",AsyncMock(return_value={"week":(17,7),"month":(99,30)})) as plans:
            await bot.plans_command(u,c)
            plans.assert_not_awaited()
        keys=[b for r in m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard for b in r]
        self.assertEqual([b.callback_data for b in keys[:2]],["oldpayment","starplans"])
        self.assertFalse(any(b.callback_data.startswith("payplan:") for b in keys))
        self.assertTrue({"oldpayment","payhelp","vf:vip","vf:coupon","vf:redeem"}.issubset({b.callback_data for b in keys}))
        self.assertNotIn("vf:gift",{b.callback_data for b in keys})
        m.reply_photo.assert_not_awaited()
        self.assertNotIn("example_file_id",m.reply_text.await_args.args[0])

    async def test_stars_submenu_callback_shows_all_saved_plans_and_back(self):
        u,c,m=self.update(bot.ADMIN+1)
        u.callback_query=NS(data="starplans",message=m,answer=AsyncMock())
        plans={"week":(17,7),"month":(99,30),"2month":(60,60),"quarter":(80,90),"6month":(150,180),"year":(300,365)}
        with patch.object(bot.price_settings,"stars_plans",AsyncMock(return_value=plans)):
            await bot.buttons(u,c)
        keys=[b for row in m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard for b in row]
        self.assertEqual([b.callback_data for b in keys if b.callback_data.startswith("payplan:")],["payplan:"+key for key in plans])
        self.assertTrue(any(b.callback_data=="payplan:month" and "99" in b.text and b.style=="success" for b in keys))
        self.assertEqual(keys[-1].callback_data,"plans")

    async def test_stars_submenu_empty_and_group(self):
        u,c,m=self.update(bot.ADMIN+1)
        with patch.object(bot.price_settings,"stars_plans",AsyncMock(return_value={})):
            await bot.star_plans_command(u,c)
        self.assertIn("Plans are currently unavailable",m.reply_text.await_args.args[0])
        group,c,m=self.update(bot.ADMIN+1,"supergroup")
        with patch.object(bot.price_settings,"stars_plans",AsyncMock()) as plans:
            await bot.star_plans_command(group,c)
            plans.assert_not_awaited()
        self.assertIn("private bot",m.reply_text.await_args.args[0])

    async def test_no_log_or_qr_shows_only_stars_as_payment_method(self):
        u,c,m=self.update(bot.ADMIN+1)
        with patch.dict(os.environ,{"BHARATPE_QR_FILE_ID":"example_file_id","BHARATPE_CHECKOUT":"on"}),patch.object(bot,"LOG_CHANNEL",""):
            await bot.plans_command(u,c)
        keys=[b.callback_data for row in m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard for b in row]
        self.assertEqual(keys[0],"starplans")
        self.assertNotIn("bharatpe",keys)
        self.assertNotIn("oldpayment",keys)

    async def test_private_admin_qr_check(self):
        u,c,m=self.update()
        with patch.dict(os.environ,{"BHARATPE_QR_FILE_ID":"example_file_id"}):
            await bot.payment_qr_check(u,c)
        m.reply_photo.assert_awaited_once()
        self.assertEqual(m.reply_photo.await_args.kwargs["photo"],"example_file_id")
        self.assertTrue(m.reply_photo.await_args.kwargs["protect_content"])
        self.assertIn("not for new VIP",m.reply_photo.await_args.kwargs["caption"])

    async def test_no_qr_for_member_or_group(self):
        for uid,chat in ((bot.ADMIN+1,"private"),(bot.ADMIN,"supergroup")):
            u,c,m=self.update(uid,chat)
            with patch.dict(os.environ,{"BHARATPE_QR_FILE_ID":"example_file_id"}):
                await bot.payment_qr_check(u,c)
            m.reply_photo.assert_not_awaited()
            m.reply_text.assert_not_awaited()

    async def test_qr_missing_malformed_and_delivery_failure(self):
        for value, phrase in (("","NOT CONFIGURED"),("https://example.org/test","invalid file ID"),("some_file_id","could not be displayed")):
            u,c,m=self.update()
            m.reply_photo.side_effect=RuntimeError()
            with patch.dict(os.environ,{"BHARATPE_QR_FILE_ID":value}):
                await bot.payment_qr_check(u,c)
            self.assertIn(phrase,m.reply_text.await_args.args[0])
            if value!="some_file_id":
                m.reply_photo.assert_not_awaited()

    async def test_payment_help_and_legacy_receipt_links(self):
        u,c,m=self.update(bot.ADMIN+1)
        with patch.object(bot,"LOG_CHANNEL","-100123"):
            await bot.payment_help(u,c)
        self.assertIn("Telegram Stars",m.reply_text.await_args.args[0])
        self.assertIn("Never share an OTP",m.reply_text.await_args.args[0])
        keys=m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertTrue({"plans","vf:vip","support","oldpayment"}.issubset({b.callback_data for row in keys for b in row}))

    async def test_opt_in_shows_both_payment_methods(self):
        u,c,m=self.update(bot.ADMIN+1)
        with patch.dict(os.environ,{"BHARATPE_QR_FILE_ID":"example_file_id","BHARATPE_CHECKOUT":"on"}),patch.object(bot,"LOG_CHANNEL","-100123"),patch.object(bot.price_settings,"stars_plans",AsyncMock(return_value={"month":(99,30)})):
            await bot.plans_command(u,c)
        keys=m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertEqual([b.callback_data for b in keys[0]],["bharatpe"])
        self.assertEqual([b.callback_data for b in keys[1]],["starplans"])
        self.assertFalse(any(b.callback_data.startswith("payplan:") for row in keys for b in row))

    async def test_qr_enabled_legacy_menu_has_no_duplicate_plan_rows(self):
        u,c,m=self.update(bot.ADMIN+1)
        with patch.dict(os.environ,{"BHARATPE_QR_FILE_ID":"example_file_id","BHARATPE_CHECKOUT":"on"}),patch.object(bot,"LOG_CHANNEL","-100123"),patch.object(bot,"sql") as sql:
            await bot.previous_payment_help(u,c)
        sql.assert_not_called()
        keys=m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertEqual([key.callback_data for row in keys for key in row],["bharatpe","support","plans"])
        self.assertIn("actual 12-digit UTR",m.reply_text.await_args.args[0])

    async def test_qr_plan_selection_remains_available(self):
        u,c,m=self.update(bot.ADMIN+1)
        with patch.dict(os.environ,{"BHARATPE_QR_FILE_ID":"example_file_id","BHARATPE_CHECKOUT":"on"}),patch.object(bot,"LOG_CHANNEL","-100123"),patch.object(bot,"db_query",AsyncMock(return_value=[("month",49,30)])):
            await bot.bharatpe_plans(u,c)
        keys=m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertIn("bharatplan:month",[key.callback_data for row in keys for key in row])
        self.assertIn("starplans",[key.callback_data for row in keys for key in row])
        self.assertEqual(keys[-1][0].callback_data,"plans")

    async def test_qr_requires_configuration_and_private_chat(self):
        for enabled,log,chat in (("off","-100123","private"),("on","","private"),("on","-100123","group")):
            u,c,m=self.update(bot.ADMIN+1,chat)
            with patch.dict(os.environ,{"BHARATPE_QR_FILE_ID":"example_file_id","BHARATPE_CHECKOUT":enabled}),patch.object(bot,"LOG_CHANNEL",log),patch.object(bot,"db_query",AsyncMock()) as db:
                await bot.bharatpe_checkout(u,c,"month")
                db.assert_not_awaited()
            m.reply_photo.assert_not_awaited()

    async def test_qr_saves_quote_before_photo(self):
        u,c,m=self.update(bot.ADMIN+1)
        with patch.dict(os.environ,{"BHARATPE_QR_FILE_ID":"example_file_id","BHARATPE_CHECKOUT":"on"}),patch.object(bot,"LOG_CHANNEL","-100123"),patch.object(bot,"db_query",AsyncMock(side_effect=[[(99,30)],[]])) as db:
            await bot.bharatpe_checkout(u,c,"month")
        self.assertEqual(db.await_args.args[1],(bot.ADMIN+1,"month",99,30))
        self.assertIn("quoted_price",db.await_args.args[0])
        self.assertIn("₹99",m.reply_photo.await_args.kwargs["caption"])
        self.assertIn("not automatic",m.reply_photo.await_args.kwargs["caption"])

    async def test_utr_pending_and_original_amount_used_on_retry(self):
        u,c,m=self.update(bot.ADMIN+1)
        c.args=["123456789012"]
        c.bot=NS(send_message=AsyncMock())
        with patch.object(bot,"LOG_CHANNEL","-100123"),patch.object(bot,"sql",side_effect=[[("month",99,30)],[],[(15,89,30)],[]]) as db:
            await bot.submit_utr(u,c)
        self.assertIn("₹89",c.bot.send_message.await_args.args[1])
        self.assertIn("Awaiting admin verification",m.reply_text.await_args.args[0])
        self.assertTrue(all("INSERT INTO members" not in call.args[0] for call in db.call_args_list))

    async def test_admin_gate_and_approval_atomic(self):
        u,c,m=self.update(bot.ADMIN+1)
        m.chat_id=-100123
        u.callback_query=NS(data="payreview:yes:15",message=m,answer=AsyncMock(),edit_message_reply_markup=AsyncMock())
        c.bot=NS(send_message=AsyncMock())
        with patch.object(bot,"LOG_CHANNEL","-100123"),patch.object(bot,"sql") as sql:
            await bot.buttons(u,c)
            sql.assert_not_called()
        u.effective_user.id=bot.ADMIN
        with patch.object(bot,"LOG_CHANNEL","-100123"),patch.object(bot,"sql",return_value=[(202,1797472800,30,'month',89)]) as sql:
            await bot.buttons(u,c)
        self.assertIn("status='pending'",sql.call_args.args[0])
        self.assertIn("INSERT INTO members",sql.call_args.args[0])
        self.assertEqual(c.bot.send_message.await_args.args[0],202)
