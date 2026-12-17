import asyncio
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from test_compat import bot
import vip_reactions as vr


class TestVIPReactions(unittest.IsolatedAsyncioTestCase):
    def context(self, chat_type="private"):
        tasks = []
        def spawn(coro):
            task = asyncio.create_task(coro)
            tasks.append(task)
            return task
        c = NS(bot_data={}, user_data={}, args=[], tasks=tasks,
               application=NS(create_task=spawn),
               bot=NS(username="test_catalogue_bot", set_message_reaction=AsyncMock()))
        user = NS(id=202, first_name="VIP", is_bot=False)
        chat = NS(id=202, type=chat_type)
        m = NS(chat=chat, chat_id=chat.id, message_id=9, from_user=user,
               reply_text=AsyncMock(), reply_photo=AsyncMock(), text="Title")
        return NS(effective_user=user, effective_chat=chat, effective_message=m,
                  message=m), c, m

    async def finish(self, c):
        await asyncio.gather(*c.tasks)
        self.assertFalse(c.bot_data.get("vip_reaction_pending"))

    async def test_vip_uses_exclusive_palette_and_large_animation(self):
        u,c,m = self.context()
        db = AsyncMock(return_value=[(True,)])
        self.assertTrue(vr.for_update(u,c,"found",db))
        await self.finish(c)
        kwargs = c.bot.set_message_reaction.await_args.kwargs
        self.assertIn(kwargs["reaction"][0],vr.PALETTES["found"][1])
        self.assertTrue(kwargs["is_big"])
        self.assertEqual(kwargs["message_id"],9)
        db.assert_awaited_once()

    async def test_regular_and_group(self):
        u,c,m = self.context("supergroup")
        db = AsyncMock(return_value=[(False,)])
        self.assertTrue(vr.schedule(c,m,"found",202,db))
        await self.finish(c)
        kwargs = c.bot.set_message_reaction.await_args.kwargs
        self.assertIn(kwargs["reaction"][0],vr.PALETTES["found"][0])
        self.assertFalse(kwargs["is_big"])

    async def test_disabled_default_and_toggle_persistence(self):
        u,c,m = self.context()
        db = AsyncMock(side_effect=[[(True,)],[(False,)]])
        self.assertTrue(vr.enabled(c.bot_data))
        self.assertTrue(await vr.load_settings(db,c.bot_data))
        self.assertFalse(await vr.toggle(db,c.bot_data))
        self.assertFalse(vr.for_update(u,c,"welcome",db))
        c.bot.set_message_reaction.assert_not_awaited()
        self.assertIn("RETURNING enabled",db.await_args.args[0])

    async def test_duplicate_and_limit(self):
        u,c,m = self.context()
        db = AsyncMock()
        with patch.object(vr,"MAX_PENDING",1):
            self.assertTrue(vr.schedule(c,m,"welcome",202,db,True))
            self.assertFalse(vr.schedule(c,m,"welcome",202,db,True))
            self.assertFalse(vr.schedule(c,NS(chat=m.chat,message_id=10),"welcome",202,db,True))
        await self.finish(c)
        c.bot.set_message_reaction.assert_awaited_once()
        db.assert_not_awaited()

    async def test_api_rejection_and_timeout_are_harmless(self):
        u,c,m = self.context()
        db = AsyncMock(return_value=[(True,)])
        c.bot.set_message_reaction.side_effect = RuntimeError("emoji forbidden")
        self.assertTrue(vr.for_update(u,c,"welcome",db))
        await self.finish(c)
        async def slow(**kw):
            await asyncio.sleep(1)
        c.bot.set_message_reaction.side_effect = slow
        with patch.object(vr,"TIMEOUT",0.01):
            self.assertTrue(vr.for_update(u,c,"welcome",db))
            await self.finish(c)

    async def test_callback_targets_confirmation_not_old_button(self):
        u,c,m = self.context()
        u.message = None
        db = AsyncMock()
        self.assertFalse(vr.for_update(u,c,"trial",db,True))
        confirmation = NS(chat=m.chat,message_id=10)
        self.assertTrue(vr.for_update(u,c,"trial",db,True,confirmation))
        await self.finish(c)
        self.assertEqual(c.bot.set_message_reaction.await_args.kwargs["message_id"],10)

    async def test_search_reacts_only_after_results_and_skips_quiet_misses(self):
        u,c,m = self.context()
        with patch.object(bot,"search_result_data",return_value=(1,1,0,[(1,"Movie",100)],None,[],True)), patch.object(bot.vip_features,"record_search",AsyncMock()), patch.object(bot,"db_query",AsyncMock(return_value=[(True,)])):
            self.assertTrue(await bot.listing(m,c,name="Movie"))
            m.reply_text.assert_awaited_once()
            await self.finish(c)
        self.assertIn(c.bot.set_message_reaction.await_args.kwargs["reaction"][0],vr.PALETTES["found"][1])
        u,c,m = self.context("supergroup")
        with patch.object(bot,"search_result_data",return_value=(0,1,0,[],None,[],True)):
            self.assertFalse(await bot.listing(m,c,name="Ordinary chat",quiet=True))
        m.reply_text.assert_not_awaited()
        self.assertFalse(c.tasks)

    async def test_search_still_replies_with_reactions_off(self):
        u,c,m = self.context()
        c.bot_data["vip_reactions_enabled"] = False
        with patch.object(bot,"search_result_data",return_value=(0,1,0,[],None,[],True)), patch.object(bot.vip_features,"record_search",AsyncMock()):
            self.assertTrue(await bot.listing(m,c,name="Missing title"))
        m.reply_text.assert_awaited_once()
        self.assertFalse(c.tasks)
