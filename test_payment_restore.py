import ast
import os
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock,AsyncMock,patch
import mongo_features as mf
import time,re

class PaymentsRestore(unittest.IsolatedAsyncioTestCase):
    def test_legacy_qr_and_explicit_disable(self):
        store=NS(state=Mock());store.state.find_one.return_value={}
        with patch.dict(os.environ,{"BHARATPE_QR_FILE_ID":"abc_DEF123","BHARATPE_CHECKOUT":"on"}):
            self.assertEqual(mf.website_qr(store),("abc_DEF123",True))
            store.state.find_one.return_value={"web_qr_file_id":"new_abc","web_qr_enabled":False}
            self.assertEqual(mf.website_qr(store),("new_abc",False))
            store.state.find_one.return_value={"web_qr_file_id":"https://bad","web_qr_enabled":True}
            self.assertEqual(mf.website_qr(store),("",False))
    async def test_menu_always_shows_payment_methods(self):
        tree=ast.parse(Path("mongo_bot.py").read_text())
        names={"pay_menu","receipt_menu","stars_menu","rupee_menu","plan_rows"}
        env={"btn":lambda *args,**kw:args,"back_panel":lambda *args:["Back"],"admin":lambda _:False,"panel":AsyncMock(),"work":AsyncMock(side_effect=lambda fn,*args:fn(*args)),"mf":mf,"STORE":NS(state=Mock()),"time":time,"website_url":lambda:"https://example.test"}
        exec(compile(ast.Module(body=[n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in names],type_ignores=[]),"mongo_bot.py","exec"),env)
        env["STORE"].state.find_one.return_value={}
        ctx=NS(user_data={})
        await env["pay_menu"](NS(),ctx)
        rows=env["panel"].await_args.args[3]
        self.assertIn(("⭐ TELEGRAM STARS","pay:plans"),rows[0])
        self.assertIn(("🧾 Previous BharatPe receipt / UTR","pay:receipt"),rows[1])
        await env["rupee_menu"](NS(),ctx)
        self.assertIn("OFF",env["panel"].await_args.args[2])
        env["STORE"].state.find_one.return_value={"bot_qr_file_id":"abc","bot_qr_enabled":True}
        await env["pay_menu"](NS(),ctx)
        self.assertIn(("📲 BHARATPE QR • MANUAL APPROVAL","pay:rupees"),env["panel"].await_args.args[3][0])
        await env["rupee_menu"](NS(),ctx)
        rows=env["panel"].await_args.args[3]
        self.assertEqual(rows[0],[("💎 7D · ₹9","pay:qr:week"),("💎 30D · ₹29","pay:qr:month")])
        self.assertEqual(rows[2],[("💎 180D · ₹149","pay:qr:6month"),("💎 365D · ₹299","pay:qr:year")])
        self.assertIn("manual admin approval",env["panel"].await_args.args[2])
        await env["receipt_menu"](NS(),ctx,"quarter")
        self.assertEqual(ctx.user_data["receipt_quote"]["days"],90)
        self.assertGreater(ctx.user_data["receipt_until"],time.monotonic())
        await env["stars_menu"](NS(),ctx)
        self.assertNotIn("receipt_until",ctx.user_data)
        self.assertEqual(len(env["panel"].await_args.args[3][2]),2)
    def test_bot_qr_explicit_and_independent(self):
        store=NS(state=Mock());store.state.find_one.return_value={}
        with patch.dict(os.environ,{"BHARATPE_QR_FILE_ID":"abc","BHARATPE_CHECKOUT":"on"}):
            self.assertEqual(mf.bot_qr(store),("abc",False))
            store.state.find_one.return_value={"bot_qr_file_id":"botabc","bot_qr_enabled":True,"web_qr_file_id":"webabc","web_qr_enabled":False}
            self.assertEqual(mf.bot_qr(store),("botabc",True))
            self.assertEqual(mf.website_qr(store),("webabc",False))
    def test_bot_quote_persists_and_binds_user(self):
        import sys
        from test_legacy_restore import fake_pymongo
        store=NS(state=Mock());store.state.find_one.return_value={"bot_qr_file_id":"abc","bot_qr_enabled":True}
        with patch.dict(sys.modules,fake_pymongo()):
            fid,quote=mf.create_bot_quote(store,123,"quarter")
            self.assertEqual((fid,quote["uid"],quote["days"],quote["price"]),("abc",123,90,79))
            self.assertEqual(store.state.replace_one.call_args.args[1],quote)
            self.assertIsNone(mf.submit_utr(store,"123456789012",124,None,quote))
            self.assertTrue(mf.submit_utr(store,"123456789012",123,None,quote))
            row=store.state.insert_one.call_args.args[0]
            self.assertEqual((row["uid"],row["price"],row["days"],row["status"]),(123,79,90,"pending"))
            self.assertNotIn("web_user",row)
    async def test_qr_checkout_sends_photo_no_website_link(self):
        tree=ast.parse(Path("mongo_bot.py").read_text())
        quote={"uid":123,"plan":"week","days":7,"price":9,"quote_id":"test"}
        helper=NS(access_reason=AsyncMock(return_value=None),bot_quote=Mock(return_value=None),create_bot_quote=Mock(return_value=("abc",quote)))
        env={"mf":helper,"STORE":None,"work":AsyncMock(side_effect=lambda fn,*args:fn(*args)),
             "btn":lambda *args,**kwargs:args,"markup":lambda x:x,"LOG":Mock()}
        exec(compile(ast.Module(body=[n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name=="bot_qr_checkout"],type_ignores=[]),"mongo_bot.py","exec"),env)
        msg=NS(reply_photo=AsyncMock(),reply_text=AsyncMock())
        await env["bot_qr_checkout"](NS(effective_user=NS(id=123),effective_chat=NS(type="private"),effective_message=msg),NS(bot=None,user_data={}),"week")
        self.assertEqual(msg.reply_photo.await_args.kwargs["photo"],"abc")
        self.assertIn("₹9",msg.reply_photo.await_args.kwargs["caption"])
        self.assertIn("12-digit UTR",msg.reply_photo.await_args.kwargs["caption"])
    def test_qr_handler_is_owner_only(self):
        tree=ast.parse(Path("mongo_bot.py").read_text())
        method=next(n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name=="set_payment_qr")
        self.assertIsInstance(method.body[0],ast.If)

if __name__=="__main__":unittest.main()
