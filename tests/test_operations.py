import time
import unittest
from datetime import datetime
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from test_compat import bot
import operations as op
import vip_features as vf
import help_catalog as hc


class TestOperations(unittest.IsolatedAsyncioTestCase):
    def context(self,uid=202,chat="private"):
        m=NS(chat=NS(id=uid,type=chat),reply_text=AsyncMock(),text="Question")
        u=NS(effective_user=NS(id=uid),effective_chat=m.chat,effective_message=m)
        c=NS(user_data={},bot_data={},bot=NS(send_message=AsyncMock(),username="ExampleBot"),args=[])
        return u,c,m

    async def test_first_welcome_is_rate_limited(self):
        _,c,_=self.context()
        await op.notify_registration(c,bot.ADMIN,202)
        await op.notify_registration(c,bot.ADMIN,203)
        c.bot.send_message.assert_awaited_once()
        self.assertEqual(c.bot.send_message.await_args.args[0],bot.ADMIN)
        self.assertNotIn("202",c.bot.send_message.await_args.args[1])
        c.bot_data["ops_settings"]={"welcome_notice":False}
        c.bot_data.pop("ops_last_welcome")
        await op.notify_registration(c,bot.ADMIN,204)
        c.bot.send_message.assert_awaited_once()

    async def test_last_file_uses_private_history_and_normal_delivery(self):
        _,_,m=self.context()
        db=AsyncMock(return_value=[(42,"Sample")])
        await op.last_file(m,db,202)
        sql,args=db.await_args.args
        self.assertIn("h.uid=%s",sql)
        self.assertIn("SELECT history",sql)
        self.assertEqual(args[0],202)
        self.assertEqual(args[-1],202)
        self.assertIn("Playback position is not tracked",m.reply_text.await_args.args[0])
        self.assertEqual(m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data,"movie:42")

    async def test_recommendations_exclude_viewed_and_use_normal_gate(self):
        _,_,m=self.context()
        db=AsyncMock(return_value=[(42,"Licensed Sample")])
        await op.recommendations(m,db,202)
        q,args=db.await_args.args
        self.assertIn("vip_watchlist WHERE uid=%s",q)
        self.assertIn("NOT EXISTS(SELECT 1 FROM recent",q)
        self.assertEqual(args[-1],202)
        self.assertEqual(m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data,"movie:42")

    async def test_referral_ranking_anonymous(self):
        _,_,m=self.context()
        db=AsyncMock(side_effect=[[(12,),(5,),(5,)],[(5,2)]])
        await op.leaderboard(m,db,202)
        text=m.reply_text.await_args.args[0]
        self.assertIn("Anonymous member",text)
        self.assertIn("Your rank: 2",text)
        self.assertNotIn("202",text)

    async def test_rating_single_per_account(self):
        _,_,m=self.context()
        db=AsyncMock(return_value=[])
        await op.rate(m,db,202,"6")
        db.assert_not_awaited()
        await op.rate(m,db,202,"4")
        q,args=db.await_args.args
        self.assertIn("ON CONFLICT(uid) DO UPDATE",q)
        self.assertEqual(args[:2],(202,4))

    async def test_ticket_ids_metadata_no_message_body(self):
        u,c,_=self.context()
        await bot.support_begin(u,c)
        with patch.object(bot,"db_query",AsyncMock(side_effect=[[(202,)],[(42,)],[(42,)]])) as db:
            await bot.support_text(u,c,"private support text")
        self.assertEqual(c.bot.send_message.await_args.args[0],bot.ADMIN)
        self.assertIn("#42",c.bot.send_message.await_args.args[1])
        self.assertNotIn("private support text",str(db.await_args_list))
        self.assertEqual(c.bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data,"adm:ops_ticketreply:42")
        self.assertNotIn("support_mode",c.user_data)

    async def test_ticket_admin_only_and_owner_resolution(self):
        u,c,m=self.context()
        with patch.object(bot,"db_query",AsyncMock()) as db:
            await bot.ops_admin_action(u,c,"ticketclose:42")
            await bot.support_ticket_reply(u,c,42)
            db.assert_not_awaited()
        u,c,m=self.context(bot.ADMIN)
        with patch.object(bot,"db_query",AsyncMock(side_effect=[[(202,)],[(202,)],[(42,)]])) as db:
            await bot.support_ticket_reply(u,c,42)
            self.assertEqual(c.user_data["support_mode"]["ticket"],42)
            await bot.support_text(u,c,"Private reply")
        self.assertEqual(c.bot.send_message.await_args.args[0],202)
        self.assertIn("TICKET #42",c.bot.send_message.await_args.args[1])

    async def test_ticket_member_private_scope(self):
        _,_,m=self.context()
        db=AsyncMock(return_value=[(4,"open",10)])
        await op.tickets_page(m,db,202)
        self.assertIn("WHERE uid=%s",db.await_args.args[0])
        self.assertEqual(db.await_args.args[1],(202,))
        page=m.reply_text.await_args.args[0]
        self.assertIn("#4 • Open",page)
        for term in ("HOW TO USE","EXAMPLE MESSAGE","TICKET STATUS","Open —","Replied —","Closed —","Failed —"):
            self.assertIn(term,page)
        buttons=[b.callback_data for row in m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard for b in row]
        self.assertEqual(buttons,["support","ops:tickets","advanced"])
        await op.tickets_page(m,db)
        self.assertNotIn("EXAMPLE MESSAGE",m.reply_text.await_args.args[0])
        self.assertEqual(m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data,"adm:ops_ticketreply:4")

    async def test_duplicate_check_is_read_only(self):
        _,_,m=self.context()
        db=AsyncMock(side_effect=[[(1,9,2,"Same")],[(2,8,2,"Maybe")]])
        await op.duplicates(m,db)
        self.assertTrue(all(call.args[0].startswith("SELECT") for call in db.await_args_list))
        self.assertIn("No records deleted",m.reply_text.await_args.args[0])
        self.assertIn("not proof",m.reply_text.await_args.args[0])

    async def test_health_probe_optional_size_and_alert_transition(self):
        db=AsyncMock(side_effect=[[(1,)],[(1024,)]])
        ok,ms,size=await op.probe_health(db,True)
        self.assertTrue(ok)
        self.assertEqual(size,1024)
        app=NS(bot_data={},bot=NS(send_message=AsyncMock()))
        with patch.object(op,"probe_health",AsyncMock(side_effect=[(False,None,None),(False,None,None),(False,None,None),(True,12,None)])):
            for _ in range(4):
                await op.monitor_health(app,db,bot.ADMIN)
        self.assertEqual(app.bot.send_message.await_count,2)
        self.assertIn("recovered",app.bot.send_message.await_args.args[1])

    async def test_delivery_analytics_same_round_trip(self):
        db=AsyncMock()
        await op.record_delivery(db,202,42,100)
        q,args=db.await_args.args
        self.assertIn("INSERT INTO movie_popularity",q)
        self.assertIn("ops_day_counts.deliveries+1",q)
        self.assertEqual(args,(42,202,100,100))

    def test_schedule_requires_future_ist_and_bounded_text(self):
        now=int(datetime(2026,12,16,14,0,tzinfo=op.IST).timestamp())
        due,body=op.parse_schedule(["2026-12-16","14:05","Test"],now)
        self.assertEqual(due-now,300)
        self.assertEqual(body,"Test")
        for args in (["2026-12-16","13:00","Past"],["2026-12-16","14:00","Now"],["2027-04-01","10:00","Late"],["2026-12-16","14:05","x"*1201]):
            with self.assertRaises(ValueError):op.parse_schedule(args,now)

    async def test_schedule_confirm_and_cancel_are_conditional(self):
        _,_,m=self.context()
        db=AsyncMock(return_value=[(7,)])
        await op.schedule_action(m,db,7,True)
        self.assertIn("status='draft'",db.await_args.args[0])
        await op.schedule_action(m,db,7,False)
        self.assertIn("status IN ('draft','scheduled','running')",db.await_args.args[0])

    async def test_schedule_claim_before_send_and_recheck_opt_in(self):
        api=NS(send_message=AsyncMock())
        db=AsyncMock(side_effect=[[(7,"Message",0,50,"","","","")],[(101,),(202,)],[(7,)],[(1,)],[],[]])
        with patch.object(op.asyncio,"sleep",AsyncMock()):
            await op.schedule_once(api,db,100)
        api.send_message.assert_awaited_once()
        self.assertEqual(api.send_message.await_args.args[0],101)
        self.assertIn("cursor_uid=%s",db.await_args_list[2].args[0])
        self.assertIn("a.enabled",db.await_args_list[3].args[0])
        self.assertIn("status='running'",db.await_args_list[3].args[0])

    async def test_schedule_no_claim_no_send(self):
        api=NS(send_message=AsyncMock())
        db=AsyncMock(side_effect=[[(7,"Message",0,50,"","","","")],[(101,)],[]])
        await op.schedule_once(api,db,100)
        api.send_message.assert_not_awaited()

    async def test_schedule_permission_guard(self):
        u,c,m=self.context()
        m.text="/schedule 2026-12-31 12:00 hi"
        c.args=m.text.split()[1:]
        with patch.object(op,"schedule_draft",AsyncMock()) as draft:
            await bot.ops_command(u,c)
            draft.assert_not_awaited()

    def test_welcome_translations_and_feature_registry(self):
        ta=bot.home("ExampleBot","ta").inline_keyboard
        te=bot.home("ExampleBot","te").inline_keyboard
        self.assertIn("அம்சங்கள்",ta[1][0].text)
        self.assertIn("సౌకర్యాలు",te[1][0].text)
        self.assertIn("CHECK(lang IN ('en','hi','ta','te'))"," ".join(vf.SCHEMA))
        for term in ("Last File","Recommended","Referral Leaderboard","Rate Bot","Support Tickets","Movie Scene Screenshots","Tamil","Scheduled Broadcasts","Database Health Monitor","Duplicate File Manager","Advanced Analytics","Welcome"):
            self.assertIn(term,hc.features_text())
        self.assertEqual(len(hc.owner_command_menu()),100)
        self.assertGreater(len(hc.entries(hc.MEMBER_SECTIONS)+hc.entries(hc.ADMIN_SECTIONS)),100)
