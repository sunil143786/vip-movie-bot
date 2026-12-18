import os
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from test_compat import bot
import media_stream
from aiohttp.test_utils import TestClient, TestServer


class SyncStatusTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.key="test_"+"a"*40
        self.env=patch.dict(os.environ,{"VIP_SYNC_SECRET":self.key})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.now=int(time.time())
        self.sql=AsyncMock(return_value=[(self.now+3600,self.now+600,False)])
        service=media_stream.StreamService(NS(),self.sql,101)
        self.client=TestClient(TestServer(media_stream.create_web_app(NS(),service,"test-webhook")))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def request(self,uid=202,key=None):
        return await self.client.post("/internal/vip-sync/v1/status",json={"uid":uid},
            headers={"Authorization":"Bearer "+(self.key if key is None else key)})

    async def test_authenticated_actual_expiries(self):
        res=await self.request()
        self.assertEqual(res.status,200)
        self.assertEqual(await res.json(),{"uid":202,"premium_until":self.now+3600,"verified_until":self.now+600})
        self.assertEqual(res.headers["Cache-Control"],"private, no-store")
        self.assertEqual(self.sql.await_args.args[1],(202,202,202))
        self.assertTrue(self.sql.await_args.args[0].startswith("SELECT"))

    async def test_expired_and_banned_not_granted(self):
        for row in ((self.now-1,self.now-1,False),(self.now+3600,self.now+600,True)):
            self.sql.return_value=[row]
            res=await self.request()
            self.assertEqual((await res.json())["premium_until"],0)
            res=await self.request()
            self.assertEqual((await res.json())["verified_until"],0)

    async def test_missing_bad_secret_and_invalid_uid(self):
        for value in ("", "wrong"):
            self.assertEqual((await self.request(key=value)).status,403)
        for uid in (False,0,-1,"202",2**52):
            self.assertEqual((await self.request(uid)).status,400)
        self.sql.assert_not_awaited()
        with patch.dict(os.environ,{"VIP_SYNC_SECRET":""}):
            self.assertEqual((await self.request()).status,404)

    async def test_database_failure_is_not_successful_status(self):
        self.sql.side_effect=RuntimeError("database unavailable")
        res=await self.request()
        self.assertEqual(res.status,503)
