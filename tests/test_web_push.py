import asyncio
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock,patch,MagicMock
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding,PublicFormat
import web_push as p

def sample():
    return {"endpoint":"https://fcm.googleapis.com/fcm/send/sampleToken1234","keys":{
        "p256dh":p.b64(ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(Encoding.X962,PublicFormat.UncompressedPoint)),
        "auth":p.b64(b"x"*16)}}

class PushTests(unittest.IsolatedAsyncioTestCase):
    def test_endpoint_validation(self):
        self.assertTrue(p.validate_subscription(sample()))
        for url in ("http://fcm.googleapis.com/fcm/send/sampleToken1234","https://fcm.googleapis.com.evil.test/fcm/send/sampleToken1234","https://fcm.googleapis.com@evil.test/fcm/send/sampleToken1234","https://fcm.googleapis.com/fcm/send/sampleToken1234?x=1","https://127.0.0.1/fcm/send/sampleToken1234"):
            data=sample();data["endpoint"]=url;self.assertIsNone(p.validate_subscription(data))
        data=sample();data["keys"]["auth"]="bad";self.assertIsNone(p.validate_subscription(data))
    async def test_keys_persist_and_subscribe_starts_at_latest(self):
        keys=p.make_keys()
        db=AsyncMock(side_effect=[[],[],[keys],[(sample()["endpoint"],)]])
        service=p.PushService(db,"https://example.test")
        self.assertEqual(await service.keys(),keys)
        self.assertEqual(await service.keys(),keys)
        self.assertEqual(db.await_count,3)
        self.assertTrue(await service.subscribe({"id":7},"digest",sample()))
        sql,args=db.await_args.args
        self.assertIn("SELECT MAX(id)",sql)
        self.assertIn("expires>%s",sql)
        self.assertEqual(args[1:3],(7,"digest"))
    async def test_send_only_to_active_and_mark_success(self):
        sub=sample();row=(sub["endpoint"],sub["keys"]["p256dh"],sub["keys"]["auth"],"digest",42)
        db=AsyncMock(side_effect=[[row],[(1,)],[]])
        service=p.PushService(db,"https://example.test");service._keys=p.make_keys()
        with patch.object(p,"send_one",return_value=201) as send:
            await service.run_once()
            send.assert_called_once()
        self.assertIn("FOR UPDATE OF p SKIP LOCKED",db.await_args_list[0].args[0])
        self.assertIn("last_movie_id=GREATEST",db.await_args.args[0])
        self.assertEqual(db.await_args.args[1],(42,sub["endpoint"],"digest"))
    async def test_skip_revoked_session(self):
        sub=sample();row=(sub["endpoint"],sub["keys"]["p256dh"],sub["keys"]["auth"],"digest",42)
        db=AsyncMock(side_effect=[[row],[]]);service=p.PushService(db,"https://example.test");service._keys=p.make_keys()
        with patch.object(p,"send_one") as send:
            await service.run_once();send.assert_not_called()
    def test_vapid_sender_uses_real_key_and_metadata_only(self):
        try:import pywebpush
        except ImportError:self.skipTest("pywebpush dependency not installed")
        private,public=p.make_keys();sub=sample()
        with patch.object(pywebpush,"webpush",return_value=NS(status_code=201)) as call:
            code=p.send_one(sub["endpoint"],sub["keys"]["p256dh"],sub["keys"]["auth"],private,"https://example.test")
            self.assertEqual(code,201)
            self.assertEqual(call.call_args.kwargs["data"],'{"kind": "new_upload"}')
            self.assertEqual(call.call_args.kwargs["vapid_claims"]["sub"],"https://example.test/cinema")
            self.assertIsNotNone(call.call_args.kwargs["vapid_private_key"])
