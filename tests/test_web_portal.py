import asyncio
import unittest
from unittest.mock import AsyncMock
from types import SimpleNamespace as NS
from aiohttp import web
from aiohttp.test_utils import TestClient,TestServer
import web_portal as p

BASE="https://example.test"
class PortalTests(unittest.IsolatedAsyncioTestCase):
    def test_password_hash(self):
        hashed=p.password_hash("long-password")
        self.assertNotIn("long-password",hashed)
        self.assertTrue(p.check_password("long-password",hashed))
        self.assertFalse(p.check_password("wrong",hashed))
        self.assertNotEqual(hashed,p.password_hash("long-password"))
    async def test_register_and_public_page(self):
        db=AsyncMock(side_effect=[[(42,)],[]])
        portal=p.Portal(NS(),db,BASE,None)
        app=web.Application();portal.attach(app)
        async with TestClient(TestServer(app)) as client:
            page=await client.get("/cinema")
            self.assertEqual(page.status,200)
            page_text=await page.text()
            self.assertIn("Telegram is not required",page_text)
            self.assertIn("CREATE NEW ACCOUNT →",page_text)
            self.assertIn("Already have an account? LOGIN",page_text)
            self.assertIn("rahul_2026",page_text)
            self.assertIn('autocomplete="new-password"',page_text)
            self.assertIn('id="push-notifications"',page_text)
            self.assertIn('id="login" class="login-panel cinema-entry" hidden',page_text)
            self.assertIn('id="session-loading"',page_text)
            self.assertIn('id="session-retry"',page_text)
            self.assertIn('class="session-loading compact-session"',page_text)
            self.assertNotIn('royal-splash-brand',page_text)
            self.assertNotIn('/cinema/royal-splash-192.png',page_text)
            manifest=await client.get("/cinema/manifest.webmanifest")
            manifest_data=await manifest.json()
            for icon in manifest_data["icons"]:
                asset=await client.get(icon["src"])
                self.assertEqual(asset.status,200)
                self.assertEqual(asset.content_type,"image/png")
                from io import BytesIO
                from PIL import Image
                with Image.open(BytesIO(await asset.read())) as image:
                    size=int(icon["sizes"].split("x")[0])
                    self.assertEqual(image.size,(size,size))

            self.assertIn("DOWNLOAD ANDROID APP",page_text)
            self.assertIn("https://github.com/sunil143786/vip-movie-bot/releases/download/jk-cinema-android-v1.0/JK-Cinema.apk",page_text)
            self.assertNotIn("X-Robots-Tag",page.headers)
            sitemap=await client.get("/sitemap.xml");self.assertIn(BASE+"/cinema",await sitemap.text())
            robots=await client.get("/robots.txt");self.assertIn("Disallow: /webdownload/",await robots.text())
            fail=await client.post("/cinema/auth",json={"action":"register","username":"sample","password":"long-password"})
            self.assertEqual(fail.status,403);db.assert_not_awaited()
            r=await client.post("/cinema/auth",headers={"Origin":BASE},json={"action":"register","username":"sample","password":"long-password"})
            self.assertEqual(r.status,200);cookie=r.headers["Set-Cookie"]
            self.assertIn("HttpOnly",cookie);self.assertIn("Secure",cookie);self.assertIn("SameSite=Lax",cookie)
            self.assertNotIn("long-password",str(db.await_args_list))
    async def test_download_denied_and_quota_grant_is_atomic(self):
        db=AsyncMock(side_effect=[[("sample.mp4","authorized-fid","video",100)],[]])
        portal=p.Portal(NS(),db,BASE,NS())
        account={"id":7}
        resp=await portal.download(account,{"id":"42"})
        self.assertEqual(resp.status,403);self.assertIn("daily_file_quota.used<%s",db.await_args.args[0])
        self.assertIn("web_download_grants",db.await_args.args[0])
        self.assertEqual(db.await_args.args[1].count("authorized-fid"),1)
    async def test_website_link_and_admin_payment(self):
        db=AsyncMock(return_value=[(7,)])
        self.assertTrue(await p.link_account(db,202,"a"*43))
        self.assertIn("GREATEST(members.expiry",db.await_args.args[0])
        self.assertIn("LEAST(15",db.await_args.args[0])
        await p.review_payment(db,12,True)
        self.assertIn("FOR UPDATE OF p,a",db.await_args.args[0])
        self.assertIn("web_account_id",db.await_args.args[0])
    async def test_site_plans_have_actual_independent_prices(self):
        db=AsyncMock(side_effect=[[("month",99,45)],[],[]])
        portal=p.Portal(NS(),db,BASE,None)
        reply=await portal.plans({"id":7})
        import json
        result=json.loads(reply.text)
        self.assertEqual(result["plans"],[{"id":"month","label":"45 days","price":99,"days":45}])
    async def test_website_plan_update_is_independent(self):
        db=AsyncMock(return_value=[(99,30)])
        result=await p.set_web_price(db,["month","99"])
        self.assertIn("Bot prices unchanged",result)
        self.assertIn("UPDATE web_plan_prices",db.await_args.args[0])
        self.assertEqual(db.await_args.args[1],(99,"month"))
        db.reset_mock()
        result=await p.set_web_price(db,["month","99","30"])
        self.assertEqual(db.await_args.args[1],(99,30,"month"))

    async def test_account_cookie_and_access(self):
        portal=p.Portal(NS(),AsyncMock(return_value=[(7,"sample",202,0,99,False,123456,False)]),BASE,None)
        acct=await portal.account(NS(cookies={p.COOKIE:"a"*43}))
        self.assertEqual(acct["quota_uid"],202)
        self.assertEqual(acct["expiry"],123456)
        self.assertIsNone(await portal.account(NS(cookies={})))

    async def test_profile_counts_distinct_signed_in_and_active(self):
        import json
        db=AsyncMock(side_effect=[[(False,12,False,3)],[(20,11,4)]])
        portal=p.Portal(NS(),db,BASE,None)
        portal.owner_id=202
        reply=await portal.profile({"username":"sample","uid":202,"expiry":0,"verified":0,"quota_uid":202})
        result=json.loads(reply.text)
        self.assertEqual(result["owner_stats"],{"registered":20,"signed_in":11,"online":4})
        self.assertEqual(result["remaining"],12)

    async def test_initial_profile_defers_owner_counts_without_changing_access(self):
        import json
        db=AsyncMock(return_value=[(True,12,False,4)])
        portal=p.Portal(NS(),db,BASE,None);portal.owner_id=202
        acct={"username":"owner","uid":202,"expiry":0,"verified":0,"quota_uid":202}
        result=json.loads((await portal.profile(acct,initial=True)).text)
        self.assertEqual(result["remaining"],11)
        self.assertFalse(result["verified"])
        self.assertFalse(result["vip"])
        self.assertEqual(result["owner_stats"],{"registered":None,"signed_in":None,"online":None})
        self.assertTrue(result["owner_stats_deferred"])
        db.assert_awaited_once()
        self.assertIn("daily_file_quota",db.await_args.args[0])
        result=json.loads((await portal.profile(dict(acct,uid=203),initial=True)).text)
        self.assertNotIn("owner_stats",result)

    async def test_media_grant_returns_both_routes_with_same_token(self):
        import json
        db=AsyncMock(side_effect=[[("sample.mp4","allowed-fid","video",100)],[("granted",)]])
        stream=NS(transfer=AsyncMock(return_value=web.Response(text="media")))
        portal=p.Portal(NS(),db,BASE,stream)
        reply=await portal.download({"id":7},{"id":"42"})
        self.assertEqual(reply.status,200)
        result=json.loads(reply.text)
        self.assertEqual(result["url"].split("/")[-1],result["stream_url"].split("/")[-1])
        app=web.Application();portal.attach(app)
        async with TestClient(TestServer(app)) as c:
            result_stream=await c.get(result["stream_url"])
            self.assertEqual(result_stream.status,200)
            self.assertEqual(stream.transfer.await_args.kwargs["authorize"],portal.authorize)
            page=await c.get("/cinema")
            self.assertIn("media-src 'self'",page.headers["Content-Security-Policy"])

    async def test_owner_only_website_premium_mode(self):
        import json
        db=AsyncMock(return_value=[(True,)])
        portal=p.Portal(NS(),db,BASE,None);portal.owner_id=123
        owner={"uid":123,"id":1,"blocked":False}
        member={"uid":55,"id":2,"blocked":False}
        for acct in (member,dict(owner,blocked=True)):
            response=await portal.owner_premium_mode(acct,{"premium_enabled":False})
            self.assertEqual(response.status,403)
        self.assertEqual((await portal.owner_premium_mode(owner,{"premium_enabled":"off"})).status,400)
        db.assert_not_awaited()
        response=await portal.owner_premium_mode(owner,{"premium_enabled":False})
        self.assertEqual(json.loads(response.text),{"premium_enabled":False,"free_mode":True})
        self.assertEqual(db.await_args.args[1],(True,True))
        db.return_value=[(False,)]
        response=await portal.owner_premium_mode(owner,{"premium_enabled":True})
        self.assertEqual(json.loads(response.text),{"premium_enabled":True,"free_mode":False})
        self.assertEqual(db.await_args.args[1],(False,False))
        self.assertIn("DELETE FROM web_download_grants",db.await_args.args[0])

    async def test_free_mode_no_quota_or_verification(self):
        import json
        db=AsyncMock(side_effect=[[(True,12,True,0)]])
        portal=p.Portal(NS(),db,BASE,None)
        reply=await portal.profile({"username":"sample","uid":None,"expiry":0,"verified":0,"quota_uid":-7})
        result=json.loads(reply.text)
        self.assertTrue(result["free_mode"])
        self.assertTrue(result["verified"])
        self.assertIsNone(result["remaining"])
        self.assertFalse(result["payment"])
        db=AsyncMock(return_value=[(False,)])
        self.assertFalse(await p.set_free_mode(db,False))
        self.assertIn("DELETE FROM web_download_grants",db.await_args.args[0])

    async def test_bulk_web_prices_use_bot_order_without_touching_durations(self):
        rows=[("week",21,7),("month",41,45),("2month",81,60),("quarter",149,90),("6month",349,180),("year",599,365)]
        db=AsyncMock(return_value=rows)
        result=await p.set_web_price(db,["21","41","81","149","349","599"])
        db.assert_awaited_once()
        sql,params=db.await_args.args
        self.assertIn("INSERT INTO web_plan_prices",sql)
        self.assertIn("DO UPDATE SET price=EXCLUDED.price RETURNING",sql)
        self.assertEqual(params,("week",21,7,"month",41,30,"2month",81,60,"quarter",149,90,"6month",349,180,"year",599,365))
        self.assertIn("₹41 • 45 days",result)
        self.assertIn("Bot prices unchanged",result)
        db.reset_mock()
        result=await p.set_web_price(db,["21","oops","81","149","349","599"])
        self.assertIn("Invalid",result)
        db.assert_not_awaited()

    async def test_owner_stats_not_returned_to_other_accounts(self):
        import json
        for uid in (None,203):
            db=AsyncMock(side_effect=[[(False,12,False,3)]])
            portal=p.Portal(NS(),db,BASE,None)
            portal.owner_id=202
            reply=await portal.profile({"username":"member","uid":uid,"expiry":0,"verified":0,"quota_uid":uid or -7})
            result=json.loads(reply.text)
            self.assertNotIn("owner_stats",result)
            self.assertNotIn("registered",result)
            self.assertNotIn("signed_in",result)
            self.assertNotIn("online",result)
            self.assertEqual(db.await_count,1)

    async def test_premium_reset_preview_is_read_only(self):
        db=AsyncMock(return_value=[(3,2)])
        self.assertEqual(await p.premium_reset_preview(db),(3,2))
        db.assert_awaited_once()
        self.assertTrue(db.await_args.args[0].startswith("SELECT"))

    async def test_premium_reset_scopes_linked_and_local_and_keeps_payments(self):
        db=AsyncMock(return_value=[(3,2,4)])
        self.assertEqual(await p.reset_all_website_premium(db),(3,2,4))
        db.assert_awaited_once()
        statement,params=db.await_args.args
        self.assertIn("UPDATE web_accounts a SET vip_expiry=0",statement)
        self.assertNotIn("UPDATE members",statement)
        self.assertNotIn("DELETE FROM members",statement)
        self.assertIn("vip_reset_expiry=CASE",statement)
        self.assertIn("DELETE FROM web_download_grants g USING reset",statement)
        self.assertNotIn("payment_requests",statement)
        self.assertEqual(params[0],params[1])

    async def test_linked_reset_is_enforced_in_account_and_media_grants(self):
        db=AsyncMock(return_value=[(7,"sample",202,0,99,False,0,False)])
        portal=p.Portal(NS(),db,BASE,None)
        account=await portal.account(NS(cookies={p.COOKIE:"a"*43}))
        self.assertEqual(account["expiry"],0)
        self.assertIn("CASE WHEN m.expiry=a.vip_reset_expiry THEN 0",db.await_args.args[0])
        db=AsyncMock(side_effect=[[("sample.mp4","authorized-fid","video",100)],[]])
        portal=p.Portal(NS(),db,BASE,NS())
        await portal.download({"id":7},{"id":"42"})
        self.assertEqual(db.await_args.args[0].count("m.expiry<>a.vip_reset_expiry"),2)


    async def test_owner_passcode_set_stores_hash_and_revokes_existing_sessions(self):
        code="PrivatePasscode82!x"
        db=AsyncMock()
        await p.set_owner_passcode(db,202,code)
        sql,params=db.await_args.args
        self.assertEqual(params[0],202)
        self.assertNotIn(code,params)
        self.assertTrue(p.check_password(code,params[1]))
        self.assertIn("ON CONFLICT(owner_uid) DO UPDATE",sql)
        self.assertIn("DELETE FROM web_sessions",sql)
        db.reset_mock()
        with self.assertRaises(ValueError):await p.set_owner_passcode(db,202,"1234")
        db.assert_not_awaited()

    async def test_owner_login_reusable_passcode_issues_secure_linked_session(self):
        code="PrivatePasscode82!x"
        hashed=p.password_hash(code)
        db=AsyncMock(side_effect=[[(hashed,)],[(42,)],[(hashed,)],[(42,)],[(hashed,)]])
        portal=p.Portal(NS(),db,BASE,None)
        portal.owner_id=202
        app=web.Application();portal.attach(app)
        body={"action":"owner","code":code}
        async with TestClient(TestServer(app)) as c:
            fail=await c.post("/cinema/auth",json=body)
            self.assertEqual(fail.status,403)
            db.assert_not_awaited()
            reply=await c.post("/cinema/auth",headers={"Origin":BASE},json=body)
            self.assertEqual(reply.status,200)
            cookie=reply.headers["Set-Cookie"]
            self.assertIn("HttpOnly",cookie);self.assertIn("Secure",cookie)
            sql,params=db.await_args.args
            self.assertIn("SELECT owner_uid FROM web_owner_passcodes",sql)
            self.assertIn("ON CONFLICT(telegram_uid)",sql)
            self.assertIn("INSERT INTO web_sessions",sql)
            self.assertEqual(params[:2],(202,hashed))
            replay=await c.post("/cinema/auth",headers={"Origin":BASE},json=body)
            self.assertEqual(replay.status,200)
            bad=await c.post("/cinema/auth",headers={"Origin":BASE},json={"action":"owner","code":"WrongPasscode456!x"})
            self.assertEqual(bad.status,401)
            self.assertNotIn("Set-Cookie",bad.headers)

    async def test_owner_reauth_revokes_existing_browser_session(self):
        db=AsyncMock(return_value=[])
        portal=p.Portal(NS(),db,BASE,None)
        app=web.Application();portal.attach(app)
        raw="x"*43
        async with TestClient(TestServer(app)) as c:
            body={"action":"owner_reauth"}
            fail=await c.post("/cinema/auth",json=body,headers={"Cookie":p.COOKIE+"="+raw})
            self.assertEqual(fail.status,403);db.assert_not_awaited()
            reply=await c.post("/cinema/auth",json=body,headers={"Origin":BASE,"Cookie":p.COOKIE+"="+raw})
            self.assertEqual(reply.status,200)
            self.assertIn("Max-Age=0",reply.headers["Set-Cookie"])
            self.assertIn("DELETE FROM web_sessions WHERE digest=%s",db.await_args.args[0])
            self.assertEqual(db.await_args.args[1],(p.digest(raw),))

    async def test_eight_character_custom_owner_passcode(self):
        db=AsyncMock()
        code="Ab3dE9xQ"
        self.assertTrue(p.valid_owner_passcode(code))
        self.assertFalse(p.valid_owner_passcode("12345678"))
        self.assertFalse(p.valid_owner_passcode("Ab3dE9x"))
        await p.set_owner_passcode(db,202,code)
        self.assertTrue(p.check_password(code,db.await_args.args[1][1]))

    async def test_verification_notifies_only_when_token_consumed(self):
        db=AsyncMock(side_effect=[[(7,"sample",None,0,0,False,None,False)],[(7,)]])
        portal=p.Portal(NS(),db,BASE,None)
        request=NS(cookies={p.COOKIE:"a"*43},match_info={"token":"b"*43})
        with self.assertRaises(web.HTTPSeeOther) as result:
            await portal.verification_return(request)
        self.assertEqual(result.exception.location,"/cinema")
        sql=db.await_args.args[0]
        self.assertIn("RETURNING a.id,v.hours",sql)
        self.assertIn("SELECT id,'verification',hours",sql)
        self.assertIn("web_verification_summary.total+1",sql)
        self.assertIn("FROM verified v",sql)
        db=AsyncMock(side_effect=[[(7,"sample",None,0,0,False,None,False)],[]])
        portal=p.Portal(NS(),db,BASE,None)
        with self.assertRaises(web.HTTPSeeOther) as result:
            await portal.verification_return(request)
        self.assertEqual(result.exception.location,"/cinema?verification=expired")

    async def test_notifications_are_account_scoped_and_payment_only_after_approval(self):
        import json
        db=AsyncMock(return_value=[("verification",24),("payment",30)])
        portal=p.Portal(NS(),db,BASE,None)
        result=json.loads((await portal.notices({"id":7})).text)
        self.assertEqual(result["items"],[{"kind":"verification","duration":24},{"kind":"payment","duration":30}])
        self.assertIn("DELETE FROM web_notices WHERE account_id=%s",db.await_args.args[0])
        self.assertEqual(db.await_args.args[1][0],7)
        await p.review_payment(db,12,True)
        self.assertIn("SELECT web_account_id,'payment',days",db.await_args.args[0])
        await p.review_payment(db,12,False)
        self.assertNotIn("web_notices",db.await_args.args[0])

    async def test_google_verification_file_public_exact_contents(self):
        portal=p.Portal(NS(),AsyncMock(),BASE,None)
        app=web.Application();portal.attach(app)
        async with TestClient(TestServer(app)) as c:
            response=await c.get("/google30b31ce5c2f0cbaa.html")
            self.assertEqual(response.status,200)
            self.assertEqual(await response.read(),b"google-site-verification: google30b31ce5c2f0cbaa.html")
            portal.db.assert_not_awaited()

    async def test_title_search_and_continue_are_account_scoped(self):
        db=AsyncMock(return_value=[(42,"Sample.mp4","video",100,20,100,None,True)])
        portal=p.Portal(NS(),db,BASE,None)
        result=await portal.catalogue({"id":9},{"mode":"continue","q":"Sample"})
        self.assertEqual(result.status,200)
        sql,args=db.await_args.args
        self.assertIn("w.account_id=%s",sql)
        self.assertIn("w.position_seconds>0",sql)
        self.assertIn("c.name ILIKE %s",sql)
        self.assertEqual(args[0],9)
        self.assertIn("%sample%",args)

    async def test_history_and_progress_are_account_scoped(self):
        db=AsyncMock(return_value=[])
        portal=p.Portal(NS(),db,BASE,None)
        await portal.catalogue({"id":9},{"mode":"history"})
        sql,args=db.await_args.args
        self.assertIn("h.account_id=%s",sql);self.assertEqual(args[:2],(9,9))
        token="x"*43
        db.side_effect=[[(42,"fid",p.digest("fid"))],[]]
        result=await portal.save_progress({"id":9},{"token":token,"position":20,"duration":100})
        self.assertEqual(result.status,200)
        self.assertEqual(db.await_args.args[1][0],9)
        self.assertIn("ON CONFLICT(account_id,movie_id)",db.await_args.args[0])
        db.reset_mock();db.side_effect=None;db.return_value=[]
        self.assertEqual((await portal.save_progress({"id":9},{"token":token,"position":200,"duration":100})).status,400)
        db.assert_not_awaited()
        self.assertEqual((await portal.save_progress({"id":9},{"token":token,"position":20,"duration":100})).status,403)

    async def test_owner_dashboard_and_support_privacy(self):
        db=AsyncMock(return_value=[])
        portal=p.Portal(NS(),db,BASE,None);portal.owner_id=202
        member={"id":7,"uid":101};owner={"id":8,"uid":202}
        self.assertEqual((await portal.owner_dashboard(member)).status,403)
        self.assertEqual((await portal.support(member,{},"support_threads")).status,403)
        self.assertEqual((await portal.support(member,{"account_id":"8"},"support_read")).status,403)
        db.assert_not_awaited()
        self.assertEqual((await portal.support(member,{"message":"Help please"},"support_send")).status,200)
        self.assertEqual(db.await_args.args[1][:3],(7,False,"Help please"))
        self.assertEqual((await portal.support(member,{},"support_read")).status,200)
        self.assertEqual(db.await_args.args[1][:4],(7,7,False,202))
        self.assertIn("SET is_read=TRUE",db.await_args.args[0])
        db.side_effect=[[(1,)],[]]
        self.assertEqual((await portal.support(owner,{"account_id":"7","message":"Happy to help"},"support_send")).status,200)
        self.assertEqual(db.await_args.args[1][:3],(7,True,"Happy to help"))

    async def test_live_support_unread_scope_and_presence(self):
        import json
        db=AsyncMock(return_value=[(3,)])
        portal=p.Portal(NS(),db,BASE,None);portal.owner_id=202
        owner={"id":8,"uid":202};member={"id":7,"uid":101}
        value=json.loads((await portal.support(member,{},"support_status")).text)
        self.assertEqual(value["unread"],3)
        self.assertEqual(db.await_args.args[1],(7,))
        self.assertIn("from_owner AND account_id",db.await_args.args[0])
        await portal.support(owner,{},"support_status")
        self.assertIn("NOT from_owner",db.await_args.args[0])
        db.return_value=[(None,None,None,None,True)]
        value=json.loads((await portal.support(member,{},"support_read")).text)
        self.assertEqual(value,{"messages":[],"peer_online":True})
        db.return_value=[(9,True,"Hi",123,True)]
        value=json.loads((await portal.support(member,{},"support_read")).text)
        self.assertEqual(value["messages"][0]["message"],"Hi")
        self.assertEqual(db.await_args.args[1][:4],(7,7,False,202))
        db.side_effect=[[(1,)],[(10,False,"Help",124,True)]]
        value=json.loads((await portal.support(owner,{"account_id":"7"},"support_read")).text)
        self.assertEqual(value["messages"][0]["id"],"10")
        self.assertEqual(db.await_args.args[1][:4],(7,7,True,7))

    async def test_owner_payment_list_private_and_paginated(self):
        import json
        db=AsyncMock(return_value=[(12,"sample",99,30,"123456789012","pending",True,False)]*31)
        portal=p.Portal(NS(),db,BASE,None);portal.owner_id=202
        for account in ({"id":7,"uid":101},{"id":8,"uid":202,"blocked":True}):
            self.assertEqual((await portal.owner_payments(account,{},"owner_payments")).status,403)
            self.assertEqual((await portal.owner_payments(account,{"payment_id":"12","decision":"approve","payment_verified":True},"owner_review_payment")).status,403)
        db.assert_not_awaited()
        owner={"id":8,"uid":202}
        self.assertEqual((await portal.owner_payments(owner,{"status":"all"},"owner_payments")).status,400)
        self.assertEqual((await portal.owner_payments(owner,{"offset":True},"owner_payments")).status,400)
        response=await portal.owner_payments(owner,{"status":"pending","offset":30},"owner_payments")
        result=json.loads(response.text)
        self.assertEqual(len(result["payments"]),30);self.assertTrue(result["more"])
        self.assertEqual(result["payments"][0],{"id":"12","username":"sample","price":99,"days":30,"utr":"123456789012","status":"pending","linked":True,"disabled":False})
        sql,args=db.await_args.args
        self.assertIn("JOIN web_accounts a ON a.id=p.web_account_id",sql)
        self.assertEqual(args,("pending",30))

    async def test_owner_payment_review_reuses_atomic_website_approval(self):
        import json
        db=AsyncMock(return_value=[(7,)])
        portal=p.Portal(NS(),db,BASE,None);portal.owner_id=202
        owner={"id":8,"uid":202}
        for payload in ({"payment_id":"12","decision":"approve"},{"payment_id":"12","decision":"approve","payment_verified":"true"},{"payment_id":"0","decision":"reject"},{"payment_id":"12","decision":"invalid"}):
            self.assertEqual((await portal.owner_payments(owner,payload,"owner_review_payment")).status,400)
        db.assert_not_awaited()
        approved=await portal.owner_payments(owner,{"payment_id":"12","decision":"approve","payment_verified":True},"owner_review_payment")
        self.assertEqual(json.loads(approved.text),{"ok":True,"status":"approved"})
        self.assertIn("FOR UPDATE OF p,a",db.await_args.args[0]);self.assertIn("p.status='pending'",db.await_args.args[0])
        self.assertIn("web_notices",db.await_args.args[0])
        rejected=await portal.owner_payments(owner,{"payment_id":"13","decision":"reject"},"owner_review_payment")
        self.assertEqual(json.loads(rejected.text),{"ok":True,"status":"rejected"})
        self.assertIn("web_account_id IS NOT NULL",db.await_args.args[0])
        self.assertNotIn("members",db.await_args.args[0])
        db.return_value=[]
        self.assertEqual((await portal.owner_payments(owner,{"payment_id":"12","decision":"approve","payment_verified":True},"owner_review_payment")).status,409)

    async def test_music_page_separate_and_private(self):
        portal=p.Portal(NS(),AsyncMock(),BASE,None)
        portal.account=AsyncMock(return_value={"id":7,"blocked":False})
        app=web.Application();portal.attach(app)
        async with TestClient(TestServer(app)) as c:
            page=await c.get("/cinema")
            self.assertIn('href="/cinema/music"',await page.text())
            music=await c.get("/cinema/music")
            self.assertEqual(music.status,200)
            body=await music.text()
            self.assertIn("JK MUSIC",body);self.assertIn('href="/cinema"',body)
            self.assertIn(p.digest("music-state:7"),body)
            self.assertNotIn("MUSIC_ACCOUNT_KEY",body)
            self.assertIn("RESUME SONG",body)
            portal.account.return_value={"id":8,"blocked":False}
            other=await c.get("/cinema/music")
            self.assertIn(p.digest("music-state:8"),await other.text())
            self.assertIn("frame-src https://www.youtube-nocookie.com",music.headers["Content-Security-Policy"])
            self.assertEqual(music.headers["Referrer-Policy"],"strict-origin-when-cross-origin")
            self.assertNotIn("Latest uploads",body)
            portal.account.return_value=None
            response=await c.get("/cinema/music",allow_redirects=False)
            self.assertEqual(response.status,303)
            self.assertEqual((await c.get("/cinema/music/library")).status,401)
            self.assertEqual((await c.get("/cinema/music/media/missing")).status,401)

    async def test_music_authorized_catalogue_search_and_download_gate(self):
        import json,tempfile
        from pathlib import Path
        from unittest.mock import patch
        portal=p.Portal(NS(),AsyncMock(),BASE,None)
        portal.account=AsyncMock(return_value={"id":7,"blocked":False,"expiry":0,"verified":9999999999})
        portal.access=AsyncMock(return_value=(False,True,24,True,False))
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);folder=root/"music_library";folder.mkdir()
            (folder/"test.mp3").write_bytes(b"test fixture bytes")
            (folder/"manifest.json").write_text(json.dumps([
              {"id":"demo","file":"test.mp3","title":"Test track","artist":"Original artist","album":"Test movie","language":"Hindi","authorized":True,"download":False},
              {"id":"not-authorized","file":"test.mp3","title":"Not authorized","authorized":False},
              {"id":"unsafe","file":"../test.mp3","title":"Unsafe","authorized":True}]))
            with patch.object(p,"ROOT",root):
                app=web.Application();portal.attach(app)
                async with TestClient(TestServer(app)) as c:
                    response=await c.get("/cinema/music/library?q=Test+movie&language=Hindi")
                    data=await response.json()
                    self.assertEqual(data["total"],1);self.assertEqual(data["matches"],1)
                    self.assertNotIn("path",data["tracks"][0]);self.assertFalse(data["tracks"][0]["download"])
                    result=await c.get("/cinema/music/media/demo",headers={"Range":"bytes=0-3"})
                    self.assertEqual(result.status,206);self.assertEqual(await result.read(),b"test")
                    self.assertEqual((await c.get("/cinema/music/media/demo?download=1")).status,403)
                    self.assertEqual((await c.get("/cinema/music/media/not-authorized")).status,404)
                    portal.account.return_value["verified"]=0
                    self.assertEqual((await c.get("/cinema/music/media/demo")).status,403)

    async def test_youtube_search_metadata_only_and_cached(self):
        import json
        from unittest.mock import patch,MagicMock
        portal=p.Portal(NS(),AsyncMock(),BASE,None)
        portal.account=AsyncMock(return_value={"id":7,"blocked":False})
        response=MagicMock(status_code=200)
        response.json.return_value={"items":[{"id":{"videoId":"a"*11},"snippet":{"title":"Test &amp; Song","channelTitle":"Test channel","thumbnails":{"medium":{"url":"https://i.ytimg.com/vi/aaaaaaaaaaa/mqdefault.jpg"}}}},{"id":{"videoId":"bad"},"snippet":{"title":"bad","channelTitle":"bad"}}]}
        client=AsyncMock();client.get.return_value=response
        context=MagicMock();context.__aenter__=AsyncMock(return_value=client);context.__aexit__=AsyncMock(return_value=False)
        request=NS(query={"mode":"search","q":"sample","language":"Bhojpuri"})
        with patch.dict("os.environ",{"YOUTUBE_API_KEY":"test-private-key"}),patch.object(p.httpx,"AsyncClient",return_value=context):
            result=await portal.music_youtube(request)
            self.assertEqual(json.loads(result.text),{"videos":[{"id":"a"*11,"title":"Test & Song","channel":"Test channel","thumbnail":"https://i.ytimg.com/vi/aaaaaaaaaaa/mqdefault.jpg"}]})
            args,kwargs=client.get.await_args
            self.assertEqual(args[0],"https://www.googleapis.com/youtube/v3/search")
            self.assertEqual(kwargs["params"]["videoEmbeddable"],"true")
            self.assertEqual(kwargs["params"]["q"],"sample Bhojpuri song")
            self.assertNotIn("key",kwargs["params"]);self.assertEqual(kwargs["headers"]["x-goog-api-key"],"test-private-key")
            self.assertNotIn("test-private-key",result.text)
            await portal.music_youtube(request);client.get.assert_awaited_once()
            portal.account.return_value={"id":7,"blocked":True}
            self.assertEqual((await portal.music_youtube(request)).status,403)

    async def test_youtube_trending_filters_nonembeddable(self):
        import json
        from unittest.mock import patch,MagicMock
        portal=p.Portal(NS(),AsyncMock(),BASE,None)
        portal.account=AsyncMock(return_value={"id":7,"blocked":False})
        response=MagicMock(status_code=200)
        response.json.return_value={"items":[{"id":"a"*11,"status":{"embeddable":True},"snippet":{"title":"Sample","channelTitle":"Channel"}},{"id":"b"*11,"status":{"embeddable":False},"snippet":{"title":"Unavailable","channelTitle":"Channel"}}]}
        client=AsyncMock();client.get.return_value=response
        context=MagicMock();context.__aenter__=AsyncMock(return_value=client);context.__aexit__=AsyncMock(return_value=False)
        with patch.dict("os.environ",{"YOUTUBE_API_KEY":"test-private-key"}),patch.object(p.httpx,"AsyncClient",return_value=context):
            result=await portal.music_youtube(NS(query={"mode":"trending"}))
            self.assertEqual(len(json.loads(result.text)["videos"]),1)
            self.assertEqual(client.get.await_args.kwargs["params"]["chart"],"mostPopular")
            self.assertEqual(client.get.await_args.kwargs["params"]["regionCode"],"IN")
            self.assertEqual(client.get.await_args.kwargs["params"]["videoCategoryId"],"10")
        with patch.dict("os.environ",{"YOUTUBE_API_KEY":""}):
            self.assertEqual((await portal.music_youtube(NS(query={}))).status,503)

    async def test_concurrent_youtube_searches_share_fetch_and_cached_results_are_fast(self):
        from unittest.mock import patch,MagicMock
        import time
        portal=p.Portal(NS(),AsyncMock(),BASE,None)
        portal.account=AsyncMock(return_value={"id":7,"blocked":False})
        started=asyncio.Event();release=asyncio.Event()
        response=MagicMock(status_code=200)
        response.json.return_value={"items":[]}
        async def slow_get(*args,**kwargs):
            started.set();await release.wait();return response
        client=AsyncMock();client.get.side_effect=slow_get
        context=MagicMock();context.__aenter__=AsyncMock(return_value=client);context.__aexit__=AsyncMock(return_value=False)
        portal.youtube_cache[("trending",)]=(time.monotonic()+60,[])
        request=NS(query={"mode":"search","q":"sample"})
        with patch.dict("os.environ",{"YOUTUBE_API_KEY":"test-private-key"}),patch.object(p.httpx,"AsyncClient",return_value=context):
            first=asyncio.create_task(portal.music_youtube(request))
            await asyncio.wait_for(started.wait(),1)
            second=asyncio.create_task(portal.music_youtube(request))
            try:
                cached=await asyncio.wait_for(portal.music_youtube(NS(query={"mode":"trending"})),1)
                self.assertEqual(cached.status,200)
                self.assertEqual(client.get.await_count,1)
                first.cancel()
                with self.assertRaises(asyncio.CancelledError):await first
            finally:release.set()
            result=await asyncio.wait_for(second,1)
            self.assertEqual(result.status,200)
            self.assertEqual(client.get.await_count,1)
            self.assertEqual(len(portal.youtube_search_times),1)
            self.assertFalse(portal.youtube_inflight)

    async def test_latest_catalogue_limits_before_account_progress_join(self):
        db=AsyncMock(return_value=[(42,"Sample.mp4","video",100,20,100,None,True)])
        portal=p.Portal(NS(),db,BASE,None)
        result=await portal.catalogue({"id":9},{"mode":"latest","q":"Sample","offset":24})
        self.assertEqual(result.status,200)
        sql,args=db.await_args.args
        self.assertIn("WITH page AS MATERIALIZED",sql)
        self.assertLess(sql.index("LIMIT %s OFFSET %s"),sql.index("LEFT JOIN web_watch_progress"))
        self.assertEqual(args,("%sample%",25,24,9))
        self.assertIn("w.source_file_id=c.file_id",sql)
        self.assertIn("/cinema/thumbnail/42",result.text)

    def test_media_versions_parse_quality_language_and_release(self):
        a="[Channel] Example (2024) Hindi English 720p.mkv"
        b="Example.2024.1080p.English.mkv"
        self.assertEqual(p.media_variant_key(a),p.media_variant_key(b))
        self.assertNotEqual(p.media_variant_key(a),p.media_variant_key("Example.2025.1080p.mkv"))
        self.assertEqual(p.media_labels(a),("720p",["Hindi","English"]))
        self.assertEqual(p.media_labels("Hindi Medium (2017) 4K.mkv"),("2160p",[]))
        self.assertEqual(p.media_labels("Example S02E01 1080p Dual Audio.mkv"),("1080p",["Dual audio"]))
        self.assertIsNone(p.media_variant_key("Example S02E01-E05.mkv"))

    async def test_movie_versions_do_not_mix_release_years_or_similar_titles(self):
        import json
        row=lambda i,n:(i,n,"video",100,0,0,None,False)
        current=row(10,"Example.2024.Hindi.720p.mkv")
        db=AsyncMock(side_effect=[[current],[current,row(11,"Example 2024 English 1080p.mkv"),
            row(12,"Example 2025 English 1080p.mkv"),row(13,"Example Extra 2024 1080p.mkv")]])
        portal=p.Portal(NS(),db,BASE,None)
        result=json.loads((await portal.media_versions({"id":9},{"id":"10"})).text)
        self.assertEqual([i["id"] for i in result["items"]],["10","11"])
        self.assertEqual(result["items"][1]["languages"],["English"])
        self.assertEqual(db.await_args.args[1],(9,"%example%","%2024%",501))

    async def test_season_batch_includes_episode_versions_only_for_same_series_and_season(self):
        import json
        row=lambda i,n:(i,n,"video",100,0,0,None,False)
        current=row(10,"Example.S02E03.720p.Hindi.mkv")
        db=AsyncMock(side_effect=[[current],[current,row(11,"Example.S02E03.1080p.mkv"),
             row(12,"Example.S02E01.720p.mkv"),row(13,"Example.S01E03.720p.mkv"),
             row(14,"Example Extra.S02E04.720p.mkv"),row(15,"Example.S02E01-E03.mkv")]])
        portal=p.Portal(NS(),db,BASE,None)
        result=json.loads((await portal.media_versions({"id":9},{"id":"10"},True)).text)
        self.assertEqual([i["id"] for i in result["items"]],["12","10","11"])
        self.assertEqual(result["season"],2)
        self.assertEqual(db.await_args.args[1],(9,"%example%",2,5001))
        self.assertIn("IS NOT NULL",db.await_args.args[0])

    def test_series_filename_tags(self):
        for name,expected in (
            ("[Channel] Example.S01E03.720p.mkv",(1,3)),
            ("Example Season 2 Episode 4.mkv",(2,4)),
            ("Example S01E04-E06.mkv",(1,None)),
            ("Example Episode 20.mkv",(0,20)),
            ("Example S01 Complete.mkv",(1,None)),
            ("Example 2026 1080p.mkv",(None,None)),
        ):
            self.assertEqual(p.series_tags(name),expected,name)
        self.assertEqual(p.series_identity("[Channel] Example.S01E03.mkv"),("example",))

    async def test_series_title_groups_existing_files_and_all_seasons(self):
        import json
        rows=[(42,"Example.S01E01.720p.mkv","video",100,0,0,None,True),
              (43,"Example.S01E01.1080p.mkv","video",200,0,0,None,False),
              (44,"Example.S02E03.mkv","video",300,0,0,None,False)]
        db=AsyncMock(side_effect=[rows,rows,[(1,1,2),(2,1,1),(None,0,1)]])
        portal=p.Portal(NS(),db,BASE,None)
        result=json.loads((await portal.catalogue({"id":9},{"mode":"latest","q":"Example"})).text)
        self.assertEqual(result["series_season"],-1)
        self.assertEqual(result["seasons"],[{"season":1,"episodes":1,"files":2},
            {"season":2,"episodes":1,"files":1},{"season":-2,"episodes":0,"files":1}])
        self.assertEqual([x["id"] for x in result["items"]],["42","43","44"])
        self.assertEqual([x["episode"] for x in result["items"]],[1,1,3])
        self.assertIn("ORDER BY season_no NULLS LAST,episode_no NULLS LAST",db.await_args_list[1].args[0])
        self.assertEqual(db.await_args_list[1].args[1],("%example%",25,0,9))

    async def test_series_season_filter_paginates_beyond_latest_limit(self):
        import json
        row=(42,"Example S02E03.mkv","video",100,0,0,None,False)
        db=AsyncMock(return_value=[row]*25)
        portal=p.Portal(NS(),db,BASE,None)
        result=json.loads((await portal.catalogue({"id":9},{"mode":"latest","q":"Example","series_season":2,"offset":600})).text)
        self.assertTrue(result["more"])
        self.assertEqual(len(result["items"]),24)
        self.assertIn("WHERE season_no=%s",db.await_args.args[0])
        self.assertEqual(db.await_args.args[1],("%example%",2,25,600,9))

    async def test_next_episode_requires_same_title_and_consecutive_number(self):
        import json
        row=lambda i,name:(i,name,"video",100,0,0,None,False)
        db=AsyncMock(side_effect=[[("Example.S01E01.720p.mkv",)],
            [row(5,"Example Extra.S01E02.mkv"),row(6,"Example.S02E02.mkv"),
             row(7,"Example.S01E03.mkv"),row(8,"Example.S01E02.1080p.mkv"),
             row(9,"Example.S01E02.720p.mkv")]])
        portal=p.Portal(NS(),db,BASE,None)
        result=json.loads((await portal.next_episode({"id":9},{"id":"42"})).text)
        self.assertEqual(result["item"]["id"],"9")
        self.assertEqual(result["item"]["episode"],2)
        self.assertEqual(db.await_args.args[1],(9,"%example%",1,2))
        db.side_effect=[[("Example.S01E01.mkv",)],[row(8,"Example.S01E03.mkv")]]
        result=json.loads((await portal.next_episode({"id":9},{"id":"42"})).text)
        self.assertIsNone(result["item"])

    def test_smart_search_title_phrases_and_numbers(self):
        names=["[Channel] King (2025) 720p Hindi.mkv","Pathaan 2023 Hindi 1080p.mkv",
               "Chandu Champion 2024 720p.mkv","Harry Potter 2001.mkv"]
        for query,title in (("kign","king"),("pathan","pathaan"),("chandu champin","chandu champion"),("harry pottr","harry potter")):
            self.assertEqual(p.smart_search_phrases(query.split(),names)[0],title)
        self.assertEqual(p.smart_search_phrases(["kign","2026"],names),(None,[]))
        self.assertEqual(p.smart_search_phrases(["zzqz"],names),(None,[]))
        self.assertIn("%king%",p.smart_search_patterns(["kign"]))
        self.assertTrue(all(len(x.strip("%"))>=3 for x in p.smart_search_patterns(["pathan"])))

    async def test_smart_search_exact_match_never_runs_fallback(self):
        row=(42,"King.mp4","video",100,0,0,None,False)
        db=AsyncMock(return_value=[row]);portal=p.Portal(NS(),db,BASE,None)
        result=await portal.catalogue({"id":9},{"mode":"latest","q":"King"})
        self.assertEqual(result.status,200)
        self.assertNotIn("corrected_query",result.text);db.assert_awaited_once()

    async def test_smart_search_correction_reuses_normal_catalogue(self):
        import json
        row=(42,"King (2025) 720p.mp4","video",100,0,0,None,False)
        db=AsyncMock(side_effect=[[],[(row[1],0.5)],[row]])
        portal=p.Portal(NS(),db,BASE,None)
        result=json.loads((await portal.catalogue({"id":9},{"mode":"latest","q":"Kign"})).text)
        self.assertEqual(result["corrected_query"],"king")
        self.assertEqual(result["items"][0]["id"],"42")
        queries=db.await_args_list
        self.assertIn("word_similarity",queries[1].args[0])
        self.assertIn("c.name %%> %s",queries[1].args[0])
        self.assertEqual(queries[2].args[1],("%king%",25,0,9))
        self.assertIn("c.file_size>0",queries[1].args[0])

    async def test_smart_search_fallback_without_pg_trgm(self):
        import json
        row=(42,"Pathaan 2023.mp4","video",100,0,0,None,False)
        db=AsyncMock(side_effect=[[],RuntimeError("extension unavailable"),[(row[1],)],[row]])
        portal=p.Portal(NS(),db,BASE,None)
        result=json.loads((await portal.catalogue({"id":9},{"mode":"latest","q":"Pathan"})).text)
        self.assertEqual(result["corrected_query"],"pathaan")
        self.assertIn("ILIKE ANY",db.await_args_list[2].args[0])
        self.assertGreater(portal.smart_trgm_retry_at,0)

    async def test_smart_search_ambiguous_names_suggest_not_auto_correct(self):
        import json
        db=AsyncMock(side_effect=[[],[("Kite 2024.mp4",0.8),("Kitey 2024.mp4",0.8)]])
        portal=p.Portal(NS(),db,BASE,None)
        # A close tie must present choices, not select an unrelated title.
        portal.smart_search=AsyncMock(return_value=(None,["kite","kitey"]))
        result=json.loads((await portal.catalogue({"id":9},{"mode":"latest","q":"kitx"})).text)
        self.assertEqual(result["items"],[])
        self.assertEqual(result["suggestions"],["kite","kitey"])
        self.assertNotIn("corrected_query",result)
        db.assert_awaited_once()
        self.assertEqual(p.smart_search_phrases(["bast"],["Best 2024.mp4","Bust 2024.mp4"])[0],None)

    async def test_attached_thumbnail_authenticated_and_cached(self):
        from io import BytesIO
        from PIL import Image
        out=BytesIO();Image.new("RGB",(64,48),"red").save(out,format="PNG")
        fid="thumb_file_id_1234"
        bot=NS(get_file=AsyncMock(return_value=NS(file_size=len(out.getvalue()),download_as_bytearray=AsyncMock(return_value=out.getvalue()))))
        db=AsyncMock(return_value=[(fid,)])
        portal=p.Portal(bot,db,BASE,None)
        portal.account=AsyncMock(return_value={"id":7,"blocked":False})
        portal.access=AsyncMock(return_value=(False,True,24,True,False))
        request=NS(match_info={"movie":"42"})
        result=await portal.thumbnail(request)
        self.assertEqual(result.content_type,"image/jpeg")
        self.assertEqual(result.body[:2],b"\xff\xd8")
        await portal.thumbnail(request)
        self.assertEqual(bot.get_file.await_count,1)
        self.assertEqual(db.await_args.args[1],(42,))
        portal.account.return_value=None
        with self.assertRaises(web.HTTPForbidden):
            await portal.thumbnail(request)
        portal.account.return_value={"id":7,"blocked":False}
        portal.access.return_value=(True,True,24,True,False)
        with self.assertRaises(web.HTTPForbidden):
            await portal.thumbnail(request)

    async def test_missing_thumbnail_does_not_fetch_movie(self):
        bot=NS(get_file=AsyncMock())
        portal=p.Portal(bot,AsyncMock(return_value=[(None,)]),BASE,None)
        portal.account=AsyncMock(return_value={"id":7,"blocked":False})
        portal.access=AsyncMock(return_value=(False,True,24,True,False))
        with self.assertRaises(web.HTTPNotFound):
            await portal.thumbnail(NS(match_info={"movie":"42"}))
        bot.get_file.assert_not_awaited()

    async def test_live_verification_is_owner_only(self):
        import json
        db=AsyncMock(return_value=[])
        portal=p.Portal(NS(),db,BASE,None);portal.owner_id=202
        portal.body=AsyncMock(return_value={"action":"owner_verification"})
        portal.account=AsyncMock(return_value={"id":7,"uid":101,"blocked":False})
        req=NS(cookies={p.COOKIE:"a"*43})
        self.assertEqual((await portal.api(req)).status,403)
        self.assertEqual(db.await_count,1) # session heartbeat only
        portal.account.return_value={"id":8,"uid":202,"blocked":False}
        result=await portal.api(req)
        self.assertEqual(json.loads(result.text),{"today":0,"total":0,"latest":None})
        self.assertIn("FROM web_verification_summary",db.await_args.args[0])

    async def test_install_assets(self):
        portal=p.Portal(NS(),AsyncMock(),BASE,None)
        app=web.Application();portal.attach(app)
        async with TestClient(TestServer(app)) as c:
            page=await c.get("/cinema")
            self.assertIn("manifest-src 'self'",page.headers["Content-Security-Policy"])
            self.assertNotIn("Smart Filters",await page.text())
            manifest=await c.get("/cinema/manifest.webmanifest")
            self.assertEqual(manifest.status,200)
            self.assertEqual((await manifest.json(content_type=None))["start_url"],"/cinema")
            worker=await c.get("/cinema/sw.js")
            self.assertEqual(worker.headers["Service-Worker-Allowed"],"/cinema")
            self.assertIn("showNotification",await worker.text())
            for n in (192,512):
                icon=await c.get(f"/cinema/icon-{n}.png")
                self.assertEqual(icon.content_type,"image/png")
                self.assertTrue((await icon.read()).startswith(b"\x89PNG"))

    async def test_external_player_uses_existing_grant_and_session(self):
        import json
        token="x"*43
        db=AsyncMock(side_effect=[[("sample.mkv","fid","document",100,p.digest("fid"))],[(12345,)]])
        portal=p.Portal(NS(),db,BASE,NS())
        response=await portal.external_player({"id":7},{"token":token},"session-digest")
        self.assertEqual(response.status,200)
        result=json.loads(response.text)
        self.assertRegex(result["url"],r"^/externalmedia/[A-Za-z0-9_-]{43}/video\.mkv$")
        sql,args=db.await_args.args
        self.assertIn("g.account_id=%s",sql);self.assertIn("s.digest=%s",sql)
        self.assertIn("LEAST(g.expires,s.expires",sql)
        self.assertEqual(args[2:5],(p.digest(token),7,"session-digest"))
        self.assertNotIn("daily_file_quota",sql)
        db.reset_mock();db.side_effect=None;db.return_value=[]
        self.assertEqual((await portal.external_player({"id":7},{"token":token},"session-digest")).status,403)
        self.assertEqual(db.await_count,1)

    async def test_external_authorization_rechecks_revocation_and_access(self):
        token="b"*43
        row=(7,"member",None,9999999999,0,False,None,False,"sample.mkv","fid","document",100,p.digest("fid"))
        db=AsyncMock(return_value=[row])
        portal=p.Portal(NS(),db,BASE,NS())
        portal.access=AsyncMock(return_value=(False,True,24,True,False))
        req=NS(match_info={"token":token})
        self.assertEqual(await portal.authorize_external(req),("sample.mkv","fid","document",100))
        sql,args=db.await_args.args
        self.assertIn("JOIN web_sessions",sql);self.assertIn("g.expires>%s",sql);self.assertEqual(args[0],p.digest(token))
        portal.access.return_value=(True,True,24,True,False)
        with self.assertRaises(web.HTTPForbidden):await portal.authorize_external(req)
        db.return_value=[]
        with self.assertRaises(web.HTTPNotFound):await portal.authorize_external(req)

    async def test_external_endpoint_uses_own_authorizer(self):
        stream=NS(transfer=AsyncMock(return_value=web.Response(text="media")))
        portal=p.Portal(NS(),AsyncMock(),BASE,stream)
        app=web.Application();portal.attach(app)
        async with TestClient(TestServer(app)) as client:
            response=await client.get("/externalmedia/"+"a"*43+"/video.mkv")
            self.assertEqual(response.status,200)
            self.assertEqual(stream.transfer.await_args.kwargs["authorize"],portal.authorize_external)

    async def test_seek_cache_exact_ranges_and_cancelled_reader(self):
        import media_stream as m
        payload=b"A"*m.CHUNK+b"B"*m.CHUNK+b"tail"
        calls=[]
        async def stream_media(fid,offset,limit):
            calls.append((fid,offset,limit))
            for i in range(offset,offset+limit):yield payload[i*m.CHUNK:(i+1)*m.CHUNK]
        svc=m.StreamService(NS(),AsyncMock(),1)
        client=NS(stream_media=stream_media)
        first=b"".join([x async for x in svc.cached_range(client,"fid","fid",len(payload),m.CHUNK-5,m.CHUNK+7)])
        self.assertEqual(first,payload[m.CHUNK-5:m.CHUNK+8])
        again=b"".join([x async for x in svc.cached_range(client,"fid","fid",len(payload),m.CHUNK+2,m.CHUNK+5)])
        self.assertEqual(again,b"BBBB");self.assertEqual(len(calls),1)
        tail=b"".join([x async for x in svc.cached_range(client,"fid","fid",len(payload),2*m.CHUNK, len(payload)-1)])
        self.assertEqual(tail,b"tail");self.assertEqual(len(calls),2)
        ended=asyncio.Event()
        async def slow():
            try:await asyncio.sleep(60)
            finally:ended.set()
        with self.assertRaises(asyncio.CancelledError):
            await m.while_connected(NS(transport=None),slow())
        self.assertTrue(ended.is_set())

    async def test_real_range_transfer_returns_correct_seek_bytes(self):
        import media_stream as m
        payload=b"abcdefghijklmnopqrstuvwxyz"
        async def generate(fid,offset,limit):
            yield payload
        svc=m.StreamService(NS(),AsyncMock(),1)
        svc.get_client=AsyncMock(return_value=NS(stream_media=generate))
        authorize=AsyncMock(return_value=("sample.mp4","fid","video",len(payload)))
        app=web.Application()
        async def transfer(request):return await svc.transfer(request,authorize=authorize)
        app.router.add_get("/test",transfer)
        async with TestClient(TestServer(app)) as client:
            head=await client.head("/test")
            self.assertEqual(head.status,200)
            self.assertEqual(head.headers["Accept-Ranges"],"bytes")
            for start,end in [(4,8),(15,20)]:
                response=await client.get("/test",headers={"Range":f"bytes={start}-{end}"})
                self.assertEqual(response.status,206)
                self.assertEqual(response.headers["Content-Range"],f"bytes {start}-{end}/{len(payload)}")
                self.assertEqual(await response.read(),payload[start:end+1])
        self.assertEqual(len(svc.chunk_cache),1)
        self.assertEqual(authorize.await_count,3)

    async def test_direct_logout_button_and_revocation(self):
        db=AsyncMock(return_value=[])
        portal=p.Portal(NS(),db,BASE,None)
        portal.account=AsyncMock(return_value={"id":7,"blocked":False})
        app=web.Application();portal.attach(app)
        token="x"*43
        async with TestClient(TestServer(app)) as client:
            page=await client.get("/cinema")
            self.assertIn('id="logout"',await page.text())
            result=await client.post("/cinema/api",json={"action":"logout"},headers={"Origin":BASE,"Cookie":p.COOKIE+"="+token})
            self.assertEqual(result.status,200)
            self.assertIn("Max-Age=0",result.headers["Set-Cookie"])
            self.assertIn("DELETE FROM web_sessions",db.await_args.args[0])
            self.assertEqual(db.await_args.args[1],(p.digest(token),))

    async def test_live_library_count_uses_catalogue_eligibility_and_cache(self):
        import json
        db=AsyncMock(return_value=[(12345,)])
        portal=p.Portal(NS(),db,BASE,None)
        result=json.loads((await portal.library_count()).text)
        self.assertEqual(result,{"files":12345})
        self.assertIn("file_size>0",db.await_args.args[0])
        self.assertIn("kind IN ('video','document')",db.await_args.args[0])
        db.return_value=[(12346,)]
        self.assertEqual(json.loads((await portal.library_count()).text),{"files":12345})
        self.assertEqual(db.await_count,1)
        portal.library_count_cache=(0,12345)
        self.assertEqual(json.loads((await portal.library_count()).text),{"files":12346})

    async def test_persistent_dc_session_is_reused_for_multiple_seeks(self):
        import media_stream as m
        try:
            from pyrogram import raw
            from pyrogram.file_id import FileId, FileType
        except ImportError:
            self.skipTest("Pinned Pyrofork not installed locally")
        fid=FileId(file_type=FileType.DOCUMENT,dc_id=4,media_id=123,access_hash=456,file_reference=b"sample").encode()
        reads=[]
        async def invoke(query,**kwargs):
            reads.append(query.offset)
            data=b"A"*m.CHUNK if query.offset==0 else b"B"*m.CHUNK
            return raw.types.upload.File(type=raw.types.storage.FileUnknown(),mtime=0,bytes=data)
        session=NS(invoke=invoke)
        reader=m.PersistentMediaReader(NS())
        reader.create_session=AsyncMock(return_value=session)
        a,b=await asyncio.gather(reader.get_session(4),reader.get_session(4))
        self.assertIs(a,b)
        self.assertEqual(reader.create_session.await_count,1)
        first=b"".join([part async for part in reader.stream_media(fid,offset=0,limit=2)])
        self.assertEqual(first,b"A"*m.CHUNK+b"B"*m.CHUNK)
        second=b"".join([part async for part in reader.stream_media(fid,offset=1,limit=1)])
        self.assertEqual(second,b"B"*m.CHUNK)
        self.assertEqual(reader.create_session.await_count,1)
        self.assertEqual(sorted(reads),[0,m.CHUNK,m.CHUNK])
        await reader.close()
        self.assertEqual(reader.sessions,{})

    async def test_public_share_qr_uses_configured_website_only(self):
        from unittest.mock import patch
        from io import BytesIO
        from PIL import Image
        portal=p.Portal(NS(),AsyncMock(),BASE,None)
        app=web.Application();portal.attach(app)
        async with TestClient(TestServer(app)) as c:
            with patch.object(p,"website_qr_png",wraps=p.website_qr_png) as encode:
                response=await c.get("/cinema/share-qr.png?url=https://invalid.example&token=private")
                self.assertEqual(response.status,200)
                self.assertEqual(response.content_type,"image/png")
                encode.assert_called_once_with(BASE+"/cinema")
                with Image.open(BytesIO(await response.read())) as img:
                    self.assertEqual(img.width,img.height)
                    self.assertGreaterEqual(img.width,290)
                    self.assertEqual(img.getpixel((0,0)),255)
                    self.assertEqual(img.getpixel((40,40)),0)
            js=await (await c.get("/cinema/app.js")).text()
            self.assertIn('tools.append(btn("▦ SHARE WEBSITE QR",shareWebsiteQR,"primary"))',js)
            self.assertIn('save.download="JK-Cinema-Club-QR.png"',js)

    async def test_music_cover_and_payment_support_assets(self):
        portal=p.Portal(NS(),AsyncMock(),BASE,None)
        app=web.Application();portal.attach(app)
        async with TestClient(TestServer(app)) as c:
            for name in ("cover-music",):
                response=await c.get("/cinema/"+name+".webp")
                self.assertEqual(response.status,200)
                self.assertEqual(response.content_type,"image/webp")
            js=await (await c.get("/cinema/app.js")).text()
            music=await (await c.get("/cinema/music.js")).text()
            self.assertNotIn('action:"posters"',js)
            self.assertIn('PAYMENT SUPPORT',js)
            self.assertIn("view.append(ticket,qrbox,steps,form,support",js)
            self.assertIn("pic.src=r.qr",js)
            self.assertIn('disc=thumbnail(video)',music)

    async def test_golden_ticket_membership_uses_current_server_plans(self):
        portal=p.Portal(NS(),AsyncMock(),BASE,None)
        app=web.Application();portal.attach(app)
        async with TestClient(TestServer(app)) as c:
            js=await (await c.get("/cinema/app.js")).text()
            css=await (await c.get("/cinema/style.css")).text()
            self.assertIn('modal.classList.toggle("vip-ticket-modal",title==="VIP Membership")',js)
            self.assertIn('for(const p of r.plans)',js)
            self.assertIn('node("strong","₹"+p.price,"ticket-price")',js)
            self.assertIn('await quote(p.id,current)',js)
            self.assertIn('choice.disabled=!r.enabled',js)
            self.assertIn('action:"receipt",utr:input.value.trim()',js)
            self.assertIn('r.orders',js)
            self.assertIn('.gold-ticket',css)
            self.assertIn('dialog.vip-ticket-modal',css)

    async def test_cinema_entry_login_assets(self):
        portal=p.Portal(NS(),AsyncMock(),BASE,None)
        app=web.Application();portal.attach(app)
        async with TestClient(TestServer(app)) as c:
            res=await c.get("/cinema/cinema-entry.webp")
            self.assertEqual(res.status,200)
            self.assertEqual(res.content_type,"image/webp")
            self.assertTrue((await res.read()).startswith(b"RIFF"))
            markup=await (await c.get("/cinema")).text()
            for ident in ("login","auth","register","signin","password","password-toggle","owner-auth","owner-status","apk-download","install-login"):
                self.assertEqual(markup.count('id="'+ident+'"'),1)
            self.assertIn('type="password" autocomplete="new-password"',markup)
            js=await (await c.get("/cinema/app.js")).text()
            self.assertIn('function setPasswordVisible(visible)',js)
            self.assertIn('setPasswordVisible(false)',js)

    async def test_royal_home_assets_and_trending_controls(self):
        portal=p.Portal(NS(),AsyncMock(),BASE,None)
        app=web.Application();portal.attach(app)
        async with TestClient(TestServer(app)) as c:
            response=await c.get("/cinema/royal-hero.webp")
            self.assertEqual(response.status,200)
            self.assertEqual(response.content_type,"image/webp")
            self.assertTrue((await response.read()).startswith(b"RIFF"))
            markup=await (await c.get("/cinema")).text()
            for ident in ("hero-title","hero-prev","hero-next","browse-movies","library-total","account","owner-dashboard","verify"):
                self.assertEqual(markup.count('id="'+ident+'"'),1)
            js=await (await c.get("/cinema/app.js")).text()
            self.assertIn('mode:"trending"',js)
            self.assertIn('content.append(card(item))',js)

    async def test_player_handoff_releases_browser_source(self):
        portal=p.Portal(NS(),AsyncMock(),BASE,None)
        app=web.Application();portal.attach(app)
        async with TestClient(TestServer(app)) as c:
            js=await (await c.get("/cinema/app.js")).text()
            self.assertIn("function handoff()",js)
            self.assertIn('video.removeAttribute("src");video.load()',js)
            self.assertIn('a.addEventListener("click",handoff)',js)

    async def test_owner_member_list_and_manual_grant_are_private(self):
        import json
        db=AsyncMock(return_value=[(7,"sample",False,0,False)])
        portal=p.Portal(NS(),db,BASE,None);portal.owner_id=202
        member={"id":7,"uid":101};owner={"id":8,"uid":202}
        data={"account_id":"7","days":30,"request_id":"a"*32}
        self.assertEqual((await portal.manage_members(member,{},"owner_members")).status,403)
        self.assertEqual((await portal.manage_members(member,data,"owner_grant_vip")).status,403)
        self.assertEqual((await portal.manage_members(dict(owner,blocked=True),data,"owner_grant_vip")).status,403)
        db.assert_not_awaited()
        listing=json.loads((await portal.manage_members(owner,{"q":"sample"},"owner_members")).text)
        self.assertEqual(listing["members"][0]["username"],"sample")
        self.assertFalse(listing["members"][0]["vip"])
        self.assertEqual(db.await_args.args[1],("sample",0))
        db.reset_mock()
        db.return_value=[(7,9999999999,False)]
        result=json.loads((await portal.manage_members(owner,data,"owner_grant_vip")).text)
        self.assertTrue(result["ok"]);self.assertEqual(result["expiry"],9999999999)
        sql,args=db.await_args.args
        self.assertIn("FOR UPDATE OF a",sql)
        self.assertIn("GREATEST(a.vip_expiry",sql)
        self.assertIn("INSERT INTO members",sql)
        self.assertIn("ON CONFLICT(request_id) DO NOTHING",sql)
        self.assertIn("SELECT account_id,'grant'",sql)
        self.assertNotIn("payment_requests",sql)
        self.assertEqual(args[:4],(7,"a"*32,202,30))

    async def test_owner_remove_website_vip_scoped_to_selected_account(self):
        import json
        db=AsyncMock(return_value=[(7,True,3)])
        portal=p.Portal(NS(),db,BASE,None);portal.owner_id=202
        owner={"id":8,"uid":202}
        data={"account_id":"7","expected_expiry":9999999999}
        for acct in ({"id":7,"uid":101},dict(owner,blocked=True)):
            self.assertEqual((await portal.manage_members(acct,data,"owner_remove_vip")).status,403)
        for invalid in ({"account_id":"0"},{"account_id":"7;DROP"},{"expected_expiry":True},{"expected_expiry":"999"},{"expected_expiry":-1}):
            self.assertEqual((await portal.manage_members(owner,dict(data,**invalid),"owner_remove_vip")).status,400)
        db.assert_not_awaited()
        response=await portal.manage_members(owner,data,"owner_remove_vip")
        self.assertEqual(json.loads(response.text),{"ok":True,"linked":True,"revoked":3})
        sql,args=db.await_args.args
        self.assertIn("WHERE a.id=%s FOR UPDATE OF a",sql)
        self.assertIn("vip_expiry=0,vip_reset_expiry=CASE",sql)
        self.assertIn("t.bot_expiry=%s",sql)
        self.assertIn("t.vip_expiry=%s",sql)
        self.assertIn("DELETE FROM web_download_grants",sql)
        self.assertNotIn("UPDATE members",sql)
        self.assertNotIn("DELETE FROM members",sql)
        self.assertNotIn("payment_requests",sql)
        self.assertEqual(args[0],7)
        self.assertEqual(args[1],args[3])
        self.assertEqual(args[1],data["expected_expiry"])
        db.return_value=[(7,False,0)]
        response=await portal.manage_members(owner,data,"owner_remove_vip")
        self.assertFalse(json.loads(response.text)["linked"])
        db.return_value=[]
        self.assertEqual((await portal.manage_members(owner,data,"owner_remove_vip")).status,409)

    async def test_owner_grant_validation_and_idempotent_retry(self):
        import json
        db=AsyncMock(return_value=[])
        portal=p.Portal(NS(),db,BASE,None);portal.owner_id=202
        owner={"id":8,"uid":202}
        data={"account_id":"7","days":30,"request_id":"a"*32}
        for override in ({"days":0},{"days":3651},{"days":True},{"days":"30"},{"account_id":"7;DROP"},{"request_id":"invalid"}):
            result=await portal.manage_members(owner,dict(data,**override),"owner_grant_vip")
            self.assertEqual(result.status,400)
        db.assert_not_awaited()
        db.side_effect=[[],[(9999999999,True)]]
        result=json.loads((await portal.manage_members(owner,data,"owner_grant_vip")).text)
        self.assertTrue(result["already_granted"]);self.assertTrue(result["linked"])
        self.assertEqual(db.await_args.args[1],("a"*32,7,202,30))

    async def test_owner_grant_endpoint_denies_regular_member(self):
        db=AsyncMock(return_value=[])
        portal=p.Portal(NS(),db,BASE,None);portal.owner_id=202
        portal.account=AsyncMock(return_value={"id":7,"uid":101,"blocked":False})
        app=web.Application();portal.attach(app)
        async with TestClient(TestServer(app)) as c:
            for action in ("owner_members","owner_grant_vip","owner_remove_vip","owner_premium_mode"):
                response=await c.post("/cinema/api",json={"action":action},headers={"Origin":BASE,"Cookie":p.COOKIE+"="+"x"*43})
                self.assertEqual(response.status,403)
            self.assertTrue(all("UPDATE web_sessions" in call.args[0] for call in db.await_args_list))


