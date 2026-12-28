import ast
from pathlib import Path
import unittest

ROOT=Path(__file__).resolve().parents[1]

class ButtonColors(unittest.TestCase):
    def test_search_about_and_home_buttons_have_valid_colors(self):
        tree=ast.parse((ROOT/"bot.py").read_text())
        menus={"home","about_page","about_disclaimer","about_stats","listing","page_jump_menu","search_callback"}
        allowed={"primary","success","danger"}
        def colors(node):
            if isinstance(node,ast.Constant):
                return {node.value}
            if isinstance(node,ast.IfExp):
                return colors(node.body)|colors(node.orelse)
            self.fail("Unexpected button color expression")
        for menu in menus:
            node=next(n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name==menu)
            calls=[n for n in ast.walk(node) if isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id=="InlineKeyboardButton"]
            self.assertTrue(calls,menu)
            for call in calls:
                style=next((k.value for k in call.keywords if k.arg=="style"),None)
                self.assertIsNotNone(style,f"{menu}: {ast.unparse(call)}")
                self.assertTrue(colors(style)<=allowed)
