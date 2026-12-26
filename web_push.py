"""Opt-in browser Web Push for automatic new catalogue upload notifications."""
import asyncio
import base64
import json
import logging
import re
import time
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding,PrivateFormat,PublicFormat,NoEncryption

ELIGIBLE="file_id IS NOT NULL AND file_id<>'' AND kind IN ('video','document') AND file_size>0"

def setup(sql):
    sql("CREATE TABLE IF NOT EXISTS web_push_keys (id INTEGER PRIMARY KEY CHECK(id=1), private_key TEXT NOT NULL, public_key TEXT NOT NULL)")
    sql("CREATE TABLE IF NOT EXISTS web_push_subscriptions (endpoint TEXT PRIMARY KEY, account_id BIGINT NOT NULL REFERENCES web_accounts(id) ON DELETE CASCADE, session_digest TEXT NOT NULL REFERENCES web_sessions(digest) ON DELETE CASCADE, p256dh TEXT NOT NULL, auth TEXT NOT NULL, last_movie_id BIGINT NOT NULL DEFAULT 0, next_retry BIGINT NOT NULL DEFAULT 0)")
    sql("CREATE INDEX IF NOT EXISTS web_push_session ON web_push_subscriptions(session_digest)")
    sql("CREATE INDEX IF NOT EXISTS web_push_pending ON web_push_subscriptions(next_retry,last_movie_id)")

def b64(data):
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")

def unb64(value):
    if not isinstance(value,str) or not re.fullmatch(r"[A-Za-z0-9_-]+",value):raise ValueError("invalid key")
    return base64.urlsafe_b64decode(value+"="*((-len(value))%4))

def validate_endpoint(endpoint):
    if not isinstance(endpoint,str) or len(endpoint)>2200:return False
    try:
        url=urlsplit(endpoint)
        if url.scheme!="https" or url.query or url.fragment:return False
        if url.netloc=="fcm.googleapis.com":
            return bool(re.fullmatch(r"/(?:fcm/send|wp)/[A-Za-z0-9_:~.-]{10,2000}",url.path))
        if url.netloc=="updates.push.services.mozilla.com":
            return bool(re.fullmatch(r"/wpush/v2/[A-Za-z0-9_~-]{10,2000}",url.path))
    except ValueError:pass
    return False

def validate_subscription(value):
    if not isinstance(value,dict) or not validate_endpoint(value.get("endpoint")):return None
    keys=value.get("keys")
    if not isinstance(keys,dict):return None
    p256dh=keys.get("p256dh");auth=keys.get("auth")
    try:
        if not isinstance(p256dh,str) or not isinstance(auth,str) or len(p256dh)>100 or len(auth)>30:return None
        point=unb64(p256dh);secret=unb64(auth)
        if len(point)!=65 or len(secret)!=16:return None
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(),point)
    except (ValueError,TypeError):return None
    return value["endpoint"],p256dh,auth

def make_keys():
    key=ec.generate_private_key(ec.SECP256R1())
    return (b64(key.private_bytes(Encoding.DER,PrivateFormat.PKCS8,NoEncryption())),
            b64(key.public_key().public_bytes(Encoding.X962,PublicFormat.UncompressedPoint)))

def send_one(endpoint,p256dh,auth,private,base):
    """Send generic news through authorized browser push endpoints, never follow redirects."""
    if not validate_endpoint(endpoint):return 410
    import requests
    from pywebpush import webpush,WebPushException
    from py_vapid import Vapid
    class NoRedirect(requests.Session):
        def request(self,*args,**kwargs):
            kwargs["allow_redirects"]=False
            return super().request(*args,**kwargs)
    try:
        with NoRedirect() as session:
            response=webpush(subscription_info={"endpoint":endpoint,"keys":{"p256dh":p256dh,"auth":auth}},
                data=json.dumps({"kind":"new_upload"}),vapid_private_key=Vapid.from_der(private.encode("ascii")),
                vapid_claims={"sub":base+"/cinema"},ttl=3600,timeout=8,requests_session=session)
            return int(response.status_code)
    except WebPushException as exc:
        return int(exc.response.status_code) if exc.response is not None else 503
    except Exception:
        return 503

