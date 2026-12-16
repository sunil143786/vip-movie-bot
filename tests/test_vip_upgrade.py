import unittest
from datetime import datetime
from zoneinfo import ZoneInfo
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from test_compat import bot
import vip_features as vf
import operations as op
import help_catalog as hc


class TestVIPUpgrade(unittest.IsolatedAsyncioTestCase):
    def update(self,uid=202,chat="private",text=""):
        m=NS(chat=NS(type=chat,id=uid),text=text,reply_text=AsyncMock())
        u=NS(effective_user=NS(id=uid),effective_chat=m.chat,effective_message=m)
        c=NS(bot=NS(send_invoice=AsyncMock()),user_data={},bot_data={},args=text.split()[1:])
        return u,c,m

    async def test_card_active_and_expired(self):
        _,_,m=self.update()
        db=AsyncMock(return_value=[(100000+86400,)])
        await vf.vip_card(m,db,202,"en",100000)
        self.assertIn("ACTIVE",m.reply_text.await_args.args[0])
        self.assertIn("IST",m.reply_text.await_args.args[0])
        self.assertEqual(db.await_args.args[1],(202,))
        db.return_value=[(99999,)]
        await vf.vip_card(m,db,202,"en",100000)
        self.assertIn("VIP expired",m.reply_text.await_args.args[0])
        db.return_value=[]
        await vf.vip_card(m,db,202,"en",100000)
        self.assertIn("Free member",m.reply_text.await_args.args[0])

    async def test_coming_manual_date_and_no_past(self):
        _,_,m=self.update()
        now=int(datetime(2026,12,16,12,tzinfo=ZoneInfo("Asia/Kolkata")).timestamp())
        db=AsyncMock(return_value=[(42,)])
        await vf.add_coming(m,db,["2026-12-15","Past"],now)
        db.assert_not_awaited()
        await vf.add_coming(m,db,["2026-12-20","Licensed","Film"],now)
        self.assertEqual(db.await_args.args[1][0],"Licensed Film")
        self.assertIn("ON CONFLICT",db.await_args.args[0])
        due=db.await_args.args[1][1]
        db.return_value=[(42,"Licensed Film",due)]
        await vf.coming_page(m,db,False,now)
        self.assertIn("20 Dec 2026",m.reply_text.await_args.args[0])
        self.assertNotIn("Remove",str(m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard))
        await vf.coming_page(m,db,True,now)
        self.assertEqual(m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard[-1][0].callback_data,"adm:comingdel:42")

    async def test_owner_actions_denied_for_member(self):
        for command in ("/comingadd 2026-12-20 Title","/comingremove 42","/makecoupon month 20 2 24","/custombroadcast"):
            u,c,m=self.update(text=command)
            with patch.object(bot,"db_query",AsyncMock()) as db:
                await bot.ops_command(u,c)
                db.assert_not_awaited()
        u,c,m=self.update()
        u.callback_query=NS(message=m,data="adm:comingdel:42",answer=AsyncMock())
        with patch.object(bot,"db_query",AsyncMock()) as db:
            await bot.buttons(u,c)
            db.assert_not_awaited()

    async def test_surprise_uses_normal_delivery_and_search_gate(self):
        _,_,m=self.update()
        db=AsyncMock(side_effect=[[(False,)]])
        await vf.surprise(m,db,202)
        self.assertIn("disabled",m.reply_text.await_args.args[0])
        db=AsyncMock(side_effect=[[(True,)],[(42,"Licensed title")]])
        await vf.surprise(m,db,202)
        self.assertIn("Normal access rules",m.reply_text.await_args.args[0])
        self.assertEqual(m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard[0][1].callback_data,"movie:42")
        self.assertIn("pivot",db.await_args.args[0])

    async def test_coupon_creation_validation_and_discount(self):
        _,_,m=self.update()
        db=AsyncMock()
        for args in (["month","100","1","24"],["week","0","1","24"],["bad","20","1","24"]):
            await vf.make_coupon(m,db,args,bot.STARS_PLANS,1000)
        db.assert_not_awaited()
        await vf.make_coupon(m,db,["month","20","2","24"],bot.STARS_PLANS,1000)
        q,args=db.await_args.args
        self.assertEqual(args[1:],(24,30,30,2,87400))
        self.assertEqual(len(args[0]),64)
        self.assertIn("VC-",m.reply_text.await_args.args[0])
        self.assertNotIn("VC-",str(args))

    async def test_coupon_atomic_reservation_only_invoice_no_grant(self):
        u,c,m=self.update()
        db=AsyncMock(return_value=[("payload",24,30)])
        await vf.apply_coupon(u,c,db,"VC-0011223344556677",1000)
        q,args=db.await_args.args
        self.assertIn("FOR UPDATE",q)
        self.assertIn("ON CONFLICT DO NOTHING",q)
        self.assertIn("remaining=v.remaining-1",q)
        self.assertIn("INSERT INTO stars_orders",q)
        self.assertNotIn("INSERT INTO members",q)
        self.assertEqual(args[2:5],(202,202,202))
        sent=c.bot.send_invoice.await_args.kwargs
        self.assertEqual(sent["currency"],"XTR")
        self.assertEqual(sent["payload"],"payload")
        self.assertEqual(sent["chat_id"],202)
        c.bot.send_invoice.reset_mock()
        db.return_value=[]
        await vf.apply_coupon(u,c,db,"VC-0011223344556677",1000)
        c.bot.send_invoice.assert_not_awaited()
        self.assertIn("already reserved",m.reply_text.await_args.args[0])

    async def test_coupon_private_state(self):
        u,c,m=self.update()
        db=AsyncMock(return_value=[])
        await vf.route(u,c,db,"vf:coupon",bot.STARS_PLANS)
        self.assertEqual(c.user_data["vip_input"]["kind"],"coupon")
        with patch.object(vf,"apply_coupon",AsyncMock()) as apply:
            self.assertTrue(await vf.input_text(u,c,db,"VC-0011223344556677",bot.STARS_PLANS))
            apply.assert_awaited_once()

    def test_custom_payload_validation(self):
        r=NS(text="Hello",caption=None)
        self.assertEqual(op.custom_payload(r,["Open","|","https://example.com"]),("Hello","","","Open","https://example.com"))
        for args in (["Open","|","http://example.com"],["Open","|","https://a:b@example.com"],["Open"]):
            with self.assertRaises(ValueError): op.custom_payload(r,args)
        with self.assertRaises(ValueError):op.custom_payload(NS(text="Hi",has_protected_content=True),[])
        with self.assertRaises(ValueError):op.custom_payload(NS(text="Hi",forward_origin=object()),[])
        with self.assertRaises(ValueError):op.custom_payload(None,[])
        r=NS(photo=[NS(file_id="photo")],caption="Caption")
        self.assertEqual(op.custom_payload(r,[]),("Caption","photo","photo","",""))

    async def test_custom_broadcast_draft_confirmation_and_send(self):
        _,_,m=self.update()
        m.reply_to_message=NS(video=NS(file_id="video"),caption="My own video")
        db=AsyncMock(return_value=[(7,)])
        await op.custom_draft(m,db,["Open","|","https://example.com"],100)
        q,args=db.await_args.args
        self.assertIn("immediate",q)
        self.assertEqual(args[1:3],(700,100))
        self.assertEqual(args[3:],("video","video","Open","https://example.com"))
        self.assertEqual(m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data,"adm:ops_scheduleconfirm:7")
        api=NS(send_video=AsyncMock(),send_photo=AsyncMock(),send_message=AsyncMock())
        db=AsyncMock(side_effect=[[(7,"My own video",0,50,"video","fid","Open","https://example.com")],[(101,),(202,)],[(7,)],[(1,)],[],[]])
        with patch.object(op.asyncio,"sleep",AsyncMock()):
            await op.schedule_once(api,db,100)
        api.send_video.assert_awaited_once()
        api.send_message.assert_not_awaited()
        self.assertEqual(api.send_video.await_args.args[0],101)
        self.assertEqual(api.send_video.await_args.kwargs["video"],"fid")
        self.assertEqual(api.send_video.await_args.kwargs["reply_markup"].inline_keyboard[0][0].url,"https://example.com")

    def test_upgrade_menu_and_help(self):
        actions={getattr(b,"callback_data",None) for row in bot.home("ExampleBot").inline_keyboard for b in row}
        self.assertTrue({"vf:vip","vf:coming","vf:surprise","vf:coupon","vf:gift","vf:alerts","ops:feedback","extra:status"}.issubset(actions))
        for term in ("VIP Badge","Coming Soon","Surprise Me","discount coupons","Custom Broadcast","Live Bot Status","expiry reminders","Feedback"):
            self.assertIn(term,hc.features_text())
        self.assertLessEqual(len(hc.owner_command_menu()),100)
