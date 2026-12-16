import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from urllib.parse import urlparse, parse_qs

from test_compat import bot
import extras


class TestExtras(unittest.IsolatedAsyncioTestCase):
    def test_spam_burst_and_one_warning_and_recovery(self):
        limiter=extras.SpamLimiter(limit=3,window=10,cooldown=8,max_users=2)
        for n in range(3):
            self.assertEqual(limiter.check(1,n),(True,False))
        self.assertEqual(limiter.check(1,3),(False,True))
        self.assertEqual(limiter.check(1,4),(False,False))
        self.assertEqual(limiter.check(2,4),(True,False))
        self.assertEqual(limiter.check(1,11),(True,False))
        limiter.check(3,11)
        self.assertEqual(len(limiter.entries),2)

    def test_spam_disabled(self):
        c=NS(bot_data={"extra_settings":{"antispam":False}})
        for _ in range(35):
            self.assertEqual(extras.spam_check(c,10),(True,False))
        self.assertNotIn("extra_spam",c.bot_data)

    async def test_spam_rejects_before_db_and_only_warns_once(self):
        c=NS(bot_data={"extra_spam":extras.SpamLimiter(limit=1)})
        m=NS(reply_text=AsyncMock())
        u=NS(effective_user=NS(id=bot.ADMIN+1),effective_chat=NS(type="private"),effective_message=m,message=m,callback_query=None)
        with patch.object(bot,"db_query",AsyncMock(return_value=[(False,False)])) as db:
            await bot.access_guard(u,c)
            for _ in range(2):
                with self.assertRaises(bot.ApplicationHandlerStop):
                    await bot.access_guard(u,c)
        db.assert_awaited_once()
        m.reply_text.assert_awaited_once()

    def test_referral_payload_validation(self):
        self.assertEqual(extras.referrer_id("ref_123",456),123)
        for bad in ["ref_456","ref_0","ref_-2","ref_１","foo","ref_9223372036854775808",None]:
            self.assertIsNone(extras.referrer_id(bad,456))

    async def test_first_registration_attribution_is_single_transaction(self):
        db=AsyncMock(return_value=[(456,)])
        self.assertEqual(await extras.register_referral(db,456,123,now=100),[(456,)])
        q,args=db.await_args.args
        self.assertIn("RETURNING id",q)
        self.assertIn("FROM new_user WHERE id<>",q)
        self.assertIn("ON CONFLICT(invitee) DO NOTHING",q)
        self.assertIn("FROM extra_settings WHERE id=1 AND referral",q)
        self.assertEqual(args,(456,100,123,100,123,123,123))

    async def test_trial_grant_5_minutes_atomic_once(self):
        db=AsyncMock(return_value=[(400,)])
        self.assertEqual(await extras.claim_trial(db,321,now=100),[(400,)])
        self.assertEqual(extras.TRIAL_MINUTES,5)
        q,args=db.await_args.args
        self.assertIn("ON CONFLICT(uid) DO NOTHING RETURNING uid",q)
        self.assertIn("NOT EXISTS(SELECT 1 FROM members",q)
        self.assertIn("FROM extra_settings WHERE id=1 AND trial",q)
        self.assertIn("SELECT uid,%s FROM claim",q)
        self.assertEqual(args[-3:],(400,100,300))
        self.assertEqual(q.count("%s"),len(args))

    async def test_trial_button_eligibility_and_already_active(self):
        m=NS(reply_text=AsyncMock())
        db=AsyncMock(return_value=[(True,False,False,True)])
        await extras.trial_page(m,db,321)
        self.assertIn("5 minutes",m.reply_text.await_args.args[0])
        keys=m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertEqual(keys[0][0].callback_data,"extra:claim")
        db.return_value=[(True,True,False,True)]
        await extras.trial_page(m,db,321)
        self.assertIn("already claimed",m.reply_text.await_args.args[0])

    async def test_referral_reward_atomic_and_once_per_invitee(self):
        db=AsyncMock(return_value=[(123,86500)])
        await extras.qualify_referral(db,456,now=1000)
        q,args=db.await_args.args
        self.assertIn("r.qualified_at IS NULL",q)
        self.assertIn("vip_referral_progress.qualified+1",q)
        self.assertIn("mod(qualified,%s)=0",q)
        self.assertIn("GREATEST(members.expiry,%s)+%s",q)
        self.assertEqual(args,(1000,456,400,87400,3,1000,86400))
        self.assertEqual(q.count("%s"),len(args))

    async def test_referral_page_link_and_progress(self):
        m=NS(reply_text=AsyncMock())
        await extras.referral_page(m,AsyncMock(return_value=[(True,1,5,6)]),123,"ExampleBot")
        message=m.reply_text.await_args.args[0]
        self.assertIn("Next reward: 2/3",message)
        self.assertIn("https://t.me/ExampleBot?start=ref_123",message)
        self.assertIn("10 minutes",message)

    def test_caption_supplement_and_utf16_length(self):
        base="⚠️ deletion notice "+("x"*900)
        c=NS(bot_data={"extra_settings":{"caption":"🔥"*240}})
        caption=extras.add_caption(base,c)
        self.assertTrue(caption.startswith(base))
        self.assertLessEqual(len(caption.encode("utf-16-le"))//2,1024)
        self.assertEqual(extras.add_caption(base,None),base)

    def test_trailer_safe_search_url(self):
        url=extras.trailer_url("Sample.Movie.2024.1080p.mkv")
        self.assertEqual(urlparse(url).hostname,"www.youtube.com")
        self.assertEqual(parse_qs(urlparse(url).query)["search_query"],["Sample Movie 2024 official trailer"])

    async def test_admin_extras_button_access_control(self):
        m=NS(chat=NS(type="private"),reply_text=AsyncMock())
        u=NS(effective_user=NS(id=bot.ADMIN+1),callback_query=NS(data="adm:extra_trial",message=m,answer=AsyncMock()))
        c=NS(user_data={},bot_data={})
        with patch.object(extras,"admin_action",AsyncMock()) as action:
            await bot.buttons(u,c)
            action.assert_not_awaited()
            u.effective_user.id=bot.ADMIN
            await bot.buttons(u,c)
            action.assert_awaited_once()

    async def test_caption_admin_state_validation(self):
        m=NS(reply_text=AsyncMock())
        c=NS(user_data={},bot_data={})
        db=AsyncMock(return_value=[(True,True,True,"test caption")])
        await extras.admin_action(m,db,c,"caption")
        self.assertEqual(c.user_data["vip_input"]["kind"],"custom_caption")
        db.assert_not_awaited()
        await extras.save_caption(m,db,c,"a"*241)
        db.assert_not_awaited()
        await extras.save_caption(m,db,c,"test caption")
        self.assertEqual(c.bot_data["extra_settings"]["caption"],"test caption")
        self.assertEqual(db.await_args_list[0].args[1],("test caption",))

    async def test_status_caches_database_counts(self):
        m=NS(reply_text=AsyncMock())
        c=NS(bot_data={})
        db=AsyncMock(return_value=[(123,)])
        await extras.status_page(m,c,db)
        await extras.status_page(m,c,db)
        db.assert_awaited_once()
        self.assertIn("Catalogue files: 123",m.reply_text.await_args.args[0])
        self.assertIn("Uptime:",m.reply_text.await_args.args[0])

    def test_advanced_menu_has_member_buttons(self):
        keys=bot.advanced_menu().inline_keyboard
        data=[getattr(b,"callback_data",None) for row in keys for b in row]
        for item in ("extra:trial","extra:refer","extra:status"):
            self.assertIn(item,data)
