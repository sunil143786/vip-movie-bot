import string
import time
import types
import unicodedata
import unittest
from unittest.mock import AsyncMock,patch

from test_compat import bot
from font_styles import generate_styles,STYLE_MAPS

NS=types.SimpleNamespace


class TestFontStyles(unittest.TestCase):
    def test_complete_assigned_unicode_mappings(self):
        for label,table in STYLE_MAPS:
            styled=(string.ascii_letters+string.digits).translate(table)
            self.assertEqual(len(styled),62,label)
            self.assertTrue(all(unicodedata.category(ch)!="Cn" for ch in styled),label)

    def test_english_and_hindi_with_punctuation(self):
        styles=dict(generate_styles("Vip 99 • जय श्री कृष्ण"))
        self.assertEqual(styles["Bold"],"𝐕𝐢𝐩 𝟗𝟗 • जय श्री कृष्ण")
        self.assertEqual(styles["Circle"],"Ⓥⓘⓟ ⑨⑨ • जय श्री कृष्ण")
        self.assertIn("जय श्री कृष्ण",styles["Royal"])
        self.assertGreaterEqual(len(styles),12)

    def test_non_latin_and_limits(self):
        self.assertEqual(len(generate_styles("जयनाथ")),3)
        with self.assertRaises(ValueError):
            generate_styles(" ")
        with self.assertRaises(ValueError):
            generate_styles("x"*81)


class TestFontMenu(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.premium=patch.object(bot,"active",return_value=True)
        self.premium.start()
        self.addCleanup(self.premium.stop)

    def context(self):
        m=NS(text="",reply_text=AsyncMock())
        u=NS(effective_user=NS(id=bot.ADMIN+100),effective_chat=NS(type="private"),effective_message=m)
        c=NS(args=[],user_data={})
        return u,c,m

    async def test_direct_command_has_safe_copy_buttons(self):
        u,c,m=self.context()
        c.args=["Vip","<&>"]
        await bot.font_command(u,c)
        response=m.reply_text.await_args
        self.assertIn("&lt;&amp;&gt;",response.args[0])
        self.assertNotIn("<&>",response.args[0])
        keyboard=response.kwargs["reply_markup"].inline_keyboard
        self.assertEqual(keyboard[0][0].copy_text.text,"𝐕𝐢𝐩 <&>")
        self.assertFalse(c.user_data.get("font_until"))

    async def test_font_mode_styles_next_text_then_searches_again(self):
        u,c,m=self.context()
        await bot.font_command(u,c)
        self.assertGreater(c.user_data["font_until"],time.time())
        m.text="Jaynath"
        with patch.object(bot,"listing",AsyncMock()) as listing,patch.object(bot,"sql",return_value=[(True,)]):
            await bot.text_search(u,c)
            listing.assert_not_awaited()
            self.assertNotIn("font_until",c.user_data)
            m.text="Authorized example"
            await bot.text_search(u,c)
            listing.assert_awaited_once_with(m,c,name="Authorized example")

    async def test_utr_is_not_styled_if_payment_pending(self):
        u,c,m=self.context()
        c.user_data["font_until"]=time.time()+100
        m.text="123456789012"
        with patch.object(bot,"sql",return_value=[("month",)]),patch.object(bot,"submit_utr",AsyncMock()) as submit:
            await bot.text_search(u,c)
            submit.assert_awaited_once()
            self.assertTrue(c.user_data.get("font_until"))

    async def test_font_mode_expiry_or_cancel(self):
        u,c,m=self.context()
        c.user_data["font_until"]=time.time()-1
        m.text="Authorized sample"
        with patch.object(bot,"listing",AsyncMock()) as listing,patch.object(bot,"sql",return_value=[(True,)]):
            await bot.text_search(u,c)
            listing.assert_awaited_once()
        await bot.font_begin(u,c)
        await bot.font_cancel(u,c)
        self.assertNotIn("font_until",c.user_data)
