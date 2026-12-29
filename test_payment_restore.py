import ast
import os
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock,MagicMock,AsyncMock,patch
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
        self.assertIn(("🧾 BHARATPE RECEIPT / UTR","pay:receipt"),rows[0])
        self.assertIn(("⭐ TELEGRAM STARS","pay:plans"),rows[1])
        self.assertEqual(rows[2],[("🎟️ Redeem Code","extra:coupon"),("👑 My VIP","vipstatus")])
        self.assertIn("previous receipt review only",env["panel"].await_args.args[2])
        self.assertNotIn("Discount Coupon",str(rows))
        self.assertNotIn("pay:botpreview",str(rows))
        await env["stars_menu"](NS(),ctx)
        self.assertNotIn("Discount Coupon",str(env["panel"].await_args.args[3]))
        env["admin"]=lambda _:True
        await env["pay_menu"](NS(),ctx)
        self.assertEqual(env["panel"].await_args.args[3],rows)
        self.assertNotIn("pay:admin",str(rows))
        env["admin"]=lambda _:False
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


    def test_channel_approval_owner_only(self):
        with patch.dict(os.environ,{"LOG_CHANNEL_ID":"-1001234567890"}):
            self.assertTrue(mf.can_approve_payment(1,"channel",-1001234567890,1))
            self.assertTrue(mf.can_approve_payment(1,"private",1,1))
            self.assertFalse(mf.can_approve_payment(2,"channel",-1001234567890,1))
            self.assertFalse(mf.can_approve_payment(1,"channel",-1001234567891,1))
            self.assertFalse(mf.can_approve_payment(1,"group",-1001234567890,1))
    async def test_receipt_delivered_private_and_scoped(self):
        import sys
        telegram=NS(InlineKeyboardButton=lambda text,**kw:NS(text=text,**kw),
                    InlineKeyboardMarkup=lambda rows:NS(inline_keyboard=rows))
        bot=NS(send_message=AsyncMock(),get_chat=AsyncMock(return_value=NS(type="channel",username=None,active_usernames=[])))
        with patch.dict(sys.modules,{"telegram":telegram}),patch.dict(os.environ,{"LOG_CHANNEL_ID":"-1001234567890"}):
            for website in (True,False):
                bot.send_message.reset_mock()
                result=await mf.notify_receipt(bot,1,"utr:"+"a"*24,{"price":9,"days":7},"123456789012","member_private",website)
                self.assertEqual(result,{"owner":True,"channel":True})
                owner,channel=bot.send_message.await_args_list
                self.assertEqual(owner.args[0],1)
                self.assertIn("123456789012",owner.args[1])
                self.assertEqual(channel.args[0],-1001234567890)
                self.assertNotIn("123456789012",channel.args[1])
                self.assertNotIn("member_private",channel.args[1])
                self.assertIn("WEBSITE VIP" if website else "BOT VIP",channel.args[1])
                button=channel.kwargs["reply_markup"].inline_keyboard[0][0]
                self.assertEqual(button.callback_data,("pay:webapprove:" if website else "pay:approve:")+"utr:"+"a"*24)
            bot.send_message.reset_mock()
            bot.get_chat.return_value=NS(type="channel",username="public",active_usernames=[])
            result=await mf.notify_receipt(bot,1,"utr:"+"a"*24,{"price":9,"days":7},"123456789012","member",True)
            self.assertEqual(result,{"owner":True,"channel":False})
            self.assertEqual(bot.send_message.await_count,1)
            bot.send_message.reset_mock()
            bot.get_chat.return_value=NS(type="channel",username=None)
            bot.send_message.side_effect=[RuntimeError("DM blocked"),None]
            result=await mf.notify_receipt(bot,1,"utr:"+"a"*24,{"price":9,"days":7},"123456789012","member",True)
            self.assertEqual(result,{"owner":False,"channel":True})
    def test_receipts_grant_only_their_own_scope(self):
        import sys
        pymongo=NS(ReturnDocument=NS(BEFORE=False))
        store=NS(state=Mock(),members=Mock(),db=MagicMock(),files=NS(name="files_123"))
        session=Mock()
        store.db.client.start_session.return_value.__enter__.return_value=session
        session.with_transaction.side_effect=lambda fn:fn(session)
        accounts=store.db.__getitem__.return_value
        accounts.update_one.return_value.matched_count=1
        with patch.dict(sys.modules,{"pymongo":pymongo}):
            store.state.find_one_and_update.return_value={"web_user":"demo","days":7}
            self.assertTrue(mf.approve_utr(store,"utr:test",True))
            self.assertEqual(store.state.find_one_and_update.call_args.args[0]["web_user"],{"$exists":True})
            self.assertEqual(accounts.update_one.call_args.args[0],{"_id":"demo"})
            self.assertEqual(accounts.update_one.call_args.args[1][0]["$set"]["vip_expiry"]["$add"][1],7*86400)
            store.members.update_one.assert_not_called()
            accounts.update_one.reset_mock()
            from mongo_owner import OWNER_ID
            store.state.find_one_and_update.return_value={"web_user":OWNER_ID,"days":7}
            store.state.update_one.return_value.matched_count=0
            store.state.update_one.return_value.upserted_id=OWNER_ID
            self.assertTrue(mf.approve_utr(store,"utr:owner",True))
            self.assertEqual(store.state.update_one.call_args.args[0],{"_id":OWNER_ID})
            self.assertTrue(store.state.update_one.call_args.kwargs["upsert"])
            accounts.update_one.assert_not_called()
            store.state.find_one_and_update.return_value={"uid":123,"days":30}
            self.assertTrue(mf.approve_utr(store,"utr:test2",False))
            self.assertEqual(store.state.find_one_and_update.call_args.args[0]["web_user"],{"$exists":False})
            self.assertEqual(store.members.update_one.call_args.args[0],{"_id":123})
            accounts.update_one.assert_not_called()
            store.state.find_one_and_update.return_value=None
            self.assertFalse(mf.approve_utr(store,"utr:test2",False))
            self.assertEqual(store.members.update_one.call_count,1)


    async def test_event_log_private_channel_and_failure(self):
        bot=NS(send_message=AsyncMock(),get_chat=AsyncMock(return_value=NS(type="channel",username=None,active_usernames=[])))
        with patch.dict(os.environ,{"LOG_CHANNEL_ID":"-1001234567890"}),patch.object(mf,"_log_retry_at",0):
            self.assertEqual(await mf.event_log(bot,"#NewUser"),"OK")
            self.assertEqual(bot.send_message.await_args.kwargs["chat_id"],-1001234567890)
            self.assertEqual(bot.send_message.await_args.kwargs["text"],"#NewUser")
            bot.send_message.reset_mock()
            bot.get_chat.return_value=NS(type="channel",username="public")
            self.assertEqual(await mf.event_log(bot,"#Verification"),"NotPrivate")
            bot.send_message.assert_not_awaited()
            self.assertEqual(await mf.event_log(bot,"#Deploy"),"CoolingDown")
            bot.get_chat.return_value=NS(type="channel",username=None)
            self.assertEqual(await mf.event_log(bot,"#LogTest",force=True),"OK")
            bot.send_message.side_effect=RuntimeError()
            self.assertEqual(await mf.event_log(bot,"#BotStartup"),"RuntimeError")
    def test_new_user_once_and_log_formats(self):
        store=NS(users=Mock())
        store.users.update_one.return_value=NS(upserted_id=123)
        self.assertEqual(mf.register_referral(store,123,""),(True,False))
        store.users.update_one.return_value=NS(upserted_id=None)
        self.assertEqual(mf.register_referral(store,123,""),(False,False))
        user=NS(id=123,full_name="Demo User",username="demo")
        self.assertIn("#NewUser",mf.member_log_text(user,"test_bot","new"))
        msg=mf.member_log_text(user,"test_bot","verify",expiry=mf.now()+3600)
        self.assertIn("#Verification",msg);self.assertIn("SoftURL",msg);self.assertIn("IST",msg)
    def test_verification_returns_expiry_only_on_consumed_token(self):
        import sys
        store=NS(users=Mock(),state=Mock())
        store.state.find_one.return_value={"verify_enabled":True,"verify_hours":12}
        store.users.find_one_and_update.return_value={"verification":{"target":"f_test"},"verified_until":0}
        with patch.dict(sys.modules,{"pymongo":NS(ReturnDocument=NS(BEFORE=False))}),patch.object(mf,"now",return_value=100):
            self.assertEqual(mf.complete_verification(store,123,"a"*32),("f_test",43300))
            store.users.find_one_and_update.return_value=None
            self.assertIsNone(mf.complete_verification(store,123,"a"*32))

if __name__=="__main__":unittest.main()
