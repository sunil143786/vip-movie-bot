import ast
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, AsyncMock
import search_filters as sf

ROOT=Path(__file__).resolve().parents[1]


class SpellingCorrectionTests(unittest.TestCase):
    def lookup(self,title,names):
        return sf.lookup_spelling(Mock(return_value=[(n,0.5) for n in names]),"all",title.split(),group=True)

    def test_repeated_title_only_matches_whole_word(self):
        self.assertEqual(self.lookup("rrrrrrr",["Grrr 2024.mkv","RRR 2022.mkv"]),("rrr",[]))
        self.assertEqual(self.lookup("rrrrrrr",["Grrr 2024.mkv"]),(None,[]))
        where,args=sf.build_where("all","rrr",{})
        self.assertIn("name ~* %s",where)
        self.assertEqual(args[-1],"(^|[^[:alnum:]])rrr([^[:alnum:]]|$)")

    def test_multiple_typos_and_repeats(self):
        self.assertEqual(self.lookup("gaddadar",["Gadar 2001 Hindi.mkv"])[0],"gadar")
        fixed,choices=self.lookup("gaddadar",["Gaddar 1995.mkv","Gadar 2001.mkv"])
        self.assertIsNone(fixed)
        self.assertEqual(set(choices),{"gaddar","gadar"})

    def test_do_not_change_year_or_invent_names(self):
        self.assertEqual(self.lookup("kign 2026",["King 2025.mkv"]),(None,[]))
        self.assertEqual(self.lookup("zzqz",["Gadar 2001.mkv"]),(None,[]))

    def test_corrected_query_reloads_actual_catalogue_rows(self):
        tree=ast.parse((ROOT/"bot.py").read_text())
        node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=="_uncached_search_result")
        db=Mock(side_effect=[[(0,)], [("Gadar 2001.mkv",0.7)], [(1,)], [(42,"Gadar 2001.mkv",100)]])
        env=dict(sql=db,build_where=sf.build_where,lookup_spelling=sf.lookup_spelling,PAGE_SIZE=sf.PAGE_SIZE)
        exec(compile(ast.Module(body=[node],type_ignores=[]),"bot.py","exec"),env)
        result=env["_uncached_search_result"]("all","Gaddadar",0,{},False,"group")
        self.assertEqual(result[:5],(1,1,0,[(42,"Gadar 2001.mkv",100)],"gadar"))
        self.assertIn("%gadar%",db.call_args.args[1])


class GroupSmartSettingsTests(unittest.IsolatedAsyncioTestCase):
    async def test_group_search_uses_settings_even_without_cache(self):
        tree=ast.parse((ROOT/"bot.py").read_text())
        node=next(n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name=="group_search")
        import asyncio
        settings=AsyncMock(return_value=(False,True,True,True,True,True,[]))
        listing=AsyncMock()
        env=dict(asyncio=asyncio,group_filter_enabled=lambda chat:True,is_admin=lambda uid:True,
                 group_guard=NS(settings=settings),db_query=AsyncMock(),CLEANUP_EXCLUDED=set(),
                 result_requester=lambda u:(u.id,"Member"),listing=listing)
        exec(compile(ast.Module(body=[node],type_ignores=[]),"bot.py","exec"),env)
        update=NS(effective_user=NS(id=1,is_bot=False),effective_chat=NS(id=-123),effective_message=NS(text="Gaddadar"))
        await env["group_search"](update,NS(bot_data={}))
        self.assertTrue(listing.await_args.kwargs["smart"])
        settings.return_value=(True,True,True,True,False,True,[])
        await env["group_search"](update,NS(bot_data={}))
        self.assertFalse(listing.await_args.kwargs.get("smart",False))
