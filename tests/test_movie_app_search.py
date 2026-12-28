import ast
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock
import search_filters as sf

ROOT=Path(__file__).resolve().parents[1]
def bot_functions(names,env):
    source=ast.parse((ROOT/"bot.py").read_text())
    functions=[n for n in source.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in names]
    exec(compile(ast.Module(body=functions,type_ignores=[]),"<bot functions>","exec"),env)
    return env

class MovieAppSearchTests(unittest.IsolatedAsyncioTestCase):
    def test_group_typo_uses_catalogue_anchors_and_same_title(self):
        db=Mock(return_value=[("Example 2024 720p.mkv",0.2),("King 2025 720p.mkv",0.7)])
        self.assertEqual(sf.lookup_spelling(db,"all",["kign"],group=True)[0],"king")
        query,args=db.call_args.args
        self.assertIn("word_similarity",query)
        self.assertIn("%king%",args[-1])
        self.assertNotIn("LIMIT 5000",query)

    def test_optional_trigram_fallback_and_number_preservation(self):
        db=Mock(side_effect=[RuntimeError("no pg_trgm"),[("Example 2024.mp4",),("Pathaan 2023.mkv",)]])
        self.assertEqual(sf.lookup_spelling(db,"all",["pathan"],group=True)[0],"pathaan")
        self.assertIn("ILIKE ANY",db.call_args.args[0])
        db=Mock(return_value=[("King 2025 720p.mkv",0.7)])
        self.assertIsNone(sf.lookup_spelling(db,"all",["kign","2026"])[0])

    def test_ambiguous_names_do_not_auto_correct(self):
        db=Mock(return_value=[("Best 2024.mp4",0.5),("Bust 2024.mp4",0.5)])
        self.assertIsNone(sf.lookup_spelling(db,"all",["bast"],group=True)[0])

    def test_auto_filter_excludes_storage_and_ignores_old_toggle(self):
        db=Mock(return_value=[(True,)])
        env=bot_functions({"group_filter_enabled"},{"sql":db,"CLEANUP_EXCLUDED":{-100123}})
        check=env["group_filter_enabled"]
        self.assertFalse(check(-100123))
        db.assert_not_called()
        self.assertTrue(check(-100555))
        self.assertIn("index_channels",db.call_args.args[0])
        self.assertNotIn("filter_groups",db.call_args.args[0])

    async def test_promo_page_uses_live_count_and_correct_free_mode(self):
        db=AsyncMock(return_value=[(12345,False)])
        message=NS(reply_text=AsyncMock())
        env=bot_functions({"movie_app_page"}, {
            "vip_features":NS(private=lambda u:True),"web_portal":NS(url=lambda b:b+"/cinema"),
            "media_stream":NS(browser_base=lambda:"https://example.test"),"db_query":db,
            "daily_quota":NS(LIMIT=15),"InlineKeyboardButton":lambda text,**kw:(text,kw),
            "InlineKeyboardMarkup":lambda keys:keys})
        await env["movie_app_page"](NS(effective_message=message),NS())
        text=message.reply_text.await_args.args[0]
        self.assertIn("12,345",text)
        self.assertIn("15 files/day",text)
        self.assertNotIn("Unlimited free",text)
        keys=message.reply_text.await_args.kwargs["reply_markup"]
        self.assertEqual(keys[0][0][1]["url"],"https://example.test/cinema")
        db.return_value=[(12346,True)]
        await env["movie_app_page"](NS(effective_message=message),NS())
        self.assertIn("12,346",message.reply_text.await_args.args[0])
        self.assertIn("Unlimited free",message.reply_text.await_args.args[0])
