import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from test_compat import bot
import help_catalog


class RetiredMediaTools(unittest.IsolatedAsyncioTestCase):
    def test_removed_features_not_advertised(self):
        for language in ("en","hi","ta","te"):
            for menu in (bot.home("ExampleBot",language),bot.advanced_menu(language)):
                keys=[getattr(button,"callback_data",None) for row in menu.inline_keyboard for button in row]
                self.assertNotIn("aiphoto",keys)
        self.assertNotIn("aiphoto",dict(help_catalog.owner_command_menu()))
        self.assertNotIn("aiphotocancel",dict(help_catalog.owner_command_menu()))
        self.assertNotIn("AI Photo",help_catalog.features_text())
        self.assertNotIn("Movie Scene Screenshots",help_catalog.features_text())
        self.assertIn("Quality, Year",help_catalog.features_text())
        self.assertIn("Streaming",help_catalog.features_text())
        self.assertIn("Download",help_catalog.features_text())

    async def test_old_callbacks_cannot_trigger_removed_tools(self):
        for action in ("aiphoto","aiphoto:cancel","aiphoto:confirm:nonce:outfit","quality:42"):
            m=NS(chat=NS(type="private"),reply_text=AsyncMock())
            u=NS(effective_user=NS(id=bot.ADMIN),callback_query=NS(data=action,message=m,answer=AsyncMock()))
            c=NS(user_data={},bot_data={})
            with patch.object(bot,"db_query",AsyncMock()) as db,patch.object(bot,"sql") as sql:
                await bot.buttons(u,c)
            db.assert_not_awaited()
            sql.assert_not_called()
            self.assertIn("removed",m.reply_text.await_args.args[0])

    async def test_admin_qr_and_welcome_photo_uploads_still_work(self):
        for caption,expected in (("/paymentqr","BHARATPE_QR_FILE_ID"),("/welcomephoto","WELCOME_PHOTO_ID")):
            m=NS(chat=NS(type="private"),photo=[NS(file_id="photo-id")],caption=caption,reply_text=AsyncMock())
            u=NS(effective_user=NS(id=bot.ADMIN),effective_message=m)
            with patch.object(bot,"db_query",AsyncMock()) as db,patch.object(bot,"sql") as sql:
                await bot.upload(u,NS(user_data={}))
            db.assert_not_awaited()
            sql.assert_not_called()
            self.assertIn(expected,m.reply_text.await_args.args[0])
