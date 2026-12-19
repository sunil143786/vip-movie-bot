import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import sponsored_ads as ads


class ValidationTests(unittest.TestCase):
    def test_valid_request(self):
        self.assertEqual(ads.parse_request("3 | My Art Channel | https://example.com"),(3,"My Art Channel","https://example.com"))
        self.assertEqual(ads.parse_request("7|Art Channel|https://t.me/example_channel")[0],7)

    def test_invalid_request(self):
        for request in ("2|Title|https://example.com","1|X|https://example.com",
                        "1|Title|http://example.com","1|Title|https://localhost",
                        "1|Title|https://127.0.0.1","1|Title|https://example.com@evil.example",
                        "1|Title|https://example.com:8888","1|Title|https://example.com\\@evil.example",
                        "1|Title\nOther|https://example.com","1|Title|https://example.com/ bad"):
            with self.subTest(request=request), self.assertRaises(ValueError):
                ads.parse_request(request)


class PaymentTests(unittest.IsolatedAsyncioTestCase):
    def query(self,currency="XTR",payload="sponsor:12",amount=130):
        return SimpleNamespace(currency=currency,invoice_payload=payload,from_user=SimpleNamespace(id=42),
                               total_amount=amount,id="checkout-id",answer=AsyncMock())

    async def test_checkout_validates_and_reserves(self):
        db=AsyncMock(return_value=[(12,)])
        q=self.query()
        await ads.checkout(q,db)
        sql,args=db.await_args.args
        self.assertIn("state='approved'",sql)
        self.assertIn("charge IS NULL",sql)
        self.assertIn("uid=%s AND price=%s",sql)
        self.assertEqual(args,("checkout-id",12,42,130,"checkout-id",42))
        q.answer.assert_awaited_once_with(ok=True,error_message=None)

    async def test_wrong_currency_or_bad_payload_rejected_without_database(self):
        for q in (self.query(currency="INR"),self.query(payload="sponsor:bad")):
            db=AsyncMock()
            await ads.checkout(q,db)
            db.assert_not_awaited()
            self.assertFalse(q.answer.await_args.kwargs["ok"])

    async def test_unavailable_checkout_rejected(self):
        q=self.query()
        await ads.checkout(q,AsyncMock(return_value=[]))
        self.assertFalse(q.answer.await_args.kwargs["ok"])

    async def test_payment_only_activates_matching_reserved_order(self):
        db=AsyncMock(return_value=[(999,3)])
        p=SimpleNamespace(invoice_payload="sponsor:12",currency="XTR",total_amount=130,telegram_payment_charge_id="charge-id")
        m=SimpleNamespace(successful_payment=p,reply_text=AsyncMock())
        u=SimpleNamespace(effective_user=SimpleNamespace(id=42),effective_message=m)
        c=SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock()))
        with patch.object(ads.time,"time",return_value=123):
            await ads.paid(u,c,db,owner=1)
        sql,args=db.await_args.args
        self.assertIn("state='checkout' AND charge IS NULL",sql)
        self.assertIn("uid=%s AND price=%s",sql)
        self.assertEqual(args,("charge-id",123,12,42,130))
        self.assertIn("payment confirmed",m.reply_text.await_args.args[0])

    async def test_duplicate_payment_does_not_activate_or_notify_admin(self):
        p=SimpleNamespace(invoice_payload="sponsor:12",currency="XTR",total_amount=130,telegram_payment_charge_id="charge-id")
        m=SimpleNamespace(successful_payment=p,reply_text=AsyncMock())
        u=SimpleNamespace(effective_user=SimpleNamespace(id=42),effective_message=m)
        c=SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock()))
        await ads.paid(u,c,AsyncMock(return_value=[]),owner=1)
        c.bot.send_message.assert_not_awaited()
        self.assertIn("already processed",m.reply_text.await_args.args[0])

    async def test_non_admin_cannot_approve(self):
        m=SimpleNamespace(text="/adapprove 12",reply_text=AsyncMock())
        u=SimpleNamespace(effective_user=SimpleNamespace(id=42),effective_chat=SimpleNamespace(id=42,type="private"),effective_message=m)
        c=SimpleNamespace(args=["12"])
        db=AsyncMock()
        await ads.command(u,c,db,lambda uid:False,owner=1)
        db.assert_not_awaited()
        m.reply_text.assert_awaited_once_with("Admin only.")


if __name__ == "__main__":
    unittest.main()
