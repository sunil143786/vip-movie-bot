"""Exercise menu/filter logic without a live Telegram token or database."""
import ast
import re
from html import escape
import secrets
import asyncio
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock
from search_filters import FILTERS,filter_label
from mongo_catalog import mongo_filter

tree=ast.parse(Path("mongo_bot.py").read_text())
names={"btn","markup","home_menu","back_panel","page_controls","result_parts","result_text","size_label","search_callback","filter_page","index_prepare","index_input","clear_index_wizard","index_reference","admin_action","database_page","fsub_join_request","resume_join_safely","resume_join","verification","verification_text","verification_controls"}
subset=ast.Module(body=[n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in names],type_ignores=[])
env={"InlineKeyboardButton":lambda text,**kwargs:NS(text=text,**kwargs),"InlineKeyboardMarkup":lambda rows:NS(inline_keyboard=rows),"website_url":lambda:"https://example.org","FILTERS":FILTERS,"re":re,"escape":escape,"filter_label":filter_label,"time":NS(monotonic=lambda:1)}
exec(compile(subset,"mongo_bot.py","exec"),env)

class MenuTests(unittest.IsolatedAsyncioTestCase):
    async def test_pending_join_event_delivers_file_without_approval(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from unittest.mock import patch
        target="f_"+"1"*18
        row={"target":target}
        doc={"_id":int(target[2:])}
        store=NS(state=NS(find_one=Mock(return_value=row)),get_file=Mock(return_value=doc))
        mf=NS(track_fsub_request=Mock(return_value=True),access_reason=AsyncMock(return_value=None),claim_join=Mock(side_effect=[row,None]))
        async def work(fn,*args):return fn(*args)
        deliver=AsyncMock()
        bot=NS(approve_chat_join_request=AsyncMock(),send_message=AsyncMock())
        event=NS(chat=NS(id=-1001),from_user=NS(id=123,is_bot=False),date=datetime.now(ZoneInfo("UTC")))
        c=NS(bot=bot)
        with patch.dict(env,{"STORE":store,"mf":mf,"work":work,"deliver_file":deliver,"datetime":datetime,"ZoneInfo":ZoneInfo,"LOG":Mock()}):
            await env["fsub_join_request"](NS(chat_join_request=event),c)
            await env["fsub_join_request"](NS(chat_join_request=event),c)
        deliver.assert_awaited_once_with(c,123,doc)
        bot.approve_chat_join_request.assert_not_awaited()
        bot.send_message.assert_not_awaited()

    async def test_pending_join_uses_same_full_verification_menu(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from unittest.mock import patch
        target="f_"+"1"*18
        row={"target":target}
        doc={"_id":int(target[2:])}
        store=NS(state=NS(find_one=Mock(return_value=row)),get_file=Mock(return_value=doc))
        link="https://example.org/verify"
        mf=NS(track_fsub_request=Mock(return_value=True),access_reason=AsyncMock(return_value="verify"),claim_join=Mock(side_effect=[row,None]),verify_link=AsyncMock(return_value=(link,12)))
        async def work(fn,*args):return fn(*args)
        deliver=AsyncMock()
        bot=NS(approve_chat_join_request=AsyncMock(),send_message=AsyncMock())
        event=NS(chat=NS(id=-1001),from_user=NS(id=123,is_bot=False),date=datetime.now(ZoneInfo("UTC")))
        c=NS(bot=bot)
        panel=AsyncMock()
        with patch.dict(env,{"STORE":store,"mf":mf,"work":work,"deliver_file":deliver,"datetime":datetime,"ZoneInfo":ZoneInfo,"LOG":Mock(),"panel":panel}):
            await env["fsub_join_request"](NS(chat_join_request=event),c)
            await env["fsub_join_request"](NS(chat_join_request=event),c)
            mf.verify_link.assert_awaited_once_with(store,bot,123,target)
            await env["verification"](NS(effective_user=NS(id=123)),c,target)
        bot.approve_chat_join_request.assert_not_awaited()
        deliver.assert_not_awaited()
        bot.send_message.assert_awaited_once()
        args,kwargs=bot.send_message.await_args
        self.assertEqual(args[0],123)
        self.assertTrue(args[1].startswith("✅ Join request received!"))
        self.assertIn("12 hours",args[1])
        rows=kwargs["reply_markup"].inline_keyboard
        self.assertEqual(rows,panel.await_args.args[3])
        self.assertEqual([len(r) for r in rows],[1,1,2,1])
        self.assertEqual([b.text for r in rows for b in r],["♻️ VERIFY NOW","❓ HOW TO VERIFY","💎 GET VIP","🎁 FREE TRIAL","🔙 BACK"])
        self.assertEqual(rows[0][0].url,link)
        self.assertEqual(rows[2][1].callback_data,"extra:trial")

    async def test_spelling_choice_callback(self):
        env["search_results"]=AsyncMock()
        q=NS(message=NS(chat_id=1,message_id=2))
        c=NS(bot_data={"pages":{"abc":(100,"avter",1,0,{},2,0,(),("avatar","avater"))}})
        await env["search_callback"](q,c,"ss:abc:0")
        env["search_results"].assert_awaited_once_with(q.message,c,"avatar",0,True,{})

    def test_home(self):
        rows=env["home_menu"](NS(bot=NS(username="test_bot"))).inline_keyboard
        self.assertEqual([len(r) for r in rows],[2,2,2,2])
        self.assertEqual([b.text for r in rows for b in r],["👥 ADD GROUP","💎 GET VIP","⚙️ FEATURES","⚡ ADVANCED","🎬 JK CINEMA","🎞️ REELS","ℹ️ ABOUT","💬 SUPPORT"])
        self.assertEqual(rows[3][0].style,"primary")
        self.assertEqual(rows[2][0].url,"https://example.org/cinema")
    def test_search_controls(self):
        rows=env["page_controls"]("abcdef",8,44,{"language":"hindi"},"test_bot")
        self.assertEqual(rows[0][0].text,"Hindi")
        self.assertEqual([len(r) for r in rows],[3,2,3,2])
        self.assertTrue(any(b.url and "batch_abcdef" in b.url for r in rows for b in r))
        self.assertTrue(all(len(b.callback_data.encode())<=64 for r in rows for b in r if b.callback_data))
        self.assertEqual(rows[-1][-1].url,"https://t.me/test_bot?start=movieapp")
    def test_compact_search_text(self):
        rows=[{"_id":123,"name":"Demo_Film_2025_720p_HDRip_Hindi.mkv","access":"vip","file_size":1024**2*500}]
        text=env["result_text"]("Demo & <test>",rows,1,0,"test_bot")
        self.assertIn("Demo &amp; &lt;test&gt;",text)
        self.assertIn("💎",text)
        self.assertIn("💎 500.0 MB • Demo Film 2025 720p HDRip Hindi mkv</b></a>",text)
        self.assertIn("https://t.me/test_bot?start=f_123",text)
        self.assertNotIn("━",text)
        self.assertNotIn("<blockquote>",text)
        self.assertIn("\n\n<a href=",text)
        self.assertNotIn("└",text)
        self.assertEqual(env["result_parts"]("720p Intro.mp4"),("720p Intro","","MP4"))
        self.assertEqual(env["result_parts"]("Series S02E04.mkv"),("Series S02E04","","MKV"))

    async def test_index_confirmation_keeps_access_and_checkpoint_warning(self):
        env.update(admin=lambda u:True,authorized=AsyncMock(return_value=NS(id=-1001,title="My channel")),secrets=secrets,transport=lambda:"mtproto")
        store=NS(channels=NS(find_one=Mock(return_value={"access":"vip"})),job=Mock(return_value={"next_id":3,"last_id":20}))
        async def work(fn,*args):return fn(*args)
        env.update(STORE=store,work=work)
        m=NS(reply_text=AsyncMock())
        c=NS(user_data={},bot=NS())
        await env["index_prepare"](NS(effective_message=m),c,-1001,6,20)
        msg=m.reply_text.await_args.args[0]
        self.assertIn("Skip: 5",msg)
        self.assertIn("Messages to check: 15",msg)
        self.assertIn("Access: VIP",msg)
        self.assertIn("not saved files",msg)
        self.assertEqual(c.user_data["confirm_index"][5],"vip")
        self.assertEqual(m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard[0][0].text,"✅ YES")

    async def test_admin_buttons_reject_non_owner(self):
        env["admin"]=lambda u:False
        env["work"]=AsyncMock()
        await env["admin_action"](NS(),NS(),"adm:db_toggle")
        await env["database_page"](NS(),NS(),0)
        env["work"].assert_not_awaited()

    async def test_filter_uses_mongo_selection(self):
        env["search_results"]=AsyncMock()
        q=NS(message=NS(chat_id=1,message_id=2))
        data=(100,"test",8,{"language":"hindi"},2,44,(123,))
        c=NS(bot_data={"pages":{"abc":(100,"test",1,8,{"language":"hindi"},2,44,(123,))}})
        await env["search_callback"](q,c,"sv:abc:ql:720p")
        self.assertEqual(env["search_results"].await_args.args[5],{"language":"hindi","quality":"720p"})
        query=mongo_filter("all","test",{"language":"hindi","quality":"720p"},True)
        self.assertEqual(len([r for r in query["$and"] if "search_text" in r]),2)
    async def test_page_jump_to_current_block_and_last_page(self):
        rows=env["page_controls"]("abc",160,210,{},"test_bot")
        self.assertEqual(rows[2][1].callback_data,"sj:abc:1")
        q=NS(message=NS(chat_id=1,message_id=2,edit_reply_markup=AsyncMock()))
        c=NS(bot_data={"pages":{"abc":(100,"test",1,160,{},2,210,(123,))}})
        await env["search_callback"](q,c,"sj:abc:1")
        keyboard=q.message.edit_reply_markup.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertTrue(any(b.callback_data=="sp:abc:26" for row in keyboard for b in row))
        env["search_results"]=AsyncMock()
        await env["search_callback"](q,c,"sp:abc:26")
        self.assertEqual(env["search_results"].await_args.args[3],208)

    async def test_cross_message_callback_rejected(self):
        env["search_results"]=AsyncMock()
        q=NS(message=NS(chat_id=1,message_id=99))
        c=NS(bot_data={"pages":{"abc":(100,"test",1,8,{},2,44,(123,))}})
        await env["search_callback"](q,c,"pg:abc:next")
        env["search_results"].assert_not_awaited()

if __name__=="__main__":unittest.main()
