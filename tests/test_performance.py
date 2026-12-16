import asyncio
import threading
import types
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from test_compat import bot

NS=types.SimpleNamespace


class TestConnectionReuse(unittest.IsolatedAsyncioTestCase):
    async def test_queries_use_pooled_connection(self):
        pool=MagicMock()
        connection=pool.connection.return_value.__enter__.return_value
        cursor=connection.cursor.return_value.__enter__.return_value
        cursor.description=True
        cursor.fetchall.return_value=[(1,)]
        with patch.object(bot,"DB_POOL",pool):
            self.assertEqual(bot.sql("SELECT 1"),[(1,)])
            self.assertEqual(await bot.db_query("SELECT 1"),[(1,)])
        self.assertEqual(pool.connection.call_count,2)
        self.assertEqual(cursor.execute.call_count,2)

    async def test_database_queries_run_outside_event_loop(self):
        event_thread=threading.get_ident()
        with patch.object(bot,"sql",side_effect=lambda *args:threading.get_ident()):
            self.assertNotEqual(await bot.db_query("SELECT 1"),event_thread)

    async def test_access_guard_still_denies_banned_user(self):
        m=NS(reply_text=AsyncMock())
        u=NS(effective_user=NS(id=bot.ADMIN+1),effective_chat=NS(type="private"),
             effective_message=m,message=m,callback_query=None)
        with patch.object(bot,"sql",return_value=[(True,False)]) as query:
            with self.assertRaises(bot.ApplicationHandlerStop):
                await bot.access_guard(u,None)
        query.assert_called_once()
        self.assertIn("Access restricted",m.reply_text.await_args.args[0])

    async def test_speed_admin_only(self):
        m=NS(reply_text=AsyncMock())
        u=NS(effective_user=NS(id=bot.ADMIN),effective_chat=NS(type="private"),effective_message=m)
        c=NS(bot=NS(get_me=AsyncMock()),bot_data={"index_running":True})
        with patch.object(bot,"sql",return_value=[(1,)]) as query:
            await bot.speed_command(u,c)
        query.assert_called_once_with("SELECT 1",())
        self.assertIn("Database:",m.reply_text.await_args.args[0])
        self.assertIn("Telegram API:",m.reply_text.await_args.args[0])
        self.assertIn("Index running: True",m.reply_text.await_args.args[0])
        m.reply_text.reset_mock()
        u.effective_user.id=bot.ADMIN+10
        await bot.speed_command(u,c)
        m.reply_text.assert_not_awaited()


class TestParallelUpdates(unittest.IsolatedAsyncioTestCase):
    def update(self,uid):
        return NS(effective_user=NS(id=uid),effective_chat=NS(id=uid),pre_checkout_query=None)

    async def test_other_user_is_not_blocked_and_same_user_stays_ordered(self):
        processor=bot.UserUpdateProcessor(4)
        order=[]
        started=asyncio.Event()
        release=asyncio.Event()
        async def slow():
            order.append("first-start")
            started.set()
            await release.wait()
            order.append("first-end")
        async def record(label):
            order.append(label)
        first=asyncio.create_task(processor.process_update(self.update(1),slow()))
        await asyncio.wait_for(started.wait(),1)
        second=asyncio.create_task(processor.process_update(self.update(1),record("same-user")))
        other=asyncio.create_task(processor.process_update(self.update(2),record("other-user")))
        try:
            await asyncio.wait_for(other,1)
            self.assertEqual(order,["first-start","other-user"])
        finally:
            release.set()
            await asyncio.gather(first,second)
        self.assertEqual(order,["first-start","other-user","first-end","same-user"])
        self.assertEqual(processor._user_locks,{})

    async def test_precheckout_not_blocked_by_same_users_long_batch(self):
        processor=bot.UserUpdateProcessor(4)
        start=asyncio.Event()
        release=asyncio.Event()
        checked=asyncio.Event()
        async def batch():
            start.set()
            await release.wait()
        async def checkout():
            checked.set()
        u=self.update(1)
        task=asyncio.create_task(processor.process_update(u,batch()))
        await asyncio.wait_for(start.wait(),1)
        checkout_update=self.update(1)
        checkout_update.pre_checkout_query=NS()
        try:
            await asyncio.wait_for(processor.process_update(checkout_update,checkout()),1)
            self.assertTrue(checked.is_set())
        finally:
            release.set()
            await task
