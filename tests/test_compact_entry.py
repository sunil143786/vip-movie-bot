"""Regression checks for compact private welcome buttons."""
import ast
from pathlib import Path
from types import SimpleNamespace
import unittest


class CompactEntryTests(unittest.TestCase):
    def test_layout_and_routes(self):
        tree=ast.parse(Path(__file__).resolve().parents[1].joinpath("bot.py").read_text())
        home=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=="home")
        compiled=compile(ast.Module(body=[home],type_ignores=[]),"bot.py","exec")
        def button(text,**kwargs):
            return SimpleNamespace(text=text,**kwargs)
        for enabled in (True,False):
            ctx={
                "vip_features":SimpleNamespace(tr=lambda lang,en,hi: hi if lang=="hi" else en),
                "reel_enabled":lambda:enabled,
                "InlineKeyboardButton":button,
                "InlineKeyboardMarkup":lambda rows:rows,
            }
            exec(compiled,ctx)
            for lang in ("en","hi","ta","te"):
                rows=ctx["home"]("TestBot",lang)
                self.assertEqual([len(r) for r in rows],[2,2,2 if enabled else 1,2])
                self.assertEqual(rows[0][0].url,"https://t.me/TestBot?startgroup=start")
                callbacks=[b.callback_data for row in rows for b in row if hasattr(b,"callback_data")]
                expected=["plans","features","advanced"]+(["reelmenu"] if enabled else [])+["shotmenu","about","support"]
                self.assertEqual(callbacks,expected)
                self.assertEqual(rows[0][1].style,"success")
                self.assertEqual(len(callbacks),len(set(callbacks)))


if __name__=="__main__":
    unittest.main()
