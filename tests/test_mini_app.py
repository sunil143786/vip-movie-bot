import hashlib
import hmac
import json
import time
import unittest
from types import SimpleNamespace as NS
from urllib.parse import urlencode
from unittest.mock import AsyncMock
from aiohttp import web
from aiohttp.test_utils import TestClient,TestServer
import daily_quota as quota
import mini_app as app

TOKEN="test-bot-token"
def signed(uid=202,now=None):
    fields={"auth_date":str(int(time.time()) if now is None else now),"user":json.dumps({"id":uid}),"query_id":"test"}
    check="\n".join(k+"="+v for k,v in sorted(fields.items()))
    secret=hmac.new(b"WebAppData",TOKEN.encode(),hashlib.sha256).digest()
    fields["hash"]=hmac.new(secret,check.encode(),hashlib.sha256).hexdigest()
    return urlencode(fields)

class MiniAppTests(unittest.IsolatedAsyncioTestCase):
    def test_signature_age_and_duplicate(self):
        self.assertEqual(app.authenticate(signed(now=10000),TOKEN,10000),202)
        self.assertIsNone(app.authenticate(signed(now=10000),TOKEN,13601))
        self.assertIsNone(app.authenticate(signed(now=10000),TOKEN,9900))
        self.assertIsNone(app.authenticate(signed(now=10000)+"&user=x",TOKEN,10000))
        self.assertIsNone(app.authenticate(signed(now=10000),"wrong",10000))

    async def test_catalogue_returns_only_safe_metadata_and_quota(self):
        db=AsyncMock(side_effect=[[(False,False,True,False)],[(3,)],[(42,"Catalogue sample","video",100)]])
        mini=app.Catalogue(NS(username="JKTestBot"),db,[101],TOKEN)
        webapp=web.Application();mini.attach(webapp)
        async with TestClient(TestServer(webapp)) as client:
            page=await client.get("/app")
            self.assertEqual(page.status,200)
            self.assertIn("JK CINEMA",await page.text())
            self.assertIn("Content-Security-Policy",page.headers)
            failed=await client.post("/app/api/catalogue",json={"initData":"invalid"})
            self.assertEqual(failed.status,401);db.assert_not_awaited()
            resp=await client.post("/app/api/catalogue",json={"initData":signed(),"mode":"saved","q":"sample"})
            self.assertEqual(resp.status,200)
            data=await resp.json()
            self.assertEqual(data["remaining"],12)
            self.assertEqual(data["items"],[{"id":"42","title":"Catalogue sample","kind":"video","size":100}])
            self.assertEqual(db.await_args.args[1],(202,"%sample%",25,0))
            self.assertIn("w.uid=%s",db.await_args.args[0])

    async def test_blocked_and_vip_access(self):
        for blocked in (True,False):
            db=AsyncMock(side_effect=[[(blocked,False,True,True)],[]])
            mini=app.Catalogue(NS(username="JKTestBot"),db,[101],TOKEN)
            webapp=web.Application();mini.attach(webapp)
            async with TestClient(TestServer(webapp)) as client:
                resp=await client.post("/app/api/catalogue",json={"initData":signed()})
                self.assertEqual(resp.status,403 if blocked else 200)
                if not blocked:
                    data=await resp.json();self.assertTrue(data["unlimited"]);self.assertIsNone(data["remaining"])
                self.assertEqual(db.await_count,1 if blocked else 2)

class QuotaTests(unittest.IsolatedAsyncioTestCase):
    def test_ist_midnight(self):
        self.assertEqual(quota.day(66600-1),0)
        self.assertEqual(quota.day(66600),1)
    async def test_atomic_limit_and_refund(self):
        db=AsyncMock(side_effect=[[(15,)],[],[]])
        self.assertEqual(await quota.reserve(db,20,5),15)
        self.assertIsNone(await quota.reserve(db,20,5))
        self.assertIn("WHERE daily_file_quota.used<%s",db.await_args.args[0])
        self.assertEqual(db.await_args.args[1],(20,5,15))
        await quota.refund(db,20,5)
        self.assertEqual(db.await_args.args[1],(20,5))
