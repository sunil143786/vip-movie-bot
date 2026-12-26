import unittest
from unittest.mock import AsyncMock
import verification_log as v

class VerificationLogTests(unittest.IsolatedAsyncioTestCase):
    def test_count_arguments_ist_and_identity(self):
        self.assertEqual(v.count_args("  Member   Name  ",42,66600),(1,"Member Name","42",66600))
        self.assertIn("FROM verified v",v.COUNT_CTE)
        self.assertIn("web_verification_summary.total+1",v.COUNT_CTE)
    async def test_empty_summary(self):
        db=AsyncMock(return_value=[])
        self.assertEqual(await v.summary(db,66600),{"today":0,"total":0,"latest":None})
    async def test_summary_only_website_and_midnight_reset(self):
        db=AsyncMock(return_value=[(1,3,7,"example","42",100000,110000)])
        result=await v.summary(db,100000)
        self.assertEqual(result,{"today":3,"total":7,"latest":{"username":"example","id":"42","verified_at":100000,"expiry":110000}})
        self.assertEqual((await v.summary(db,200000))["today"],0)
        self.assertIn("FROM web_verification_summary",db.await_args.args[0])
