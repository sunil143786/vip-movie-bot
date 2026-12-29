"""Exercise menu/filter logic without a live Telegram token or database."""
import ast
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock
from search_filters import FILTERS,filter_label
from mongo_catalog import mongo_filter

tree=ast.parse(Path("mongo_bot.py").read_text())
names={"btn","markup","home_menu","back_panel","page_controls","search_callback","filter_page"}
subset=ast.Module(body=[n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in names],type_ignores=[])
env={"InlineKeyboardButton":lambda text,**kwargs:NS(text=text,**kwargs),"InlineKeyboardMarkup":lambda rows:NS(inline_keyboard=rows),"website_url":lambda:"https://example.org","FILTERS":FILTERS,"filter_label":filter_label,"time":NS(monotonic=lambda:1)}
exec(compile(subset,"mongo_bot.py","exec"),env)

class MenuTests(unittest.IsolatedAsyncioTestCase):
    def test_home(self):
        rows=env["home_menu"](NS(bot=NS(username="test_bot"))).inline_keyboard
        self.assertEqual([len(r) for r in rows],[2,2,2,2])
        self.assertEqual([b.text for r in rows for b in r],["👥 ADD GROUP","💎 GET VIP","⚙️ FEATURES","⚡ ADVANCED","🎬 JK CINEMA","🎞️ REELS","ℹ️ ABOUT","💬 SUPPORT"])
        self.assertEqual(rows[3][0].style,"primary")
        self.assertEqual(rows[2][0].url,"https://example.org/cinema")
    def test_search_controls(self):
        rows=env["page_controls"]("abcdef",8,44,{"language":"hindi"},"test_bot")
        self.assertIn("Hindi",rows[0][0].text)
        self.assertTrue(any(b.url and "batch_abcdef" in b.url for r in rows for b in r))
        self.assertTrue(all(len(b.callback_data.encode())<=64 for r in rows for b in r if b.callback_data))
    async def test_filter_uses_mongo_selection(self):
        env["search_results"]=AsyncMock()
        q=NS(message=NS(chat_id=1,message_id=2))
        data=(100,"test",8,{"language":"hindi"},2,44,(123,))
        c=NS(bot_data={"pages":{"abc":(100,"test",1,8,{"language":"hindi"},2,44,(123,))}})
        await env["search_callback"](q,c,"sv:abc:ql:720p")
        self.assertEqual(env["search_results"].await_args.args[5],{"language":"hindi","quality":"720p"})
        query=mongo_filter("all","test",{"language":"hindi","quality":"720p"},True)
        self.assertEqual(len([r for r in query["$and"] if "search_text" in r]),2)
    async def test_cross_message_callback_rejected(self):
        env["search_results"]=AsyncMock()
        q=NS(message=NS(chat_id=1,message_id=99))
        c=NS(bot_data={"pages":{"abc":(100,"test",1,8,{},2,44,(123,))}})
        await env["search_callback"](q,c,"pg:abc:next")
        env["search_results"].assert_not_awaited()

if __name__=="__main__":unittest.main()
