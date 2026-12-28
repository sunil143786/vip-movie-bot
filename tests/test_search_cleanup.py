import ast
import asyncio
import logging
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
import chat_cleanup

class SearchCleanupTest(unittest.IsolatedAsyncioTestCase):
    def setup_messages(self):
        chat = NS(id=-100, type="supergroup")
        return NS(chat=chat,message_id=7,from_user=NS(is_bot=False),delete=AsyncMock()), NS(chat=chat,message_id=8)

    async def test_request_now_result_ten_minutes(self):
        query, result = self.setup_messages()
        db = AsyncMock(side_effect=[[(7,), (8,)], []])
        with patch.object(chat_cleanup.time,"time",return_value=1000):
            await chat_cleanup.queue_group_search(db,query,result)
        self.assertEqual(db.await_args_list[0].args[1],(-100,[8,7],[1600,1000],-100))
        query.delete.assert_awaited_once()
        self.assertEqual(db.await_args_list[1].args[1],(-100,7))

    async def test_request_delete_failure_keeps_retry(self):
        query, result = self.setup_messages()
        query.delete.side_effect = TimeoutError()
        db = AsyncMock(return_value=[(7,), (8,)])
        await chat_cleanup.queue_group_search(db,query,result)
        self.assertEqual(db.await_count,1)
        query.delete.assert_awaited_once()

    async def test_excluded_and_automatic_forward(self):
        query,result=self.setup_messages()
        db=AsyncMock(return_value=[(8,)])
        await chat_cleanup.queue_group_search(db,query,result,{-100})
        db.assert_not_awaited()
        query.is_automatic_forward=True
        await chat_cleanup.queue_group_search(db,query,result)
        self.assertEqual(db.await_args.args[1][1],[8])
        query.delete.assert_not_awaited()

    async def test_sticker_fixed_expiry(self):
        _,result=self.setup_messages()
        db=AsyncMock()
        with patch.object(chat_cleanup.time,"time",return_value=1000):
            await chat_cleanup.queue_search_sticker(db,result)
        self.assertEqual(db.await_args.args[1],(-100,[8],[1020],-100))

    async def test_worker_search_expiry_independent_of_general_delete(self):
        db=AsyncMock(side_effect=[[(-100,8,True)],[]])
        bot=NS(delete_messages=AsyncMock())
        await chat_cleanup.drain_due(db,bot,set(),(ValueError,))
        self.assertIn("p.welcome OR p.group_search OR",db.await_args_list[0].args[0])
        bot.delete_messages.assert_awaited_once_with(chat_id=-100,message_ids=[8])

    async def test_sticker_job_finishes_on_result_and_preserves_retry_on_error(self):
        node=next(n for n in ast.parse((Path(__file__).resolve().parents[1]/"bot.py").read_text()).body if isinstance(n,ast.ClassDef) and n.name=="SearchSticker")
        queue=AsyncMock()
        forget=AsyncMock()
        env=dict(asyncio=asyncio,time=time,logging=logging,SEARCH_STICKER_IO={},SEARCH_STICKER_LIFETIME=.1,
                 chat_cleanup=NS(queue_search_sticker=queue,forget_search_cleanup=forget),
                 db_query=AsyncMock(),CLEANUP_EXCLUDED=set())
        exec(compile(ast.Module(body=[node],type_ignores=[]),"bot.py","exec"),env)
        sent=NS(message_id=10,sticker=NS(file_id="cached"),delete=AsyncMock())
        m=NS(reply_sticker=AsyncMock(return_value=sent))
        loading=env["SearchSticker"](m,None)
        state=dict(active={-100},file_id="cached",pause=0)
        async def register(*args): loading.finish()
        queue.side_effect=register
        await loading._run(state,-100,0)
        sent.delete.assert_awaited_once()
        forget.assert_awaited_once()
        self.assertEqual(state["active"],set())
        sent.delete.side_effect=TimeoutError()
        forget.reset_mock()
        loading=env["SearchSticker"](m,None)
        state["active"].add(-100)
        await loading._run(state,-100,0)
        forget.assert_not_awaited()
        self.assertEqual(state["active"],set())
