import ast
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import Mock,patch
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
                r=await client.post("/cinema/owner/login",data={"code":"12345678","csrf":token},headers={**headers,"Origin":"https://evil.example"},allow_redirects=False)
                self.assertEqual(r.status,403)
                r=await client.post("/cinema/owner/login",data={"code":"12345678"},headers=headers,allow_redirects=False)
                self.assertEqual(r.status,403)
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
        assignments={i.targets[0].id:ast.literal_eval(i.value) for i in tree.body if isinstance(i,ast.Assign) and isinstance(i.targets[0],ast.Name) and i.targets[0].id in ("MEMBER_COMMANDS","ADMIN_COMMANDS","GROUP_COMMANDS")}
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

if __name__=="__main__":unittest.main()
