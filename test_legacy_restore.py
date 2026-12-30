import ast
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import Mock,patch,AsyncMock
from types import SimpleNamespace as NS
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from fresh_web import register_routes,card,page
from mongo_catalog import file_id
from mongo_stream import media_type
import koyeb_deploy

class Cursor(list):
    def sort(self,*args):return self
    def skip(self,*args):return self
    def limit(self,*args):return self
    def max_time_ms(self,*args):return self

def test_store():
    ident=file_id("test")
    files=Mock(name="files");files.name="files_123"
    files.find.return_value=Cursor([{"_id":ident,"name":"Demo.mp4","kind":"video","access":"free","file_size":100,"thumbnail_file_id":"test"}])
    files.estimated_document_count.return_value=1
    accounts=Mock();accounts.find_one.return_value={"vip_expiry":0,"verified_until":0}
    sessions=Mock();sessions.find_one.return_value={"user":"demo"}
    state=Mock();state.find_one.return_value={};state.find.return_value=Cursor([])
    music=Mock();music.find.return_value=Cursor([])
    return NS(files=files,db={"web_accounts_123":accounts,"web_sessions_123":sessions,"music_123":music},state=state)

def fake_pymongo():
    pymongo=types.ModuleType("pymongo");errors=types.ModuleType("pymongo.errors")
    errors.DuplicateKeyError=type("DuplicateKeyError",(Exception,),{})
    pymongo.errors=errors
    return {"pymongo":pymongo,"pymongo.errors":errors}

