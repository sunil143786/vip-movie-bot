import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from test_compat import bot


def actions(markup):
    return [getattr(b,"callback_data",None) for row in markup.inline_keyboard for b in row]


MOVED = {"vf:search","vf:details","vf:watchlist","vf:history","vf:redeem","vf:gift",
         "vf:alerts","vf:language","vf:vip","vf:coupon","vf:coming","vf:surprise",
         "extra:trial","extra:refer","extra:status","ops:last","ops:recommend",
         "ops:leaderboard","ops:feedback","ops:tickets","ops:announcements","support",
         "mp:requests","mp:episodes","mp:actors","mp:reports","font","voice","aiphoto","requestmovie","trending"}


class AdvancedMenuTests(unittest.IsolatedAsyncioTestCase):
    def test_home_compact_and_all_marked_buttons_moved(self):
        for lang in ("en","hi","ta","te"):
            home=actions(bot.home("ExampleBot",lang))
            adv=actions(bot.advanced_menu(lang))
            self.assertIn("advanced",home)
            self.assertFalse((MOVED-{"support"}).intersection(home))
            self.assertIn("support",home)
            self.assertEqual(set(adv),MOVED|{"home"})
            self.assertEqual(len(adv),len(set(adv)))
            self.assertTrue({"plans","features","all","about","support"}.issubset(home))
            self.assertEqual(adv[-1],"home")

    async def test_callback_opens_localized_submenu(self):
        m=NS(chat=NS(type="private",id=202),reply_text=AsyncMock())
        u=NS(effective_chat=m.chat,effective_user=NS(id=202),effective_message=m,
             callback_query=NS(data="advanced",message=m,answer=AsyncMock()))
        c=NS(user_data={"support_mode":{"test":1},"vip_input":{"test":1}})
        with patch.object(bot,"db_query",AsyncMock(return_value=[("hi",)])):
            await bot.buttons(u,c)
        m.reply_text.assert_awaited_once()
        self.assertIn("एडवांस",m.reply_text.await_args.args[0])
        self.assertEqual(set(actions(m.reply_text.await_args.kwargs["reply_markup"])),MOVED|{"home"})
        self.assertNotIn("support_mode",c.user_data)
        self.assertNotIn("vip_input",c.user_data)
        u.callback_query.answer.assert_awaited_once()

    async def test_group_cannot_open_private_advanced_menu(self):
        m=NS(chat=NS(type="group",id=-1),reply_text=AsyncMock())
        u=NS(effective_chat=m.chat,effective_user=NS(id=202),effective_message=m)
        with patch.object(bot,"db_query",AsyncMock()) as db:
            await bot.advanced_page(u,NS())
        db.assert_not_awaited()
        m.reply_text.assert_not_awaited()

    async def test_features_page_has_submenu_and_full_catalogue(self):
        m=NS(chat=NS(type="private",id=202),reply_text=AsyncMock())
        u=NS(effective_chat=m.chat,effective_user=NS(id=202),effective_message=m)
        await bot.features_page(u,NS())
        content=m.reply_text.await_args.args[0]
        self.assertIn("Advanced Features",content)
        self.assertIn("Watchlist",content)
        self.assertIn("Support",content)
        self.assertIn("advanced",actions(m.reply_text.await_args.kwargs["reply_markup"]))
        self.assertIn("commands",actions(m.reply_text.await_args.kwargs["reply_markup"]))
