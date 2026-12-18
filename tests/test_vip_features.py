import os
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from test_compat import bot
import vip_features as vf

class VIPTests(unittest.IsolatedAsyncioTestCase):
    def update(self,uid=202,chat='private'):
        m=NS(reply_text=AsyncMock(),reply_photo=AsyncMock(),chat=NS(type=chat,id=uid))
        return NS(effective_user=NS(id=uid),effective_chat=m.chat,effective_message=m,callback_query=NS(data='vf:watchlist',message=m,answer=AsyncMock()))

    def test_home_and_hindi_menu(self):
        for lang in ('en','hi'):
            rows=bot.advanced_menu(lang).inline_keyboard
            actions=[getattr(b,'callback_data',None) for r in rows for b in r]
            self.assertTrue({'vf:redeem','vf:history','vf:watchlist','vf:alerts','vf:language','vf:details','vf:search','support','home'}.issubset(actions))
        self.assertTrue(any('पसंदीदा' in x.text for r in bot.advanced_menu('hi').inline_keyboard for x in r))

    async def test_save_scopes_to_user_and_history_can_disable(self):
        u=self.update();c=NS(user_data={})
        db=AsyncMock(side_effect=[[],[('Example',)],[]])
        await vf.route(u,c,db,'vf:save:42',bot.STARS_PLANS)
        self.assertEqual(db.await_args.args[1][:2],(202,42))
        self.assertIn('count(*)',db.await_args.args[0])
        db=AsyncMock(return_value=[])
        await vf.record_delivery(db,202,42)
        self.assertIn('SELECT history',db.await_args_list[0].args[0])
        self.assertEqual(db.await_args_list[0].args[1][:2],(202,42))
        self.assertIn('OFFSET 50',db.await_args_list[1].args[0])

    async def test_route_private_only(self):
        u=self.update(chat='group');db=AsyncMock()
        await vf.route(u,NS(user_data={}),db,'vf:save:42',bot.STARS_PLANS)
        db.assert_not_awaited()

    async def test_redeem_hash_atomic_and_one_per_user(self):
        m=self.update().effective_message;db=AsyncMock(return_value=[(1234,)])
        code='VJ-0011223344556677'
        await vf.redeem(m,db,202,code,'en')
        query,args=db.await_args.args
        self.assertIn('FOR UPDATE',query)
        self.assertIn('ON CONFLICT DO NOTHING',query)
        self.assertIn('remaining=v.remaining-1',query)
        self.assertIn('GREATEST(members.expiry',query)
        self.assertEqual(args[0],vf.code_hash(code));self.assertNotIn(code,str(args))
        self.assertIn('activated',m.reply_text.await_args.args[0])
        m.reply_text.reset_mock();db.reset_mock();db.return_value=[]
        await vf.redeem(m,db,202,code,'en')
        self.assertIn('already redeemed',m.reply_text.await_args.args[0])

    async def test_direct_redeem_without_command_or_prompt(self):
        u=self.update()
        u.effective_message.text=" vj-0011223344556677 "
        c=NS(user_data={})
        db=AsyncMock(side_effect=[[("en",)],[(1234,)]])
        with patch.object(bot,"db_query",db),patch.object(bot,"listing",AsyncMock()) as search:
            await bot.text_search(u,c)
            search.assert_not_awaited()
        self.assertEqual(db.await_count,2)
        self.assertIn("vip_code_claims",db.await_args.args[0])
        self.assertEqual(db.await_args.args[1][0],vf.code_hash(u.effective_message.text))
        self.assertIn("activated",u.effective_message.reply_text.await_args.args[0])
        self.assertEqual(u.effective_message.reply_text.await_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data,"vf:vip")

    async def test_direct_expired_code_not_searched(self):
        u=self.update()
        u.effective_message.text="VJ-0011223344556677"
        db=AsyncMock(side_effect=[[],[]])
        with patch.object(bot,"db_query",db),patch.object(bot,"listing",AsyncMock()) as search:
            await bot.text_search(u,NS(user_data={}))
            search.assert_not_awaited()
        self.assertIn("expired",u.effective_message.reply_text.await_args.args[0])

    async def test_direct_code_does_not_override_active_support(self):
        u=self.update()
        u.effective_message.text="VJ-0011223344556677"
        with patch.object(bot,"support_text",AsyncMock(return_value=True)),patch.object(bot,"db_query",AsyncMock()) as db:
            await bot.text_search(u,NS(user_data={}))
            db.assert_not_awaited()

    def test_direct_code_must_be_exact_free_vip_code(self):
        self.assertTrue(vf.is_redeem_code(" VJ-0011223344556677 "))
        self.assertTrue(vf.is_redeem_code(" JK-0011223344556677 "))
        self.assertFalse(vf.is_redeem_code("Movie VJ-0011223344556677"))
        self.assertFalse(vf.is_redeem_code("VC-0011223344556677"))
        self.assertFalse(vf.is_redeem_code("VJ-123"))

    async def test_code_creation_admin_menu_only(self):
        for uid in (202,bot.ADMIN):
            u=self.update(uid);u.callback_query.data='adm:code7';c=NS(user_data={})
            with patch.object(bot,'db_query',AsyncMock()) as db:
                await bot.buttons(u,c)
            if uid!=bot.ADMIN:db.assert_not_awaited()
            else:
                self.assertIn('INSERT INTO vip_codes',db.await_args.args[0]);self.assertEqual(len(db.await_args.args[1][0]),64)
                self.assertNotIn('VJ-',str(db.await_args.args[1]))

    async def test_retired_gift_actions_and_pending_input(self):
        u=self.update();api=NS(send_invoice=AsyncMock());db=AsyncMock()
        c=NS(bot=api,user_data={})
        for action in ("vf:gift","vf:giftplan:303:week"):
            await vf.route(u,c,db,action,bot.STARS_PLANS)
            self.assertIn("no longer available",u.effective_message.reply_text.await_args.args[0])
        vf.set_state(c,"gift")
        self.assertTrue(await vf.input_text(u,c,db,"303",bot.STARS_PLANS))
        self.assertNotIn("vip_input",c.user_data)
        db.assert_not_awaited()
        api.send_invoice.assert_not_awaited()
        self.assertIn("no longer available",u.effective_message.reply_text.await_args.args[0])

    async def test_my_vip_has_no_gift_button(self):
        u=self.update()
        await vf.vip_card(u.effective_message,AsyncMock(return_value=[]),202,"en")
        actions=[b.callback_data for row in u.effective_message.reply_text.await_args.kwargs["reply_markup"].inline_keyboard for b in row]
        self.assertNotIn("vf:gift",actions)
        self.assertIn("plans",actions)

    async def test_gift_payment_receives_vip_not_payer(self):
        u=self.update();u.effective_message.successful_payment=NS(currency='XTR',invoice_payload='gift-payload',telegram_payment_charge_id='charge-id',total_amount=10)
        c=NS(bot=NS(send_message=AsyncMock()))
        with patch.object(bot,'db_query',AsyncMock(return_value=[(303,1234,7)])) as db,patch.object(bot,'send_log',AsyncMock()):
            with self.assertRaises(bot.ApplicationHandlerStop):await bot.stars_paid(u,c)
        self.assertIn('COALESCE(recipient,uid)',db.await_args.args[0]);self.assertEqual(db.await_args.args[1][2],202)
        c.bot.send_message.assert_awaited_once();self.assertEqual(c.bot.send_message.await_args.args[0],303)
        self.assertIn('303',u.effective_message.reply_text.await_args.args[0])
        # A replay cannot activate again.
        c.bot.send_message.reset_mock()
        with patch.object(bot,'db_query',AsyncMock(return_value=[])),patch.object(bot,'send_log',AsyncMock()):
            with self.assertRaises(bot.ApplicationHandlerStop):await bot.stars_paid(u,c)
        c.bot.send_message.assert_not_awaited()

    async def test_alert_optin_claim_before_send_and_no_history_import(self):
        api=NS(send_message=AsyncMock());db=AsyncMock(side_effect=[[],[],[(202,1,'en')],[(5,)],[('Example',)],[(202,)]])
        await vf.alert_worker_once(api,db,100000)
        self.assertIn('s.alerts',db.await_args_list[2].args[0]);self.assertIn('NOT p.maintenance',db.await_args_list[2].args[0])
        self.assertEqual(db.await_args.args[1],(5,186400,202,1,100000))
        api.send_message.assert_awaited_once()
        db=AsyncMock(side_effect=[[],[],[(202,1,'en')],[(5,)],[('Example',)],[]]);api.send_message.reset_mock()
        await vf.alert_worker_once(api,db,100000);api.send_message.assert_not_awaited()

    async def test_movie_details_local_only(self):
        u=self.update();m=u.effective_message
        await vf.movie_details(m,'Example.Movie.2024.S04E02.Hindi.1080p.mkv','en',42)
        content=m.reply_text.await_args.args[0]
        self.assertIn('2024',content);self.assertIn('1080p',content)
        self.assertIn('Hindi',content);self.assertIn('Season tags: 4',content)
        self.assertNotIn('IMDb',content);m.reply_photo.assert_not_awaited()
        self.assertEqual(m.reply_text.await_args.kwargs['reply_markup'].inline_keyboard[0][0].callback_data,'movie:42')
        db=AsyncMock(side_effect=[[(2,)],[('Example Film Hindi 720p.mp4',),('Example Film English 1080p.mkv',)]])
        await vf.movie_details(m,'Example Film','en',db=db)
        content=m.reply_text.await_args.args[0]
        self.assertIn('EXAMPLE FILM',content);self.assertIn('Available files: 2',content)
        self.assertIn('Hindi • English',content)
        self.assertIn('official+trailer',m.reply_text.await_args.kwargs['reply_markup'].inline_keyboard[0][0].url)

    async def test_language_and_alert_preferences_persist(self):
        u=self.update();db=AsyncMock(side_effect=[[],[]]);await vf.route(u,NS(user_data={}),db,'vf:lang:hi',bot.STARS_PLANS)
        self.assertIn('ON CONFLICT(uid) DO UPDATE SET lang',db.await_args.args[0]);self.assertEqual(db.await_args.args[1],(202,'hi'))
        db=AsyncMock(side_effect=[[],[],[(True,)]]);await vf.route(u,NS(user_data={}),db,'vf:alerttoggle',bot.STARS_PLANS)
        self.assertIn('NOT vip_user_settings.alerts',db.await_args_list[1].args[0])
