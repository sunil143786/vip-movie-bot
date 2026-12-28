import ast
import asyncio
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
import chat_cleanup

ROOT=Path(__file__).resolve().parents[1]

class GroupWelcomeTests(unittest.IsolatedAsyncioTestCase):
    async def test_fixed_two_minute_expiry_only_for_welcome(self):
        db=AsyncMock()
        message=NS(chat=NS(id=-123,type="supergroup"),message_id=42)
        with patch.object(chat_cleanup.time,"time",return_value=1000):
            await chat_cleanup.queue_group_welcome(db,message)
        sql,args=db.await_args.args
        self.assertEqual(args,(-123,42,1120,-123))
        self.assertIn("welcome=TRUE",sql)
        self.assertIn("due=EXCLUDED.due",sql)
        self.assertIn("NOT EXISTS(SELECT 1 FROM index_channels",sql)

    async def test_excluded_and_private_messages_not_scheduled(self):
        db=AsyncMock()
        await chat_cleanup.queue_group_welcome(db,NS(chat=NS(type="supergroup",id=-1),message_id=2),{-1})
        await chat_cleanup.queue_group_welcome(db,NS(chat=NS(type="private",id=1),message_id=2))
        db.assert_not_awaited()

    async def test_drain_keeps_welcome_independent_of_general_cleanup(self):
        db=AsyncMock(side_effect=[[(-123,42,True)],[]])
        bot=NS(delete_messages=AsyncMock())
        await chat_cleanup.drain_due(db,bot,set(),(ValueError,))
        self.assertIn("p.welcome OR",db.await_args_list[0].args[0])
        bot.delete_messages.assert_awaited_once_with(chat_id=-123,message_ids=[42])
        self.assertIn("DELETE FROM pending_deletes",db.await_args_list[1].args[0])

    async def test_short_message_contains_app_button_and_schedule(self):
        node=next(n for n in ast.parse((ROOT/"bot.py").read_text()).body if isinstance(n,ast.AsyncFunctionDef) and n.name=="welcome_group_members")
        sent=NS(chat=NS(type="supergroup",id=-123),message_id=42)
        db=AsyncMock(return_value=[(12,)])
        queue=AsyncMock()
        env=dict(CLEANUP_EXCLUDED=set(),time=time,asyncio=asyncio,db_query=db,
                 chat_cleanup=NS(queue_group_welcome=queue),InlineKeyboardMarkup=lambda rows:rows,
                 InlineKeyboardButton=lambda text,**kw:(text,kw))
        exec(compile(ast.Module(body=[node],type_ignores=[]),"bot.py","exec"),env)
        bot=NS(username="ExampleBot",send_message=AsyncMock(return_value=sent))
        chat=NS(id=-123,type="supergroup",title="Test")
        await env["welcome_group_members"](NS(bot=bot),chat,[NS(id=12,is_bot=False,full_name="New Member")],checked=True)
        args=bot.send_message.await_args
        self.assertIn("New Member",args.args[1])
        self.assertLess(len(args.args[1]),250)
        self.assertEqual(args.kwargs["reply_markup"][0][0][1]["url"],"https://t.me/ExampleBot?start=movieapp")
        queue.assert_awaited_once_with(db,sent,set())
