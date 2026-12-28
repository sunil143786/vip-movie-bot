import ast
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
import sys
from unittest.mock import patch
try:
    from telegram.error import BadRequest
except ImportError:
    class BadRequest(Exception):
        pass

ROOT=Path(__file__).resolve().parents[1]

class NavigationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        if "telegram.error" not in sys.modules:
            modules=patch.dict(sys.modules,{"telegram":NS(error=NS(BadRequest=BadRequest)),"telegram.error":NS(BadRequest=BadRequest)})
            modules.start()
            self.addCleanup(modules.stop)
        self.env=dict(InlineKeyboardButton=lambda text,**kw:(text,kw),InlineKeyboardMarkup=lambda keys:keys)
        tree=ast.parse((ROOT/"bot.py").read_text())
        names={"menu_reply","features_page","about_page","about_disclaimer","about_stats","commands_page","menu_view","MenuMessageView","MenuUpdateView"}
        exec(compile(ast.Module(body=[n for n in tree.body if isinstance(n,(ast.AsyncFunctionDef,ast.FunctionDef,ast.ClassDef)) and n.name in names],type_ignores=[]),"bot.py","exec"),self.env)
        self.m=NS(text="Welcome",photo=(),caption=None,message_id=1,edit_text=AsyncMock(),
                  edit_caption=AsyncMock(),reply_text=AsyncMock())
        self.u=NS(effective_chat=NS(type="private"),callback_query=NS(message=self.m),effective_message=self.m,effective_user=NS(id=123))
        self.c=NS(user_data={},bot=NS(username="ExampleBot"))

    async def test_about_and_back_edit_same_message(self):
        await self.env["about_page"](self.u,self.c)
        self.assertIn("ABOUT",self.m.edit_text.await_args.args[0])
        keys=self.m.edit_text.await_args.kwargs["reply_markup"]
        self.assertEqual(keys[-1][0][1]["callback_data"],"home")
        self.assertIn("𝐌𝐑 𝐉𝐊",self.m.edit_text.await_args.args[0])
        await self.env["menu_reply"](self.u,self.c,"Welcome")
        self.assertEqual(self.m.edit_text.await_args.args[0],"Welcome")
        self.m.reply_text.assert_not_awaited()

    async def test_command_creates_one_new_message(self):
        self.u.callback_query=None
        await self.env["menu_reply"](self.u,self.c,"Menu")
        self.m.reply_text.assert_awaited_once_with("Menu")
        self.m.edit_text.assert_not_awaited()

    async def test_welcome_photo_preserved_for_navigation(self):
        self.m.text=None
        self.m.photo=(object(),)
        self.m.caption="Jai Shree Krishna, Member!"
        await self.env["menu_reply"](self.u,self.c,"About",disable_web_page_preview=True)
        self.m.edit_caption.assert_awaited_once_with(caption="About")
        self.m.caption="About"
        await self.env["menu_reply"](self.u,self.c,"Welcome")
        self.assertEqual(self.m.edit_caption.await_count,2)
        self.m.reply_text.assert_not_awaited()

    async def test_payment_photo_and_actual_file_not_overwritten(self):
        self.m.text=None
        self.m.photo=(object(),)
        self.m.caption="QR PAYMENT"
        await self.env["menu_reply"](self.u,self.c,"Payment Methods")
        self.m.edit_caption.assert_not_awaited()
        self.m.reply_text.assert_awaited_once()

    async def test_duplicate_click_no_new_message(self):
        self.m.edit_text.side_effect=BadRequest("Message is not modified")
        await self.env["menu_reply"](self.u,self.c,"Menu")
        self.m.reply_text.assert_not_awaited()

    async def test_commands_are_paginated_in_place(self):
        self.env.update(help_catalog=NS(MEMBER_SECTIONS=(),command_pages=lambda *a:["One","Two"]),is_admin=lambda uid:False)
        await self.env["commands_page"](self.u,self.c,1)
        self.assertIn("Two",self.m.edit_text.await_args.args[0])
        self.assertIn("Page 2/2",self.m.edit_text.await_args.args[0])
        self.m.reply_text.assert_not_awaited()

    async def test_advanced_module_page_keeps_buttons_and_adds_back(self):
        class Markup:
            def __init__(self,keys): self.inline_keyboard=keys
        self.env.update(InlineKeyboardMarkup=Markup,InlineKeyboardButton=lambda text,**kw:NS(text=text,**kw))
        view=self.env["menu_view"](self.u,self.c)
        await view.effective_message.reply_text("Profile",reply_markup=Markup([[NS(text="Refresh",callback_data="vf:vip")]]))
        rows=self.m.edit_text.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertEqual(rows[0][0].callback_data,"vf:vip")
        self.assertEqual(rows[-1][0].callback_data,"advanced")
        self.m.reply_text.assert_not_awaited()

    async def test_about_disclaimer_back(self):
        await self.env["about_disclaimer"](self.u,self.c)
        self.assertEqual(self.m.edit_text.await_args.kwargs["reply_markup"][-1][0][1]["callback_data"],"about")

    async def test_stats_member_counts_owner_only(self):
        import time
        db=AsyncMock(side_effect=[[(234,)],[(234,)],[(18,3)]])
        self.env.update(db_query=db,ADMIN=999,time=time)
        await self.env["about_stats"](self.u,self.c)
        text=self.m.edit_text.await_args.args[0]
        self.assertIn("234",text)
        self.assertNotIn("Registered bot users",text)
        self.assertEqual(db.await_count,1)
        self.u.effective_user.id=999
        await self.env["about_stats"](self.u,self.c)
        self.assertIn("Registered bot users: 18",self.m.edit_text.await_args.args[0])
        self.assertIn("Active VIP: 3",self.m.edit_text.await_args.args[0])

    async def test_new_welcome_photo_is_editable(self):
        self.m.text=None
        self.m.photo=(object(),)
        self.m.caption="ᴄʀᴇᴀᴛᴇᴅ ʙʏ ᴍʀ ᴊᴋ"
        await self.env["about_page"](self.u,self.c)
        self.m.edit_caption.assert_awaited_once()
        self.m.reply_text.assert_not_awaited()

    async def test_features_only_command_categories_and_home(self):
        self.env["is_admin"]=lambda uid:False
        await self.env["features_page"](self.u,self.c)
        keys=self.m.edit_text.await_args.kwargs["reply_markup"]
        self.assertEqual([row[0][1]["callback_data"] for row in keys],
                         ["cmdcat:admin:0","cmdcat:member:0","cmdcat:group:0","home"])

    async def test_admin_panel_button_only_for_authorized_admin(self):
        self.env["is_admin"]=lambda uid:uid==123
        await self.env["features_page"](self.u,self.c)
        keys=self.m.edit_text.await_args.kwargs["reply_markup"]
        self.assertEqual(keys[0][0][1]["callback_data"],"adm:refresh")
        self.assertEqual(keys[0][0][1]["style"],"success")
        self.u.effective_user.id=999
        await self.env["features_page"](self.u,self.c)
        keys=self.m.edit_text.await_args.kwargs["reply_markup"]
        self.assertNotIn("adm:refresh",[b[1].get("callback_data") for row in keys for b in row])

    async def test_admin_catalogue_kept_private(self):
        self.env["is_admin"]=lambda uid:False
        await self.env["commands_page"](self.u,self.c,category="admin")
        self.assertIn("only to authorized bot admins",self.m.edit_text.await_args.args[0])

    async def test_group_category_uses_only_actual_group_commands(self):
        rows=(("mixed",(("groupguard","","Guard"),("backup","","Private backup"),("groupmod","","Moderate"))),)
        def render(sections,heading,*args):
            return [heading+" "+",".join(row[0] for _,group in sections for row in group)]
        self.env.update(is_admin=lambda uid:False,help_catalog=NS(admin_sections=lambda *a:rows,command_pages=render))
        await self.env["commands_page"](self.u,self.c,category="group")
        body=self.m.edit_text.await_args.args[0]
        self.assertIn("groupguard",body)
        self.assertIn("groupmod",body)
        self.assertNotIn("backup",body)
