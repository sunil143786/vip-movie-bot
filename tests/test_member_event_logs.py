import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from test_compat import bot


class MemberLogTests(unittest.IsolatedAsyncioTestCase):
    def context(self, args=None):
        user=NS(id=202,full_name="Sample Member",username="sample_member",language_code="hi",first_name="Sample")
        chat=NS(type="private",id=202)
        m=NS(chat=chat,text="/start",reply_text=AsyncMock())
        u=NS(effective_user=user,effective_chat=chat,effective_message=m,message=m)
        c=NS(args=args or [],user_data={},bot_data={},bot=NS(username="ExampleBot",send_message=AsyncMock(),get_chat=AsyncMock(return_value=user)))
        return u,c,m

    async def test_first_registration_only_in_private_log_channel(self):
        u,c,m=self.context(["file_42"])
        with patch.object(bot,"LOG_CHANNEL","-100111"),patch.object(bot,"db_query",AsyncMock(side_effect=[[(202,)],[]])),patch.object(bot,"deliver_file",AsyncMock()),patch.object(bot.operations,"notify_registration",AsyncMock()):
            await bot.start(u,c)
            await bot.start(u,c)
        c.bot.send_message.assert_awaited_once()
        msg=c.bot.send_message.await_args.kwargs
        self.assertEqual(msg["chat_id"],-100111)
        for item in ("#NewUser","Sample Member","@sample_member","202","@ExampleBot","IST"):
            self.assertIn(item,msg["text"])

    async def test_successful_verification_only_logs_once_no_secret(self):
        u,c,m=self.context()
        with patch.object(bot,"LOG_CHANNEL","-100111"),patch.object(bot,"db_query",AsyncMock(side_effect=[[(1,42,None)],[(202,)],[]])),patch.object(bot,"verification_policy",return_value=(True,12,1,4,4)),patch.object(bot,"active",return_value=False),patch.object(bot,"next_verification",return_value=1):
            await bot.complete_verification(u,c,"private-test-token")
            await bot.complete_verification(u,c,"private-test-token")
        c.bot.send_message.assert_awaited_once()
        log=c.bot.send_message.await_args.kwargs["text"]
        for item in ("#Verification","Sample Member","@sample_member","Verified:","Valid until:","IST"):
            self.assertIn(item,log)
        self.assertNotIn("private-test-token",log)

    async def test_stars_purchase_log_on_committed_payment_only(self):
        u,c,m=self.context()
        m.successful_payment=NS(currency="XTR",invoice_payload="private-test-invoice",telegram_payment_charge_id="private-test-charge",total_amount=99)
        with patch.object(bot,"LOG_CHANNEL","-100111"),patch.object(bot,"db_query",AsyncMock(side_effect=[[(202,1797472800,30)],[]])),patch.object(bot.vip_reactions,"for_update"):
            for _ in range(2):
                with self.assertRaises(bot.ApplicationHandlerStop):
                    await bot.stars_paid(u,c)
        c.bot.send_message.assert_awaited_once()
        log=c.bot.send_message.await_args.kwargs["text"]
        for item in ("#Premium","#StarsPayment","Sample Member","@sample_member","99 XTR","30 days","VIP expiry:","IST"):
            self.assertIn(item,log)
        self.assertNotIn("private-test-invoice",log)
        self.assertNotIn("private-test-charge",log)

    async def test_approved_bharatpe_log_identity_lookup_and_no_config(self):
        u,c,m=self.context()
        with patch.object(bot,"LOG_CHANNEL","-100111"):
            await bot.log_premium_event(c,202,1797472800,1797472900,"BharatPe (admin approved)","₹99",30,"month")
        c.bot.get_chat.assert_awaited_once_with(202)
        log=c.bot.send_message.await_args.kwargs["text"]
        for item in ("Sample Member","@sample_member","₹99","month (30 days)","admin approved","IST"):
            self.assertIn(item,log)
        c.bot.send_message.reset_mock()
        with patch.object(bot,"LOG_CHANNEL",""):
            await bot.log_premium_event(c,202,1797472800,1797472900,"Admin grant",days=7)
        c.bot.send_message.assert_not_awaited()

    async def test_missing_username_and_failed_lookup_do_not_block_payment(self):
        u,c,m=self.context()
        c.bot.get_chat.side_effect=RuntimeError("offline")
        with patch.object(bot,"LOG_CHANNEL","-100111"):
            await bot.log_premium_event(c,202,1797472800,1797472900,"Admin grant",days=7)
        log=c.bot.send_message.await_args.kwargs["text"]
        self.assertIn("Username: Not set",log)
        self.assertIn("User ID: 202",log)
        self.assertIn("No payment (admin grant)",log)
