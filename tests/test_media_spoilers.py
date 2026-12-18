import os
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from test_compat import bot
import media_spoilers as spoilers


class TestMediaSpoilers(unittest.IsolatedAsyncioTestCase):
    def test_defaults_and_only_supported_media(self):
        c = NS(bot_data={})
        for kind in ("photo", "video"):
            self.assertEqual(spoilers.send_kwargs(c, kind), {"has_spoiler": True})
        for kind in ("document", "text", "audio"):
            self.assertEqual(spoilers.send_kwargs(c, kind), {})
        self.assertEqual(spoilers.send_kwargs(None, "photo"), {"has_spoiler": True})
        sql = Mock()
        spoilers.setup(sql)
        self.assertIn("DEFAULT TRUE", sql.call_args_list[0].args[0])
        self.assertIn("ON CONFLICT DO NOTHING", sql.call_args_list[1].args[0])

    async def test_admin_toggle_persists_at_restart(self):
        data = {}
        db = AsyncMock(side_effect=[[(False,)], [(False,)], [(True,)]])
        self.assertFalse(await spoilers.toggle(db, data))
        fresh = {}
        self.assertFalse(await spoilers.load_settings(db, fresh))
        self.assertEqual(spoilers.send_kwargs(NS(bot_data=fresh),"video"), {"has_spoiler": False})
        self.assertTrue(await spoilers.toggle(db, fresh))
        self.assertIn("NOT enabled", db.await_args.args[0])

    async def test_admin_only_callback(self):
        for uid, chat in ((bot.ADMIN,"private"),(202,"private"),(bot.ADMIN,"group")):
            m = NS(chat=NS(type=chat), reply_text=AsyncMock())
            u = NS(callback_query=NS(message=m,data="adm:spoilertoggle",answer=AsyncMock()),effective_user=NS(id=uid))
            c = NS(user_data={},bot_data={})
            with patch.object(bot,"db_query",AsyncMock(return_value=[(False,)])) as db, patch.object(bot.extras,"admin_page",AsyncMock()) as page:
                await bot.buttons(u,c)
            if uid==bot.ADMIN and chat=="private":
                db.assert_awaited_once()
                page.assert_awaited_once()
                self.assertFalse(spoilers.enabled(c.bot_data))
            else:
                db.assert_not_awaited()
                page.assert_not_awaited()

    async def test_admin_menu_has_label_and_action(self):
        m=NS(reply_text=AsyncMock())
        c=NS(bot_data={"media_spoilers_enabled":False})
        await bot.extras.admin_page(m,AsyncMock(return_value=[(True,True,True,"")]),c)
        buttons=[b for row in m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard for b in row]
        control=next(b for b in buttons if b.callback_data=="adm:spoilertoggle")
        self.assertIn("OFF",control.text)

    async def test_welcome_photo_toggle_and_existing_text_fallback(self):
        for flag in (True,False):
            m=NS(reply_text=AsyncMock(),reply_photo=AsyncMock())
            u=NS(effective_chat=NS(type="private"),effective_user=NS(id=202,first_name="VIP"),effective_message=m,message=m)
            c=NS(bot=NS(username="test_bot"),args=[],user_data={},bot_data={"media_spoilers_enabled":flag})
            def sql(q,args=()):
                if q.startswith("SELECT enabled,minutes"): return [(True,10)]
                if q.startswith("SELECT welcome"): return [("Custom welcome",)]
                return []
            with patch.dict(os.environ,{"WELCOME_PHOTO_ID":"configured-photo"}),patch.object(bot,"sql",side_effect=sql):
                await bot.start(u,c)
            self.assertEqual(m.reply_photo.await_args.kwargs["has_spoiler"],flag)
            self.assertIn("Custom welcome",m.reply_photo.await_args.kwargs["caption"])
            self.assertIn("reply_markup",m.reply_photo.await_args.kwargs)
            m.reply_text.assert_not_awaited()
            m.reply_photo.reset_mock()
            with patch.dict(os.environ,{"WELCOME_PHOTO_ID":""}),patch.object(bot,"sql",side_effect=sql):
                await bot.start(u,c)
            m.reply_photo.assert_not_awaited()
            m.reply_text.assert_awaited_once()

    async def test_catalogue_video_photo_document_keep_protection_and_buttons(self):
        for flag in (True,False):
            for kind in ("video","photo","document"):
                m=NS(reply_text=AsyncMock(),reply_video=AsyncMock(),reply_photo=AsyncMock(),reply_document=AsyncMock())
                u=NS(effective_chat=NS(type="private"),effective_user=NS(id=202),effective_message=m)
                c=NS(bot_data={"media_spoilers_enabled":flag})
                async def db(q,args=()):
                    if q.startswith("SELECT name,description"):return [("Movie.mp4","","file",kind,"free",100)]
                    if q.startswith("SELECT enabled,minutes"):return [(True,10)]
                    if q.startswith("SELECT protect"):return [(True,)]
                    return []
                keys=[[bot.InlineKeyboardButton("Streaming",callback_data="browser:watch:42")]]
                with patch.object(bot,"db_query",AsyncMock(side_effect=db)),patch.object(bot,"subscription_ok",AsyncMock(return_value=True)),patch.object(bot,"active",return_value=True),patch.object(bot,"file_action_keys",AsyncMock(return_value=keys)),patch.object(bot.vip_features,"record_delivery",AsyncMock()),patch.object(bot.operations,"record_delivery",AsyncMock()),patch.object(bot.extras,"qualify_referral",AsyncMock(return_value=[])):
                    self.assertTrue(await bot.deliver_file(u,c,42))
                kwargs=getattr(m,"reply_"+kind).await_args.kwargs
                self.assertTrue(kwargs["protect_content"])
                self.assertTrue(kwargs["caption"].endswith("💎 Premium Access"))
                self.assertNotIn("10 minutes",kwargs["caption"])
                self.assertNotIn("Browser access disabled",kwargs["caption"])
                self.assertEqual(kwargs["reply_markup"].inline_keyboard[0][0].callback_data,"browser:watch:42")
                if kind=="document":
                    self.assertNotIn("has_spoiler",kwargs)
                else:
                    self.assertEqual(kwargs["has_spoiler"],flag)