class RestoreTests(unittest.IsolatedAsyncioTestCase):
    async def test_portal_routes(self):
        app=web.Application()
        with patch.dict(sys.modules,fake_pymongo()):
            register_routes(app,test_store(),NS(username="example_bot"),"https://example.test")
        async with TestClient(TestServer(app)) as client:
            response=await client.get("/cinema/login")
            text=await response.text()
            self.assertIn("cinema-entry-banner",text)
            self.assertIn("name=\"csrf\"",text)
            self.assertIn("/cinema/style.css",text)
            headers={"Cookie":"jk_cinema_new_session="+"a"*64}
            for path,expected in (("/cinema","royal-hero"),("/cinema/profile","My account"),("/cinema/vip","₹299"),("/cinema/music","No songs uploaded yet"),("/cinema?mode=history","Download history")):
                response=await client.get(path,headers=headers)
                self.assertEqual(response.status,200,path)
                self.assertIn(expected,await response.text())
    async def test_member_login_migration_and_form_recovery(self):
        from fresh_web import password_hash
        app=web.Application();store=test_store()
        accounts=store.db["web_accounts_123"]
        accounts.find_one.return_value=None
        salt="0"*32
        with patch.dict(sys.modules,fake_pymongo()):
            register_routes(app,store,NS(username="example_bot"),"https://example.test/webhook")
        async with TestClient(TestServer(app)) as client:
            r=await client.get("/cinema/login")
            self.assertIn("Old Neon website accounts",await r.text())
            token=r.cookies["jk_cinema_new_csrf"].value
            headers={"Cookie":"jk_cinema_new_csrf="+token}
            payload={"username":"oldmember","password":"password1234","csrf":token}
            r=await client.post("/cinema/login",data=payload,headers={**headers,"Origin":"https://example.test"},allow_redirects=False)
            self.assertEqual(r.status,400)
            body=await r.text()
            self.assertIn("Old Neon account?",body)
            self.assertIn("/cinema/signup",body)
            self.assertFalse(accounts.insert_one.called)
            for h,d in (({**headers,"Origin":"https://evil.example"},payload),(headers,{"username":"oldmember","password":"password1234"})):
                r=await client.post("/cinema/login",data=d,headers=h,allow_redirects=False)
                self.assertEqual(r.status,403)
                self.assertIn("/cinema/signup",await r.text())
                self.assertIn("jk_cinema_new_csrf",r.cookies)
            accounts.find_one.return_value={"salt":salt,"password_hash":password_hash("password1234",salt)}
            r=await client.post("/cinema/login",data=payload,headers={**headers,"Origin":"null"},allow_redirects=False)
            self.assertEqual(r.status,303)
            self.assertEqual(r.headers["Location"],"/cinema")
            self.assertIn("jk_cinema_new_session",r.cookies)
            accounts.find_one.return_value=None
            r=await client.get("/cinema",headers={"Cookie":"jk_cinema_new_session="+"a"*64},allow_redirects=False)
            self.assertEqual(r.status,303)
            self.assertEqual(r.headers["Location"],"/cinema/login")
            self.assertFalse(accounts.delete_one.called)

    async def test_music_online_search_uses_existing_api_key(self):
        app=web.Application();store=test_store()
        online=AsyncMock(return_value='<article>Online music result</article>')
        with patch.dict(sys.modules,fake_pymongo()), patch.dict("os.environ",{"YOUTUBE_API_KEY":"test-key"}), patch("fresh_web.YoutubeMusic.results",online):
            register_routes(app,store,NS(username="example_bot"),"https://example.test")
            async with TestClient(TestServer(app)) as client:
                headers={"Cookie":"jk_cinema_new_session="+"a"*64}
                r=await client.get("/cinema/music?q=demo&language=Hindi&partial=1",headers=headers)
                self.assertEqual(r.status,200)
                self.assertIn("Online music result",await r.text())
                online.assert_awaited_once_with("test-key","demo","Hindi")

    async def test_verification_guide_and_vip_bypass(self):
        import time
        app=web.Application();store=test_store()
        store.state.find_one.return_value={"verify_enabled":True,"verify_hours":12}
        with patch.dict(sys.modules,fake_pymongo()):
            register_routes(app,store,NS(username="example_bot"),"https://example.test")
        async with TestClient(TestServer(app)) as client:
            headers={"Cookie":"jk_cinema_new_session="+"a"*64}
            r=await client.get("/cinema/verify",headers=headers)
            body=await r.text()
            self.assertIn("HOW TO VERIFY",body)
            self.assertIn("window.location.assign(u.href)",body)
            self.assertIn("12 hours",body)
            self.assertIn("/cinema/verification-guide.mp4",body)
            r=await client.get("/cinema/verification-guide.mp4",headers={"Range":"bytes=0-31"})
            self.assertEqual(r.status,206)
            self.assertIn("video/mp4",r.headers["Content-Type"])
            self.assertEqual(len(await r.read()),32)
            r=await client.get("/cinema",headers=headers)
            body=await r.text()
            self.assertIn("VERIFY FREE ACCESS",body)
            self.assertNotIn('class="catalogue-filters"',body)
            store.db["web_accounts_123"].find_one.return_value={"vip_expiry":int(time.time())+600}
            r=await client.get("/cinema/verify",headers=headers)
            self.assertNotIn("HOW TO VERIFY",await r.text())
            r=await client.get("/cinema",headers=headers)
            self.assertNotIn("VERIFY FREE ACCESS",await r.text())

    async def test_softurl_website_callback_stays_on_site(self):
        from fresh_web import digest
        from unittest.mock import MagicMock
        app=web.Application();store=test_store()
        store.state.find_one.return_value={"verify_enabled":True,"verify_hours":12}
        accounts=store.db["web_accounts_123"]
        accounts.update_one.return_value.modified_count=1
        with patch.dict(sys.modules,fake_pymongo()):
            register_routes(app,store,NS(username="example_bot"),"https://example.test/webhook")
        async with TestClient(TestServer(app)) as client:
            headers={"Cookie":"jk_cinema_new_session="+"a"*64,"Origin":"https://example.test"}
            transport=MagicMock()
            transport.__aenter__.return_value=MagicMock()
            http_response=transport.__aenter__.return_value.get.return_value.__aenter__.return_value
            http_response.status=200
            http_response.json=AsyncMock(return_value={"status":"success","shortenedUrl":"https://softurl.in/example"})
            with patch("aiohttp.ClientSession",return_value=transport),patch.dict("os.environ",{"SOFTURL_API":"fake","WEB_SOFTURL_API":"unused-other-key"}),patch("fresh_web.secrets.token_urlsafe",return_value="x"*43):
                r=await client.post("/cinema/verify",data={"csrf":digest("member-action:"+"a"*64)},headers={**headers,"Accept":"application/json"},allow_redirects=False)
            self.assertEqual(r.status,200)
            self.assertEqual(await r.json(),{"url":"https://softurl.in/example"})
            self.assertEqual(transport.__aenter__.return_value.get.call_args.kwargs["params"],{"api":"fake","url":"https://example.test/cinema/verify/"+"x"*43})
            with patch("fresh_web.mf.event_log",AsyncMock()):
                r=await client.get("/cinema/verify/"+"x"*43,headers=headers,allow_redirects=False)
            self.assertEqual(r.status,303)
            self.assertEqual(r.headers["Location"],"/cinema")
            self.assertEqual(accounts.update_one.call_args.args[0]["_id"],"demo")
            # Non-JS clients still navigate to a validated SoftURL, not a bot.
            with patch("aiohttp.ClientSession",return_value=transport),patch.dict("os.environ",{"SOFTURL_API":"fake"}),patch("fresh_web.secrets.token_urlsafe",return_value="y"*43):
                r=await client.post("/cinema/verify",data={"csrf":digest("member-action:"+"a"*64)},headers=headers,allow_redirects=False)
            self.assertEqual(r.status,303)
            self.assertEqual(r.headers["Location"],"https://softurl.in/example")
            accounts.update_one.reset_mock()
            http_response.json=AsyncMock(return_value={"status":"success","shortenedUrl":"https://t.me/example_bot?startapp=verify"})
            with patch("aiohttp.ClientSession",return_value=transport),patch.dict("os.environ",{"SOFTURL_API":"fake"}):
                r=await client.post("/cinema/verify",data={"csrf":digest("member-action:"+"a"*64)},headers={**headers,"Accept":"application/json"},allow_redirects=False)
            self.assertEqual(r.status,503)
            accounts.update_one.assert_not_called()
            # Previously issued 32-character callback links continue to work.
            with patch("fresh_web.mf.event_log",AsyncMock()):
                r=await client.get("/cinema/verifyreturn/"+"x"*32,headers=headers,allow_redirects=False)
            self.assertEqual(r.status,303)
            self.assertEqual(r.headers["Location"],"/cinema")

    async def test_website_spelling_corrects_and_offers_choices(self):
        app=web.Application();store=test_store()
        row={"_id":file_id("avatar"),"name":"Avatar 2009.mp4","kind":"video","access":"free","file_size":100}
        store.files.find.side_effect=[Cursor([]),Cursor([row])]
        with patch.dict(sys.modules,fake_pymongo()),patch("fresh_web.spelling_candidates",return_value=("avatar",["avatar"])):
            register_routes(app,store,NS(username="example_bot"),"https://example.test")
            async with TestClient(TestServer(app)) as client:
                headers={"Cookie":"jk_cinema_new_session="+"a"*64}
                r=await client.get("/cinema?q=avtar",headers=headers)
                body=await r.text()
                self.assertEqual(r.status,200)
                self.assertIn("Smart search",body)
                self.assertIn("Avatar 2009.mp4",body)
                store.files.find.side_effect=None
                store.files.find.return_value=Cursor([])
                with patch("fresh_web.spelling_candidates",return_value=(None,["avatar","avater"])):
                    r=await client.get("/cinema?q=avter",headers=headers)
                self.assertIn("Did you mean?",await r.text())

    async def test_payment_plan_and_owner_login(self):
        app=web.Application();store=test_store()
        store.state.find_one.return_value={"web_qr_file_id":"abc","web_qr_enabled":True}
        with patch.dict(sys.modules,fake_pymongo()):
            register_routes(app,store,NS(username="example_bot"),"https://example.test")
        async with TestClient(TestServer(app)) as client:
            headers={"Cookie":"jk_cinema_new_session="+"a"*64}
            r=await client.get("/cinema/vip",headers=headers)
            self.assertEqual(r.status,200)
            body=await r.text()
            for key in ("week","month","2month","quarter","6month","year"):self.assertIn("plan="+key,body)
            r=await client.get("/cinema/vip?plan=year",headers=headers)
            self.assertEqual(r.status,200)
            body=await r.text()
            self.assertIn("365 Day",body);self.assertIn("pay exactly ₹299",body);self.assertIn('name="quote"',body)
            r=await client.get("/cinema/owner/login")
            self.assertIn("8-digit owner passcode",await r.text())
    async def test_owner_login_mobile_origin_and_csrf(self):
        import mongo_owner
        from unittest.mock import patch
        app=web.Application();store=test_store()
        salt="0"*32
        store.state.find_one.return_value={"salt":salt,"hash":mongo_owner.hash_code("12345678",salt),"version":"v1"}
        store.state.find_one_and_update.return_value={"count":1}
        modules=fake_pymongo()
        modules["pymongo"].ReturnDocument=NS(AFTER=True)
        with patch.dict(sys.modules,modules):
            register_routes(app,store,NS(username="example_bot"),"https://example.test/webhook")
            async with TestClient(TestServer(app)) as client:
                r=await client.get("/cinema/owner/login")
                token=r.cookies[mongo_owner.LOGIN_CSRF].value
                headers={"Cookie":mongo_owner.LOGIN_CSRF+"="+token}
                r=await client.post("/cinema/owner/login",data={"code":"12345678","csrf":token},headers=headers,allow_redirects=False)
                self.assertEqual(r.status,303)
                self.assertIn(mongo_owner.COOKIE,r.cookies)
                self.assertEqual(r.headers["Location"],"/cinema")
                self.assertEqual(r.cookies[mongo_owner.COOKIE]["path"],"/cinema")
                r=await client.post("/cinema/owner/login",data={"code":"12345678","csrf":token},headers={**headers,"Origin":"https://evil.example"},allow_redirects=False)
                self.assertEqual(r.status,403)
                r=await client.post("/cinema/owner/login",data={"code":"12345678"},headers=headers,allow_redirects=False)
                self.assertEqual(r.status,403)
    async def test_restored_owner_sections_and_approval_guard(self):
        import mongo_owner
        app=web.Application();store=test_store()
        accounts=store.db["web_accounts_123"]
        accounts.estimated_document_count.return_value=3
        accounts.count_documents.return_value=1
        accounts.aggregate.return_value=Cursor([{"downloads":2,"watched":1}])
        accounts.find.return_value=Cursor([])
        store.db["web_sessions_123"].aggregate.return_value=Cursor([{"total":1}])
        store.state.count_documents.return_value=1
        store.state.aggregate.return_value=Cursor([{"total":29}])
        store.state.find_one.return_value={"_id":"owner:session","version":"v1","csrf":"owner-csrf"}
        store.state.find.return_value=Cursor([])
        with patch.dict(sys.modules,fake_pymongo()):
            register_routes(app,store,NS(username="example_bot"),"https://example.test")
        async with TestClient(TestServer(app)) as client:
            r=await client.get("/cinema/owner",allow_redirects=False)
            self.assertEqual(r.status,303)
            headers={"Cookie":mongo_owner.COOKIE+"="+"a"*64}
            r=await client.get("/cinema/owner",headers=headers)
            self.assertEqual(r.status,200)
            body=await r.text()
            for label in ("Private owner","MANAGE MEMBERS","PAYMENT APPROVALS","LIVE CHAT INBOX","Active 5 min","Approved amount","Live verification"):self.assertIn(label,body)
            for path,label in (("members","Manage members"),("payments","Payment approvals"),("support","Live chat inbox")):
                r=await client.get("/cinema/owner?view="+path,headers=headers)
                self.assertEqual(r.status,200)
                self.assertIn(label,await r.text())
            with patch("mongo_features.approve_utr",return_value=True) as approve:
                data={"csrf":"owner-csrf","action":"approve","receipt":"utr:"+"a"*24}
                r=await client.post("/cinema/owner",data=data,headers=headers,allow_redirects=False)
                self.assertEqual(r.status,400);approve.assert_not_called()
                data["verified"]="yes"
                r=await client.post("/cinema/owner",data=data,headers={**headers,"Origin":"https://evil.example"},allow_redirects=False)
                self.assertEqual(r.status,403);approve.assert_not_called()
                r=await client.post("/cinema/owner",data=data,headers=headers,allow_redirects=False)
                self.assertEqual(r.status,303);approve.assert_called_once_with(store,"utr:"+"a"*24,True)

    async def test_owner_home_profile_and_session_isolation(self):
        import mongo_owner
        app=web.Application();store=test_store()
        def find(query,*args,**kwargs):
            key=query.get("_id","")
            if key.startswith("ownersession:"):return {"_id":key,"version":"v1","csrf":"owner-csrf"}
            if key==mongo_owner.CREDENTIAL:return {"_id":key} if query.get("version")=="v1" else None
            return {}
        store.state.find_one.side_effect=find
        with patch.dict(sys.modules,fake_pymongo()):
            register_routes(app,store,NS(username="example_bot"),"https://example.test")
        async with TestClient(TestServer(app)) as client:
            headers={"Cookie":mongo_owner.COOKIE+"="+"a"*64}
            r=await client.get("/cinema",headers=headers)
            body=await r.text()
            self.assertEqual(r.status,200)
            for label in ("WELCOME BACK, OWNER","Music Zone","Movies","Continue Watching","Download History","Watchlist","No active VIP","/cinema/profile",'href="/cinema/owner?view=support"'):
                self.assertIn(label,body)
            self.assertNotIn("PAYMENT APPROVALS",body)
            self.assertNotIn("MANAGE MEMBERS",body)
            r=await client.get("/cinema/profile",headers=headers)
            body=await r.text()
            for label in ("PRIVATE OWNER","Manage members","Payment approvals","DOWNLOAD ANDROID APP","owner-csrf"):
                self.assertIn(label,body)
            for label in ("Live chat inbox","Continue Watching","Download History","Watchlist","Music Zone"):
                self.assertNotIn(label,body)
            r=await client.get("/cinema/music",headers=headers)
            self.assertEqual(r.status,200)
            r=await client.get("/cinema/vip",headers=headers,allow_redirects=False)
            self.assertEqual(r.status,200)
            self.assertIn("Choose plan",await r.text())
            with patch("fresh_web.mf.website_qr",return_value=("abc",True)):
                r=await client.get("/cinema/vip?plan=week",headers=headers)
                self.assertEqual(r.status,200)
                body=await r.text()
                self.assertIn("BharatPe payment",body)
                self.assertIn('/cinema/paymentqr',body)
                self.assertIn('name="csrf"',body)
                self.assertIn('name="utr"',body)
                self.assertEqual(store.state.insert_one.call_args.args[0]["user"],mongo_owner.OWNER_ID)
            r=await client.post("/cinema/owner",headers=headers,data={"action":"logout","csrf":"bad"},allow_redirects=False)
            self.assertEqual(r.status,403)
            r=await client.post("/cinema/owner",headers=headers,data={"action":"logout","csrf":"owner-csrf"},allow_redirects=False)
            self.assertEqual(r.status,303)
            self.assertEqual(r.cookies[mongo_owner.COOKIE]["path"],"/cinema")
            member={"Cookie":"jk_cinema_new_session="+"b"*64}
            r=await client.get("/cinema/profile",headers=member)
            self.assertNotIn("Payment approvals",await r.text())
            r=await client.get("/cinema/owner",headers=member,allow_redirects=False)
            self.assertEqual(r.headers["Location"],"/cinema/owner/login")
            store.state.find_one.side_effect=lambda *a,**kw:None
            r=await client.get("/cinema",headers=headers,allow_redirects=False)
            self.assertEqual(r.headers["Location"],"/cinema/login")

    async def test_owner_web_vip_explicit_grant_and_revoke(self):
        import mongo_owner as mo
        import mongo_features as mf
        import mongo_stream as ms
        import re
        app=web.Application();store=test_store()
        ident=file_id("test-vip")
        doc={"_id":ident,"name":"Demo.mkv","kind":"video","access":"vip","file_size":100,"file_id":"opaque"}
        store.get_file=Mock(return_value=doc)
        profile={};grants={}
        policy={"verify_enabled":True}
        def state_find(query,*args,**kwargs):
            key=query["_id"]
            if key=="settings":return policy
            if key.startswith("ownersession:"):return {"_id":key,"version":"v1","csrf":"owner-csrf"}
            if key==mo.CREDENTIAL:return {"_id":key}
            if key==mo.OWNER_ID:return profile
            return grants.get(key)
        def update(query,change,**kwargs):
            if query["_id"]==mo.OWNER_ID:
                if isinstance(change,list):profile["vip_expiry"]=max(profile.get("vip_expiry",0),mf.now())+30*86400
                elif "vip_expiry" in change.get("$set",{}):profile["vip_expiry"]=change["$set"]["vip_expiry"]
            return NS(modified_count=1,matched_count=1)
        store.state.find_one.side_effect=state_find
        store.state.update_one.side_effect=update
        store.state.insert_one.side_effect=lambda r:grants.update({r["_id"]:r})
        async def transfer(req,authorize):
            await authorize(req)
            return web.Response(text="ok")
        stream=NS(warm=Mock(),transfer=transfer)
        with patch.dict(sys.modules,fake_pymongo()),patch.object(ms,"mtproto_configured",return_value=True),patch.object(ms,"browser_base",return_value="https://example.test"):
            register_routes(app,store,NS(username="example_bot"),"https://example.test",stream)
            async with TestClient(TestServer(app)) as client:
                headers={"Cookie":mo.COOKIE+"="+"a"*64}
                watch="/cinema/watch/"+str(ident)
                download="/cinema/download/"+str(ident)
                media="/cinema/media/"+str(ident)
                r=await client.get(watch,headers=headers,allow_redirects=False)
                self.assertEqual(r.headers["Location"],"/cinema/vip")
                self.assertEqual((await client.get(media,headers=headers)).status,403)
                r=await client.get(download,headers=headers,allow_redirects=False)
                self.assertEqual(r.headers["Location"],"/cinema/vip")
                self.assertIn("HOW TO VERIFY",await (await client.get("/cinema/verify",headers=headers)).text())
                data={"csrf":"owner-csrf","action":"owner_vip_add","days":"30"}
                r=await client.post("/cinema/owner",data={**data,"csrf":"bad"},headers=headers,allow_redirects=False)
                self.assertEqual(r.status,403);self.assertFalse(profile)
                r=await client.post("/cinema/owner",data=data,headers=headers,allow_redirects=False)
                self.assertEqual(r.status,303);self.assertGreater(profile["vip_expiry"],mf.now())
                r=await client.get(watch,headers=headers)
                self.assertEqual(r.status,200)
                url=re.search(r"/cinema/player/[A-Za-z0-9_-]{43}/video.mkv",await r.text()).group()
                self.assertEqual((await client.get(url)).status,200)
                self.assertEqual((await client.get(download,headers=headers)).status,200)
                self.assertIn("VIP active",await (await client.get("/cinema",headers=headers)).text())
                r=await client.post("/cinema/owner",data={"csrf":"owner-csrf","action":"owner_vip_remove"},headers=headers,allow_redirects=False)
                self.assertEqual(r.status,303);self.assertEqual(profile["vip_expiry"],0)
                self.assertEqual((await client.get(url)).status,403)
                self.assertEqual((await client.get(media,headers=headers)).status,403)
                # Expiration and revocation don't remove owner management rights.
                self.assertEqual((await client.get("/cinema/profile",headers=headers)).status,200)

    async def test_member_support_is_private_and_csrf_protected(self):
        import fresh_web
        app=web.Application();store=test_store()
        store.state.find_one.return_value={"messages":[{"message":"<script>not code</script>","created":1,"from_owner":True}]}
        with patch.dict(sys.modules,fake_pymongo()):
            register_routes(app,store,NS(username="example_bot"),"https://example.test")
        async with TestClient(TestServer(app)) as client:
            r=await client.get("/cinema/support",allow_redirects=False)
            self.assertEqual(r.status,303)
            token="a"*64;headers={"Cookie":"jk_cinema_new_session="+token}
            r=await client.get("/cinema/support",headers=headers)
            self.assertEqual(r.status,200)
            body=await r.text()
            self.assertIn("&lt;script&gt;not code&lt;/script&gt;",body)
            r=await client.post("/cinema/support",data={"message":"Hello"},headers=headers,allow_redirects=False)
            self.assertEqual(r.status,403)
            r=await client.post("/cinema/support",data={"message":"Hello","csrf":fresh_web.digest("member-action:"+token)},headers=headers,allow_redirects=False)
            self.assertEqual(r.status,303)
            args=store.state.update_one.call_args.args
            self.assertEqual(args[0],{"_id":"websupport:demo"})
            self.assertEqual(args[1]["$push"]["messages"]["$each"][0]["message"],"Hello")

    def test_music_mime(self):
        self.assertEqual(media_type("track.mp3","audio"),"audio/mpeg")
        self.assertIsNone(media_type("track.html","audio"))
    def test_deploy_nonce(self):
        data={};nonce=koyeb_deploy.issue(data,now=1)
        self.assertIsNone(koyeb_deploy.consume(data,"kdeploy:go:wrong",now=2))
        self.assertEqual(koyeb_deploy.consume(data,"kdeploy:go:"+nonce,now=2),"go")
        self.assertIsNone(koyeb_deploy.consume(data,"kdeploy:go:"+nonce,now=3))
        self.assertTrue(koyeb_deploy.reserve(data,now=1))
        self.assertFalse(koyeb_deploy.reserve(data,now=2))
    def test_menu_commands_are_registered(self):
        tree=ast.parse(Path("mongo_bot.py").read_text())
        from mongo_commands import MEMBER_COMMANDS, ADMIN_COMMANDS, GROUP_COMMANDS
        assignments={"member":MEMBER_COMMANDS,"admin":ADMIN_COMMANDS,"group":GROUP_COMMANDS}
        main=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=="main")
        strings={n.value for n in ast.walk(main) if isinstance(n,ast.Constant) and isinstance(n.value,str)}
        for commands in assignments.values():
            for name,_ in commands:self.assertIn(name,strings)


    async def test_web_details_watchlist_trial_and_free_mode(self):
        import hashlib
        app=web.Application();store=test_store()
        ident=file_id("test")
        store.get_file=Mock(return_value={"_id":ident,"name":"Demo.mp4","kind":"video","access":"free","file_size":100})
        accounts=store.db["web_accounts_123"]
        accounts.update_one.return_value.modified_count=1
        with patch.dict(sys.modules,fake_pymongo()):
            register_routes(app,store,NS(username="example_bot"),"https://example.test")
            async with TestClient(TestServer(app)) as client:
                raw="a"*64
                csrf=hashlib.sha256(("member-action:"+raw).encode()).hexdigest()
                headers={"Cookie":"jk_cinema_new_session="+raw}
                path="/cinema/details/"+str(ident)
                r=await client.get(path,headers=headers)
                self.assertEqual(r.status,200)
                self.assertIn("Save to watchlist",await r.text())
                r=await client.post(path,headers=headers,data={"action":"save"},allow_redirects=False)
                self.assertEqual(r.status,403)
                accounts.update_one.assert_not_called()
                r=await client.post(path,headers={**headers,"Origin":"https://wrong.test"},data={"action":"save","csrf":csrf},allow_redirects=False)
                self.assertEqual(r.status,403)
                r=await client.post(path,headers=headers,data={"action":"save","csrf":csrf},allow_redirects=False)
                self.assertEqual(r.status,303)
                self.assertIn("watchlist",accounts.update_one.call_args.args[1][0]["$set"])
                r=await client.post("/cinema/trial",headers=headers,data={"csrf":csrf})
                self.assertIn("5-minute VIP trial activated",await r.text())
                store.state.find_one.return_value={"web_free_mode":True,"web_qr_enabled":True,"web_qr_file_id":"abc"}
                r=await client.get("/cinema/vip?plan=month",headers=headers)
                self.assertIn("Website access is free",await r.text())
                r=await client.get("/cinema?mode=watchlist",headers=headers)
                self.assertEqual(r.status,200)

    async def test_external_player_cookie_free_but_revocable(self):
        import mongo_stream as ms
        import mongo_features as mf
        import re
        app=web.Application();store=test_store()
        ident=file_id("test")
        store.get_file=Mock(return_value={"_id":ident,"name":"Demo.mkv","kind":"video","access":"free","file_size":100,"file_id":"opaque"})
        policy={}
        grants={}
        def state_find(query,*args,**kwargs):
            k=query["_id"]
            return policy if k=="settings" else grants.get(k)
        store.state.find_one.side_effect=state_find
        store.state.insert_one.side_effect=lambda r:grants.update({r["_id"]:r})
        async def transfer(req,authorize):
            name,_,_,size=await authorize(req)
            return web.Response(text=f"{name}:{size}")
        stream=NS(warm=Mock(),transfer=transfer)
        with patch.dict(sys.modules,fake_pymongo()),patch.object(ms,"mtproto_configured",return_value=True),patch.object(ms,"browser_base",return_value="https://example.test"):
            register_routes(app,store,NS(username="example_bot"),"https://example.test",stream)
            async with TestClient(TestServer(app)) as client:
                path="/cinema/watch/"+str(ident)
                headers={"Cookie":"jk_cinema_new_session="+"a"*64}
                r=await client.get(path,headers=headers)
                self.assertEqual(r.status,200)
                body=await r.text()
                for value in ("MX Player","PLAYit","VLC","preload=\"none\""):self.assertIn(value,body)
                url=re.search(r"/cinema/player/[A-Za-z0-9_-]{43}/video.mkv",body).group()
                self.assertNotIn("a"*64,body)
                self.assertEqual((await client.get(url)).status,200)
                # Verification and protection changes must revoke access.
                policy["verify_enabled"]=True
                self.assertEqual((await client.get(url)).status,403)
                policy.clear()
                policy["stream_epoch"]=1
                self.assertEqual((await client.get(url)).status,403)
                policy.clear()
                store.db["web_sessions_123"].find_one.return_value=None
                self.assertEqual((await client.get(url)).status,403)
                grants.clear()
                self.assertEqual((await client.get(url)).status,404)
    async def test_bot_player_page_and_range(self):
        import mongo_stream as ms
        service=ms.StreamService(None,None,1)
        service.authorize=AsyncMock(return_value=("Demo.mkv","opaque","video",100))
        service.warm=Mock()
        token="a"*43
        with patch.object(ms,"browser_base",return_value="https://example.test"):
            r=await service.watch(NS(match_info={"token":token}))
        self.assertIn("/media/"+token+"/video.mkv",r.text)
        for label in ("MX Player","PLAYit","VLC"):self.assertIn(label,r.text)
        service.warm.assert_called_once_with("opaque")
        self.assertEqual(ms.byte_range("bytes=20-49",100),(20,49,True))
        async def chunks(fid,offset,limit):
            yield bytes(range(100))
        got=b"".join([x async for x in ms.range_chunks(NS(stream_media=chunks),"opaque",100,20,49)])
        self.assertEqual(got,bytes(range(20,50)))

if __name__=="__main__":unittest.main()
