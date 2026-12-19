import unittest
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, patch
from aiohttp import web
from cryptography.fernet import Fernet
import group_clone as g


class ValidationTests(unittest.TestCase):
    def test_prices(self):
        self.assertEqual(g.valid_prices(["7","30","0","120"]),[7,30,0,120])
        for args in [["-1","30","60","120"],["0","0","0"],["1.5","1","1","1"]]:
            with self.assertRaises(ValueError):
                g.valid_prices(args)

    def test_join_link(self):
        self.assertTrue(g.join_link("https://t.me/MyChannel"))
        self.assertTrue(g.join_link("https://t.me/+Abc123xyz"))
        for url in ("http://t.me/MyChannel","https://evil.example/a","https://t.me.evil.example/c","https://t.me/MyChannel?x=1","https://t.me@evil.example/X"):
            self.assertFalse(g.join_link(url))

    def test_disabled_without_key_and_in_clone_mode(self):
        with patch.dict("os.environ",{"CLONE_FACTORY_KEY":"","CLONE_MODE":""},clear=False):
            self.assertIsNone(g.factory_key())
        with patch.dict("os.environ",{"CLONE_FACTORY_KEY":Fernet.generate_key().decode(),"CLONE_MODE":"1"},clear=False):
            self.assertIsNone(g.factory_key())


class FactoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db=AsyncMock()
        self.f=g.Factory(self.db,"https://example.com",Fernet.generate_key(),123456789)
        self.f.api=AsyncMock()

    async def asyncTearDown(self):
        await self.f.close()

    async def test_secure_form(self):
        page=self.f.webpage("test",True)
        self.assertIn('type="password"',page.text)
        self.assertIn('name="approve"',page.text)
        self.assertEqual(page.headers["Cache-Control"],"no-store")
        self.assertEqual(page.headers["Referrer-Policy"],"no-referrer")

    async def test_webhook_rejects_bad_secret_before_db(self):
        request=Obj(match_info={"bot_id":"123456789"},headers={"X-Telegram-Bot-Api-Secret-Token":"bad"})
        with self.assertRaises(web.HTTPForbidden):
            await self.f.hook(request)
        self.db.assert_not_awaited()
        self.assertNotEqual(self.f.hook_secret(123456789),self.f.hook_secret(123456788))

    async def test_expired_clone_does_not_reply_to_group(self):
        message={"chat":{"id":-10001,"type":"supergroup"},"from":{"id":43},"text":"hello","message_id":7}
        await self.f.handle("token",111,42,0,True,message)
        self.f.api.assert_not_awaited()
        self.db.assert_not_awaited()

    async def test_other_member_cannot_change_settings(self):
        self.db.return_value=[(None,None,None)]
        message={"chat":{"id":-10001,"type":"supergroup"},"from":{"id":43},"text":"/addfilter hello | secret","message_id":7}
        await self.f.handle("token",111,42,9999999999,True,message)
        self.assertEqual(self.db.await_count,1)
        self.f.api.assert_not_awaited()

    async def test_owner_must_also_be_admin(self):
        self.db.return_value=[(None,None,None)]
        self.f.api.return_value={"status":"member"}
        message={"chat":{"id":-10001,"type":"supergroup"},"from":{"id":42},"text":"/addfilter hello | secret","message_id":7}
        await self.f.handle("token",111,42,9999999999,True,message)
        self.assertEqual(self.db.await_count,1)
        self.f.api.assert_awaited_once_with("token","getChatMember",chat_id=-10001,user_id=42)

    async def test_force_subscribe_is_scoped_to_this_clone(self):
        self.db.side_effect=[[(-10002,"https://t.me/MyChannel",None)],[("Saved answer",)]]
        self.f.api.side_effect=[{"status":"left"},{}]
        message={"chat":{"id":-10001,"type":"supergroup"},"from":{"id":43},"text":"hello","message_id":7}
        await self.f.handle("token",111,42,9999999999,True,message)
        first,second=self.db.await_args_list
        self.assertEqual(first.args[1],(111,-10001))
        self.assertEqual(second.args[1],(111,-10001,"hello"))
        self.assertEqual(self.f.api.await_args_list[0].kwargs,{"chat_id":-10002,"user_id":43})
        self.assertIn("Join",self.f.api.await_args_list[1].kwargs["text"])

    async def test_active_bot_can_answer_saved_filter(self):
        self.db.side_effect=[[(None,None,None)],[("Saved answer",)]]
        message={"chat":{"id":-10001,"type":"supergroup"},"from":{"id":43},"text":"hello","message_id":7}
        await self.f.handle("token",111,42,9999999999,True,message)
        self.assertEqual(self.f.api.await_args.kwargs["text"],"Saved answer")

    async def test_existing_webhook_is_not_overwritten(self):
        encrypted=self.f.cipher.encrypt(b"token").decode()
        self.db.return_value=[(111,encrypted)]
        self.f.api.return_value={"url":"https://other.example/hook"}
        self.assertFalse(await self.f.activate_webhook(42))
        self.f.api.assert_awaited_once_with("token","getWebhookInfo")

    async def test_active_subscription_cannot_be_released(self):
        self.db.return_value=[(111,"cipher",9999999999)]
        self.assertFalse(await self.f.release(42))
        self.f.api.assert_not_awaited()


class PaymentTests(unittest.IsolatedAsyncioTestCase):
    async def test_currency_check(self):
        q=Obj(currency="INR",invoice_payload="gc:fake",from_user=Obj(id=42),total_amount=10,id="checkout",answer=AsyncMock())
        db=AsyncMock()
        await g.checkout(q,db)
        db.assert_not_awaited()
        self.assertFalse(q.answer.await_args.kwargs["ok"])

    async def test_matching_checkout_uses_price_and_uid(self):
        q=Obj(currency="XTR",invoice_payload="gc:fake",from_user=Obj(id=42),total_amount=10,id="checkout",answer=AsyncMock())
        db=AsyncMock(return_value=[("gc:fake",)])
        await g.checkout(q,db)
        self.assertIn("uid=%s AND price=%s",db.await_args.args[0])
        self.assertEqual(db.await_args.args[1][:4],("checkout","gc:fake",42,10))
        self.assertTrue(q.answer.await_args.kwargs["ok"])

    async def test_payment_extends_only_matching_clone(self):
        db=AsyncMock(return_value=[("MyBot",9999)])
        p=Obj(currency="XTR",invoice_payload="gc:fake",total_amount=10,telegram_payment_charge_id="receipt")
        m=Obj(successful_payment=p,reply_text=AsyncMock())
        u=Obj(effective_user=Obj(id=42),effective_message=m)
        c=Obj(bot=Obj(send_message=AsyncMock()))
        await g.paid(u,c,db,1)
        self.assertIn("b.uid=paid.uid AND b.bot_id=paid.bot_id",db.await_args.args[0])
        self.assertIn("state='checkout' AND charge IS NULL",db.await_args.args[0])
        self.assertEqual(db.await_args.args[1][:4],("receipt","gc:fake",42,10))
        self.assertIn("payment confirmed",m.reply_text.await_args.args[0])


if __name__=="__main__":
    unittest.main()
