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
            rows=bot.home('example',lang).inline_keyboard
            actions=[getattr(b,'callback_data',None) for r in rows for b in r]
            self.assertTrue({'vf:gift','vf:redeem','vf:history','vf:watchlist','vf:alerts','vf:language','vf:details','vf:search','support','aiphoto','font','voice'}.issubset(actions))
        self.assertTrue(any('पसंदीदा' in x.text for r in bot.home('example','hi').inline_keyboard for x in r))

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

    async def test_code_creation_admin_menu_only(self):
        for uid in (202,bot.ADMIN):
            u=self.update(uid);u.callback_query.data='adm:code7';c=NS(user_data={})
            with patch.object(bot,'db_query',AsyncMock()) as db:
                await bot.buttons(u,c)
            if uid!=bot.ADMIN:db.assert_not_awaited()
            else:
                self.assertIn('INSERT INTO vip_codes',db.await_args.args[0]);self.assertEqual(len(db.await_args.args[1][0]),64)
                self.assertNotIn('VJ-',str(db.await_args.args[1]))

    async def test_gift_invoice_uses_receiver_and_actual_stars(self):
        u=self.update();api=NS(send_invoice=AsyncMock());db=AsyncMock(side_effect=[[(303,)],[]])
        await vf.gift_invoice(u,NS(bot=api),db,202,303,'week',bot.STARS_PLANS)
        args=db.await_args.args[1];self.assertEqual(args[1:],(202,10,7,303))
        sent=api.send_invoice.await_args.kwargs
        self.assertEqual(sent['currency'],'XTR');self.assertEqual(sent['chat_id'],202)
        self.assertEqual(sent['payload'],args[0])
        self.assertIn('303',sent['description'])

    async def test_gift_payment_receives_vip_not_payer(self):
        u=self.update();u.effective_message.successful_payment=NS(currency='XTR',invoice_payload='gift-payload',telegram_payment_charge_id='charge-id',total_amount=10)
        c=NS(bot=NS(send_message=AsyncMock()))
        with patch.object(bot,'db_query',AsyncMock(return_value=[(303,1234)])) as db,patch.object(bot,'send_log',AsyncMock()):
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

    async def test_metadata_no_fake_rating_or_trailer(self):
        u=self.update();m=u.effective_message
        with patch.dict(os.environ,{'OMDB_API_KEY':''}):
            await vf.movie_details(m,'Example.Movie.2024.1080p.mkv','en',42)
        self.assertIn('2024',m.reply_text.await_args.args[0]);self.assertIn('unavailable',m.reply_text.await_args.args[0]);m.reply_photo.assert_not_awaited()
        mock={'Title':'Example','Year':'2024','imdbRating':'7.5','imdbID':'tt1234567','Poster':'https://m.media-amazon.com/image.jpg'}
        with patch.object(vf,'metadata',AsyncMock(return_value=mock)):
            await vf.movie_details(m,'Example.Movie.2024.1080p.mkv','en')
        self.assertIn('IMDb rating: 7.5',m.reply_photo.await_args.kwargs['caption'])

    async def test_language_and_alert_preferences_persist(self):
        u=self.update();db=AsyncMock(side_effect=[[],[]]);await vf.route(u,NS(user_data={}),db,'vf:lang:hi',bot.STARS_PLANS)
        self.assertIn('ON CONFLICT(uid) DO UPDATE SET lang',db.await_args.args[0]);self.assertEqual(db.await_args.args[1],(202,'hi'))
        db=AsyncMock(side_effect=[[],[],[(True,)]]);await vf.route(u,NS(user_data={}),db,'vf:alerttoggle',bot.STARS_PLANS)
        self.assertIn('NOT vip_user_settings.alerts',db.await_args_list[1].args[0])
