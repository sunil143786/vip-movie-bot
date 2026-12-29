import os
import unittest
from unittest.mock import Mock,AsyncMock,patch
from types import SimpleNamespace as NS
import mongo_features as mf
from mongo_stream import byte_range,media_headers,eligible
from fresh_web import card
from mongo_catalog import file_id

class FeaturesTests(unittest.IsolatedAsyncioTestCase):
    def test_price_explicit(self):
        s=NS(state=Mock())
        s.state.find_one.return_value={}
        with patch.dict(os.environ,{"VIP_STARS_PRICE":""}):self.assertEqual(mf.stars_price(s),30)
        s.state.find_one.return_value={"stars_month":75}
        self.assertEqual(mf.stars_price(s),75)
    def test_six_plans_and_quote(self):
        s=NS(state=Mock());s.state.find_one.return_value={}
        self.assertEqual([r[3] for r in mf.plans(s,"web")],[9,29,59,79,149,299])
        self.assertEqual([r[2] for r in mf.plans(s,"stars")],[7,30,60,90,180,365])
        payload,amount,days=mf.create_order(s,12,"year")
        self.assertEqual((amount,days),(300,365))
        token,label,days,price=mf.create_web_quote(s,"me","quarter")
        self.assertEqual((days,price),(90,79))
        quote=s.state.insert_one.call_args.args[0]
        self.assertEqual(quote["user"],"me")
        self.assertEqual(quote["plan"],"quarter")
        s.state.find_one.return_value=quote
        self.assertEqual(mf.web_quote(s,"me",token),quote)
        self.assertEqual(s.state.find_one.call_args.args[0]["user"],"me")
    def test_price_update_separate_currencies(self):
        s=NS(state=Mock());s.state.find_one.return_value={}
        mf.change_prices(s,"web",["month","45","31"])
        self.assertEqual(s.state.update_one.call_args.args[1]["$set"],{"web_price_month":45,"web_days_month":31})
    def test_independent_rupee_and_stars_prices(self):
        s=NS(state=Mock());s.state.find_one.return_value={"inr_price_week":21,"web_price_week":9,"stars_price_week":12}
        self.assertEqual(mf.plan(s,"web","week")[3],9)
        self.assertEqual(mf.plan(s,"inr","week")[3],21)
        self.assertEqual(mf.plan(s,"stars","week")[3],12)
        mf.change_prices(s,"inr",["week","25"])
        self.assertEqual(s.state.update_one.call_args.args[1]["$set"],{"inr_price_week":25})
    def test_receipt_approval_scopes(self):
        s=NS(state=Mock())
        with patch.object(mf,"grant_transaction",return_value=True) as grant:
            self.assertTrue(mf.approve_utr(s,"utr:test",True))
            grant.assert_called_once_with(s,"utr:test",{"web_user":{"$exists":True}})
        mf.reject_utr(s,"utr:test",False)
        self.assertEqual(s.state.update_one.call_args.args[0]["web_user"],{"$exists":False})
    def test_order_checks_currency_and_user(self):
        s=NS(state=Mock())
        self.assertFalse(mf.valid_order(s,1,"jk_"+"a"*22,75,"INR"))
        s.state.find_one.assert_not_called()
        s.state.find_one.return_value={"status":"pending"}
        self.assertTrue(mf.valid_order(s,1,"jk_"+"a"*22,75,"XTR"))
        query=s.state.find_one.call_args.args[0]
        self.assertEqual(query["uid"],1)
        self.assertEqual(query["price"],75)
    def test_bad_receipt(self):
        s=NS(state=Mock())
        self.assertIsNone(mf.submit_utr(s,"not a UTR",1))
        s.state.insert_one.assert_not_called()
    async def test_vip_bypass_and_free_gate(self):
        s=NS(state=Mock(),users=Mock(),active_vip=Mock())
        s.state.find_one.return_value={"verify_enabled":True}
        s.users.find_one.return_value=None
        s.active_vip.return_value=True
        with patch.dict(os.environ,{"ADMIN_ID":"999"}):
            self.assertIsNone(await mf.access_reason(s,NS(),123,{"access":"vip"}))
            s.active_vip.return_value=False
            self.assertEqual(await mf.access_reason(s,NS(),123,{"access":"vip"}),"vip")
            self.assertEqual(await mf.access_reason(s,NS(),123,{"access":"free"}),"verify")
    async def test_ban_wins(self):
        s=NS(state=Mock(),users=Mock(),active_vip=Mock(return_value=True))
        s.state.find_one.return_value={}
        s.users.find_one.return_value={"banned":True}
        with patch.dict(os.environ,{"ADMIN_ID":"999"}):
            self.assertEqual(await mf.access_reason(s,NS(),123,{"access":"vip"}),"banned")
    def test_range_and_headers(self):
        self.assertEqual(byte_range("bytes=10-19",100),(10,19,True))
        self.assertEqual(byte_range("bytes=-20",100),(80,99,True))
        with self.assertRaises(ValueError):byte_range("bytes=0-1,3-4",100)
        self.assertEqual(media_headers("file.mp4","video",100,10,19,True)["Content-Range"],"bytes 10-19/100")
        self.assertFalse(eligible("unknown.pdf","document",100))
    def test_browser_card(self):
        ident=file_id("sample")
        value=card({"_id":ident,"name":"Demo.mp4","kind":"video","file_size":300,"access":"free"},"example_bot",True)
        self.assertIn(f"/cinema/watch/{ident}",value)
        self.assertNotIn("file_id",value)

if __name__=="__main__":unittest.main()
