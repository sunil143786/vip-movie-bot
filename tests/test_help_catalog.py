import ast
import re
import unittest
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from test_compat import bot
import help_catalog as hc


class TestHelpCatalogue(unittest.IsolatedAsyncioTestCase):
    def update(self,uid,chat_type="private"):
        m=NS(chat=NS(type=chat_type),reply_text=AsyncMock())
        u=NS(effective_user=NS(id=uid),effective_chat=m.chat,effective_message=m)
        return u,NS(bot=NS(username="ExampleBot"),user_data={}),m

    def test_every_registered_command_documented_exactly_once(self):
        tree=ast.parse((Path(__file__).resolve().parents[1]/"bot.py").read_text())
        registered=[]
        for node in ast.walk(tree):
            if isinstance(node,ast.Call) and isinstance(node.func,ast.Name) and node.func.id=="CommandHandler":
                value=ast.literal_eval(node.args[0])
                registered.extend(value if isinstance(value,list) else [value])
        documented=hc.entries(hc.MEMBER_SECTIONS)+hc.entries(hc.ADMIN_SECTIONS)
        names=[name for name,_,_ in documented]
        self.assertEqual(sorted(registered),sorted(names))
        self.assertEqual(len(names),len(set(names)))
        self.assertLessEqual(len(hc.owner_command_menu()),100)
        self.assertTrue({"vip","coming","surprise","coupon","makecoupon","comingadd","comingremove","custombroadcast"}.issubset(dict(hc.owner_command_menu())))
        for name,_,description in documented:
            self.assertRegex(name,r"^[a-z0-9_]{1,32}$")
            self.assertTrue(1<=len(description)<=256)

    async def test_features_button_includes_all_new_features(self):
        u,c,m=self.update(bot.ADMIN+1)
        await bot.features_page(u,c)
        content=m.reply_text.await_args.args[0]
        for term in ("Anti-spam","Custom Caption","Bot Status","Refer & Earn","Free Trial","trailer",
                     "indexing","Clone","Streaming","Download","Quality Preview","Stars","BharatPe",
                     "Stylish Fonts","voice generation","AI Photo","Force Subscribe","Manual poster",
                     "Watchlist","History","Alerts","Gift VIP","Redeem"):
            self.assertIn(term,content)
        self.assertLess(len(content.encode("utf-16-le"))//2,4096)
        buttons=[getattr(b,"callback_data",None) for row in m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard for b in row]
        self.assertIn("commands",buttons)
        self.assertNotIn("adm:refresh",buttons)

    async def test_ordinary_member_only_gets_member_commands(self):
        u,c,m=self.update(bot.ADMIN+1)
        await bot.commands_page(u,c)
        m.reply_text.assert_awaited_once()
        text=m.reply_text.await_args.args[0]
        self.assertIn("/trial",text)
        self.assertIn("/refer",text)
        self.assertNotIn("/ban ",text)
        self.assertNotIn("/broadcast",text)

    async def test_admin_gets_all_commands_and_button_only_options(self):
        u,c,m=self.update(bot.ADMIN)
        await bot.commands_page(u,c)
        self.assertEqual(m.reply_text.await_count,2)
        messages=[call.args[0] for call in m.reply_text.await_args_list]
        for message in messages:
            self.assertLess(len(message.encode("utf-16-le"))//2,4096)
        text="\n".join(messages)
        for name in hc.command_names(hc.MEMBER_SECTIONS)|hc.command_names(hc.ADMIN_SECTIONS):
            self.assertRegex(text,r"/"+re.escape(name)+r"(?: |\n|$)")
        self.assertIn("Custom Caption",text)
        self.assertIn("Anti Spam",text)

    async def test_group_does_not_show_admin_commands(self):
        u,c,m=self.update(bot.ADMIN,"supergroup")
        await bot.commands_page(u,c)
        m.reply_text.assert_awaited_once()
        self.assertIn("private bot",m.reply_text.await_args.args[0])
        self.assertNotIn("/ban",m.reply_text.await_args.args[0])

    async def test_command_button_dispatch(self):
        u,c,m=self.update(bot.ADMIN+1)
        u.callback_query=NS(message=m,data="commands",answer=AsyncMock())
        await bot.buttons(u,c)
        self.assertIn("MEMBER COMMANDS",m.reply_text.await_args.args[0])

    async def test_scoped_menu_sync(self):
        class Default: pass
        class Private: pass
        class Chat:
            def __init__(self,chat_id): self.chat_id=chat_id
        mock_bot=NS(set_my_commands=AsyncMock(return_value=True))
        with patch.multiple(sys.modules["telegram"],BotCommandScopeDefault=Default,
                            BotCommandScopeAllPrivateChats=Private,BotCommandScopeChat=Chat,create=True):
            self.assertTrue(await hc.sync_menus(mock_bot,bot.ADMIN))
        calls=mock_bot.set_my_commands.await_args_list
        self.assertEqual(len(calls),3)
        group,member,owner=calls
        self.assertIsInstance(group.kwargs["scope"],Default)
        self.assertEqual(set(k for k,_ in group.args[0]),{"start","search","movies","commands","allcommands"})
        self.assertIsInstance(member.kwargs["scope"],Private)
        self.assertNotIn("ban",dict(member.args[0]))
        self.assertEqual(owner.kwargs["scope"].chat_id,bot.ADMIN)
        self.assertEqual(owner.args[0],hc.owner_command_menu())
        self.assertEqual(len(owner.args[0]),100)
        self.assertTrue(set(dict(owner.args[0])).issubset(hc.command_names(hc.MEMBER_SECTIONS)|hc.command_names(hc.ADMIN_SECTIONS)))

    async def test_menu_sync_error_does_not_break_features(self):
        cls=lambda **kwargs: NS(**kwargs)
        mock_bot=NS(set_my_commands=AsyncMock(side_effect=[True,RuntimeError("offline"),True]))
        with patch.multiple(sys.modules["telegram"],BotCommandScopeDefault=cls,
                            BotCommandScopeAllPrivateChats=cls,BotCommandScopeChat=cls,create=True):
            self.assertFalse(await hc.sync_menus(mock_bot,bot.ADMIN))
