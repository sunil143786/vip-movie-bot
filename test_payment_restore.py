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
        self.assertIn(("🧾 BHARATPE • PREVIOUS UTR","pay:rupees"),rows[1])
        await env["rupee_menu"](NS(),ctx)
        rows=env["panel"].await_args.args[3]
        self.assertEqual(rows[0],[("💎 7D · ₹9","pay:receipt:week"),("💎 30D · ₹29","pay:receipt:month")])
        self.assertEqual(rows[2],[("💎 180D · ₹149","pay:receipt:6month"),("💎 365D · ₹299","pay:receipt:year")])
        self.assertIn("No website login required",env["panel"].await_args.args[2])
        await env["receipt_menu"](NS(),ctx,"quarter")
        self.assertEqual(ctx.user_data["receipt_quote"]["days"],90)
        self.assertGreater(ctx.user_data["receipt_until"],time.monotonic())
        await env["stars_menu"](NS(),ctx)
        self.assertNotIn("receipt_until",ctx.user_data)
        self.assertEqual(len(env["panel"].await_args.args[3][2]),2)
    def test_qr_handler_is_owner_only(self):
        tree=ast.parse(Path("mongo_bot.py").read_text())
        method=next(n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name=="set_payment_qr")
        self.assertIsInstance(method.body[0],ast.If)

if __name__=="__main__":unittest.main()