class PushService:
    def __init__(self,db,base):
        self.db,self.base=db,base
        self._keys=None
        self._lock=asyncio.Lock()
        self.task=None

    async def keys(self):
        async with self._lock:
            if self._keys is None:
                rows=await self.db("SELECT private_key,public_key FROM web_push_keys WHERE id=1")
                if not rows:
                    private,public=make_keys()
                    await self.db("INSERT INTO web_push_keys(id,private_key,public_key) VALUES (1,%s,%s) ON CONFLICT(id) DO NOTHING",(private,public))
                    rows=await self.db("SELECT private_key,public_key FROM web_push_keys WHERE id=1")
                if not rows:raise RuntimeError("Push key setup unavailable")
                self._keys=tuple(rows[0])
            return self._keys

    async def subscribe(self,acct,session_digest,subscription):
        valid=validate_subscription(subscription)
        if not valid:return False
        endpoint,p256dh,auth=valid
        # Same endpoint can move to the current signed-in account only after
        # a valid permission-bearing browser subscription is provided.
        rows=await self.db("INSERT INTO web_push_subscriptions(endpoint,account_id,session_digest,p256dh,auth,last_movie_id) "
            "SELECT %s,%s,%s,%s,%s,COALESCE((SELECT MAX(id) FROM catalogue WHERE "+ELIGIBLE+"),0) "
            "WHERE EXISTS(SELECT 1 FROM web_sessions WHERE digest=%s AND account_id=%s AND expires>%s) "
            "ON CONFLICT(endpoint) DO UPDATE SET account_id=EXCLUDED.account_id,session_digest=EXCLUDED.session_digest,"
            "p256dh=EXCLUDED.p256dh,auth=EXCLUDED.auth,last_movie_id=CASE WHEN web_push_subscriptions.account_id=EXCLUDED.account_id "
            "THEN web_push_subscriptions.last_movie_id ELSE EXCLUDED.last_movie_id END,next_retry=CASE WHEN web_push_subscriptions.account_id=EXCLUDED.account_id THEN web_push_subscriptions.next_retry ELSE 0 END RETURNING endpoint",
            (endpoint,acct["id"],session_digest,p256dh,auth,session_digest,acct["id"],int(time.time())))
        return bool(rows)

    async def unsubscribe(self,acct,endpoint):
        if not validate_endpoint(endpoint):return False
        await self.db("DELETE FROM web_push_subscriptions WHERE endpoint=%s AND account_id=%s",(endpoint,acct["id"]))
        return True

    async def run_once(self):
        now=int(time.time())
        # Only eligible files and still-valid, nonrestricted website sessions.
        # Claim a bounded batch with a retry lease to handle multiple instances.
        rows=await self.db("WITH latest AS (SELECT COALESCE(MAX(id),0) AS mid FROM catalogue WHERE "+ELIGIBLE+"), "
            "pending AS (SELECT p.endpoint,l.mid FROM web_push_subscriptions p CROSS JOIN latest l JOIN web_sessions s ON s.digest=p.session_digest "
            "JOIN web_accounts a ON a.id=p.account_id WHERE s.expires>%s AND NOT a.disabled "
            "AND NOT EXISTS(SELECT 1 FROM banned_users b WHERE b.uid=a.telegram_uid) "
            "AND (s.owner_passcode_hash IS NULL OR EXISTS(SELECT 1 FROM web_owner_passcodes k WHERE k.owner_uid=a.telegram_uid AND k.password_hash=s.owner_passcode_hash)) "
            "AND p.last_movie_id<l.mid AND p.next_retry<=%s ORDER BY p.next_retry,p.endpoint LIMIT 40 FOR UPDATE OF p SKIP LOCKED) "
            "UPDATE web_push_subscriptions p SET next_retry=%s FROM pending r WHERE p.endpoint=r.endpoint "
            "RETURNING p.endpoint,p.p256dh,p.auth,p.session_digest,r.mid",(now,now,now+180))
        if not rows:return
        private,_=await self.keys()
        slots=asyncio.Semaphore(8)
        async def deliver(row):
            endpoint,p256dh,auth,session,mid=row
            async with slots:
                # Recheck revocation before each actual send.
                active=await self.db("SELECT 1 FROM web_push_subscriptions p JOIN web_sessions s ON s.digest=p.session_digest JOIN web_accounts a ON a.id=p.account_id "
                    "WHERE p.endpoint=%s AND p.session_digest=%s AND s.expires>%s AND NOT a.disabled AND NOT EXISTS(SELECT 1 FROM banned_users b WHERE b.uid=a.telegram_uid) "
                    "AND (s.owner_passcode_hash IS NULL OR EXISTS(SELECT 1 FROM web_owner_passcodes k WHERE k.owner_uid=a.telegram_uid AND k.password_hash=s.owner_passcode_hash))",(endpoint,session,int(time.time())))
                if not active:return
                status=await asyncio.to_thread(send_one,endpoint,p256dh,auth,private,self.base)
                if status in (404,410):
                    await self.db("DELETE FROM web_push_subscriptions WHERE endpoint=%s AND session_digest=%s",(endpoint,session))
                elif 200<=status<300:
                    await self.db("UPDATE web_push_subscriptions SET last_movie_id=GREATEST(last_movie_id,%s),next_retry=0 WHERE endpoint=%s AND session_digest=%s",(mid,endpoint,session))
                else:
                    await self.db("UPDATE web_push_subscriptions SET next_retry=%s WHERE endpoint=%s AND session_digest=%s",(int(time.time())+300,endpoint,session))
        await asyncio.gather(*(deliver(row) for row in rows))

    async def loop(self):
        while True:
            await asyncio.sleep(45)
            try:await self.run_once()
            except asyncio.CancelledError:raise
            except Exception:logging.warning("Website push delivery temporarily unavailable")

    async def start(self,application):
        self.task=asyncio.create_task(self.loop())

    async def stop(self,application):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task,return_exceptions=True)
            self.task=None
