import unittest
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock
import developer_studio as s


class ValidationTests(unittest.TestCase):
    def test_examples(self):
        for kind,brief in s.EXAMPLES.items():
            self.assertEqual(s.parse_brief(kind+" | "+brief),(kind,brief))
        self.assertEqual(s.parse_quote(["12","150","2","days"]),(12,150,"2 days"))

    def test_invalid_requests(self):
        for value in ["wrong | An example brief", "logo|tiny", "voice|please use sk-abcdefghijklmnop12345",
                      "bot|token 123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef", "bot|postgresql://example"]:
            with self.subTest(value=value),self.assertRaises(ValueError):
                s.parse_brief(value)
        for args in [["12","0","2 days"],["12","-1","2 days"],["12","100000","2 days"],["12","150"]]:
            with self.subTest(args=args),self.assertRaises(ValueError):
                s.parse_quote(args)


class OrderTests(unittest.IsolatedAsyncioTestCase):
    def query(self, currency="XTR", payload="studio:12"):
        return Obj(currency=currency,invoice_payload=payload,from_user=Obj(id=43),total_amount=150,id="checkout",answer=AsyncMock())

    async def test_admin_permissions(self):
        m=Obj(text="/servicequote 12 150 2 days",reply_text=AsyncMock())
        u=Obj(effective_user=Obj(id=43),effective_chat=Obj(id=43,type="private"),effective_message=m)
        c=Obj(args=["12","150","2","days"])
        db=AsyncMock()
        await s.command(u,c,db,lambda _:False,owner=1)
        db.assert_not_awaited()
        m.reply_text.assert_awaited_once_with("Admin only.")

    async def test_checkout_binds_buyer_amount_and_reserves(self):
        db=AsyncMock(return_value=[(12,)])
        q=self.query()
        await s.checkout(q,db)
        query,args=db.await_args.args
        self.assertIn("uid=%s AND price=%s",query)
        self.assertIn("state='quoted'",query)
        self.assertIn("charge IS NULL",query)
        self.assertEqual(args,("checkout",12,43,150,"checkout",43))
        q.answer.assert_awaited_once_with(ok=True,error_message=None)

    async def test_checkout_rejects_wrong_currency_and_missing_order(self):
        q=self.query(currency="INR")
        db=AsyncMock()
        await s.checkout(q,db)
        db.assert_not_awaited()
        self.assertFalse(q.answer.await_args.kwargs["ok"])
        q=self.query()
        await s.checkout(q,AsyncMock(return_value=[]))
        self.assertFalse(q.answer.await_args.kwargs["ok"])

    async def test_paid_order_only(self):
        db=AsyncMock(return_value=[("logo","2 days")])
        payment=Obj(currency="XTR",invoice_payload="studio:12",total_amount=150,telegram_payment_charge_id="charge")
        m=Obj(successful_payment=payment,reply_text=AsyncMock())
        u=Obj(effective_message=m,effective_user=Obj(id=43))
        c=Obj(bot=Obj(send_message=AsyncMock()))
        await s.paid(u,c,db,1)
        query,args=db.await_args.args
        self.assertIn("state='checkout' AND charge IS NULL",query)
        self.assertEqual(args,("charge",12,43,150))
        c.bot.send_message.assert_awaited_once()
        self.assertIn("Payment confirmed",m.reply_text.await_args.args[0])
        db=AsyncMock(return_value=[])
        c.bot.send_message.reset_mock()
        await s.paid(u,c,db,1)
        c.bot.send_message.assert_not_awaited()

    async def test_delivery_requires_paid_and_admin_owned_file(self):
        source=Obj(from_user=Obj(id=1),photo=[object()],message_id=99)
        m=Obj(reply_to_message=source,chat_id=1,reply_text=AsyncMock())
        c=Obj(bot=Obj(copy_message=AsyncMock(return_value=Obj(message_id=100)),send_message=AsyncMock()))
        db=AsyncMock(return_value=[])
        await s.deliver(m,c,db,12,1)
        c.bot.copy_message.assert_not_awaited()
        db=AsyncMock(side_effect=[[(43,)],[]])
        await s.deliver(m,c,db,12,1)
        c.bot.copy_message.assert_awaited_once_with(chat_id=43,from_chat_id=1,message_id=99)
        self.assertIn("state='delivered'",db.await_args.args[0])
        db=AsyncMock()
        await s.deliver(m,c,db,12,2)
        db.assert_not_awaited()

    async def test_refund_uses_recorded_charge_and_waits_for_confirmation(self):
        m=Obj(reply_text=AsyncMock())
        c=Obj(bot=Obj(refund_star_payment=AsyncMock(return_value=True),send_message=AsyncMock()))
        db=AsyncMock(side_effect=[[(43,"charge")],[]])
        await s.refund(m,c,db,12)
        c.bot.refund_star_payment.assert_awaited_once_with(user_id=43,telegram_payment_charge_id="charge")
        self.assertIn("state='refunded'",db.await_args.args[0])
        c.bot.refund_star_payment.return_value=False
        db=AsyncMock(return_value=[(43,"charge")])
        await s.refund(m,c,db,12)
        self.assertEqual(db.await_count,1)
        self.assertIn("REFUND_PENDING",m.reply_text.await_args.args[0])


if __name__=="__main__":
    unittest.main()
