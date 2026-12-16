import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from test_compat import bot
import chat_cleanup


class TestAutoGroup(unittest.IsolatedAsyncioTestCase):
    def context(self, uid=202, text="Example Film", status="administrator"):
        chat=NS(type="supergroup",id=-1009876)
        user=NS(id=uid,is_bot=False)
        m=NS(chat=chat,chat_id=chat.id,text=text,message_id=7,reply_text=AsyncMock())
        u=NS(effective_user=user,effective_chat=chat,effective_message=m,message=m,callback_query=None)
        c=NS(bot=NS(username="TestBot",get_chat_member=AsyncMock(return_value=NS(status=status)),send_message=AsyncMock()),user_data={},bot_data={})
        return u,c,m

    def test_unconfigured_default_on_explicit_off_and_exclusions(self):
        with patch.object(bot,"sql",return_value=[(True,)]) as sql:
            self.assertTrue(bot.group_filter_enabled(-1009876))
            self.assertIn("COALESCE((SELECT enabled",sql.call_args.args[0])
            self.assertIn("TRUE",sql.call_args.args[0])
            self.assertIn("index_channels",sql.call_args.args[0])
        with patch.object(bot,"sql",return_value=[(False,)]):
            self.assertFalse(bot.group_filter_enabled(-1009876))
        with patch.object(bot,"CLEANUP_EXCLUDED",{-1009876}),patch.object(bot,"sql") as sql:
            self.assertFalse(bot.group_filter_enabled(-1009876))
            sql.assert_not_called()

    async def test_bot_added_registers_and_explains_search(self):
        u,c,m=self.context()
        u.my_chat_member=NS(chat=m.chat,old_chat_member=NS(status="left"),new_chat_member=NS(status="member"))
        with patch.object(bot,"group_filter_enabled",return_value=True),patch.object(bot,"db_query",AsyncMock()) as db:
            await bot.bot_group_membership(u,c)
        self.assertIn("TRUE,FALSE",db.await_args.args[0])
        self.assertIn("ON CONFLICT(id) DO NOTHING",db.await_args.args[0])
        self.assertIn("No enable command",c.bot.send_message.await_args.args[1])

    async def test_off_stays_off_on_rejoin(self):
        u,c,m=self.context()
        u.my_chat_member=NS(chat=m.chat,old_chat_member=NS(status="left"),new_chat_member=NS(status="member"))
        with patch.object(bot,"group_filter_enabled",return_value=False),patch.object(bot,"db_query",AsyncMock()) as db:
            await bot.bot_group_membership(u,c)
            db.assert_not_awaited()
        c.bot.send_message.assert_not_awaited()

    async def test_group_admin_can_disable_not_ordinary_member(self):
        for status,expected in (("administrator",True),("member",False)):
            u,c,m=self.context(text="/groupfilteroff",status=status)
            with patch.object(bot,"db_query",AsyncMock(return_value=[])) as db:
                with self.assertRaises(bot.ApplicationHandlerStop):
                    await bot.group_settings(u,c)
                if expected:
                    self.assertEqual(db.await_count,3)
                    self.assertIn("DELETE FROM pending_deletes",db.await_args.args[0])
                else:
                    db.assert_not_awaited()

    async def test_matching_group_search_only_schedules_matched_input(self):
        u,c,m=self.context()
        for matched in (True,False):
            with patch.object(bot,"group_filter_enabled",return_value=True),patch.object(bot.extras,"spam_check",return_value=(True,False)),patch.object(bot,"db_query",AsyncMock(return_value=[(False,False)])),patch.object(bot,"listing",AsyncMock(return_value=matched)) as listing,patch.object(chat_cleanup,"queue_message",AsyncMock()) as queue:
                await bot.group_search(u,c)
                listing.assert_awaited_once_with(m,c,name="Example Film",quiet=True,requester=(202,"Member"))
                self.assertEqual(queue.await_count,int(matched))

    async def test_quiet_no_match_no_reply_no_state(self):
        u,c,m=self.context()
        with patch.object(bot,"search_result_data",return_value=(0,1,0,[],"",[],True)) as query:
            self.assertFalse(await bot.listing(m,c,name="ordinary chatter",quiet=True))
            self.assertFalse(query.call_args.args[-1])
        m.reply_text.assert_not_awaited()
        self.assertNotIn("search_pages",c.user_data)

    async def test_banned_user_cannot_search(self):
        u,c,m=self.context()
        with patch.object(bot,"group_filter_enabled",return_value=True),patch.object(bot.extras,"spam_check",return_value=(True,False)),patch.object(bot,"db_query",AsyncMock(return_value=[(True,False)])),patch.object(bot,"listing",AsyncMock()) as listing:
            await bot.group_search(u,c)
            listing.assert_not_awaited()

    def test_group_cleanup_only_legacy_members_automatically(self):
        self.assertIn("AND delete_members",chat_cleanup.MEMBER_QUEUE_SQL)
        self.assertNotIn("delete_members",chat_cleanup.QUEUE_SQL)
        self.assertIn("COALESCE",chat_cleanup.QUEUE_SQL)
        root=Path(__file__).resolve().parents[1]
        for path in ("bot.py","media_stream.py"):
            self.assertIn('"my_chat_member"',(root/path).read_text())
