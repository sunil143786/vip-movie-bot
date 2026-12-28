import asyncio
import os
import sys
import unittest
from types import SimpleNamespace as NS, ModuleType
from unittest.mock import AsyncMock, Mock, patch

from aiohttp.test_utils import TestClient, TestServer
import media_stream

# Stub only the Telegram SDK in environments that do not have it installed.
try:
    from telegram.error import BadRequest, Forbidden, RetryAfter
except ImportError:
    class BadRequest(Exception): pass
    class Forbidden(Exception): pass
    class RetryAfter(Exception):
        def __init__(self,seconds): self.retry_after=seconds
    tg=ModuleType("telegram")
    tg.InlineKeyboardButton=lambda *a,**kw:None
    tg.InlineKeyboardMarkup=lambda *a,**kw:None
    err=ModuleType("telegram.error")
    err.BadRequest=BadRequest
    err.Forbidden=Forbidden
    err.RetryAfter=RetryAfter
    with patch.dict(sys.modules,{"telegram":tg,"telegram.error":err}):
        import history_index
    tg_stubs={"telegram":tg,"telegram.error":err}
else:
    import history_index
    tg_stubs={}


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_http_serves_health_while_telegram_starting(self):
        ptb=NS(bot=NS(),update_queue=asyncio.Queue())
        ready=asyncio.Event()
        app=media_stream.create_web_app(ptb,None,"secret",webhook_ready=ready)
        async with TestClient(TestServer(app)) as client:
            self.assertEqual((await client.get("/healthz")).status,200)
            denied=await client.post("/telegram",json={"update_id":1})
            self.assertEqual(denied.status,403)
            waiting=await client.post("/telegram",headers={"X-Telegram-Bot-Api-Secret-Token":"secret"},json={"update_id":1})
            self.assertEqual(waiting.status,503)
            self.assertTrue(ptb.update_queue.empty())

    async def test_registration_retries_transient_error(self):
        bot=NS(set_webhook=AsyncMock(side_effect=[OSError(),True]))
        stop=asyncio.Event()
        original=asyncio.wait_for
        async def quick_wait(awaitable,timeout):
            return await original(awaitable,timeout=0.001)
        with patch.dict(os.environ,{"WEBHOOK_URL":"https://example.test"}), patch.object(media_stream.asyncio,"wait_for",quick_wait):
            await media_stream.register_webhook(bot,"s",stop)
        self.assertEqual(bot.set_webhook.await_count,2)
        self.assertFalse(bot.set_webhook.await_args.kwargs["drop_pending_updates"])

    async def test_progress_recreates_deleted_confirmation_then_reuses_it(self):
        old=NS(edit_text=AsyncMock(side_effect=BadRequest("Message to edit not found")))
        new=NS(edit_text=AsyncMock())
        bot=NS(send_message=AsyncMock(return_value=new))
        target=history_index.ProgressTarget(bot,123,old)
        with patch.dict(sys.modules,tg_stubs):
            await target.update("first",None)
            await target.update("second",None)
        bot.send_message.assert_awaited_once_with(123,"first",reply_markup=None)
        new.edit_text.assert_awaited_once_with("second",reply_markup=None)

    async def test_progress_respects_retry_after_and_does_not_spam(self):
        old=NS(edit_text=AsyncMock(side_effect=RetryAfter(29)))
        bot=NS(send_message=AsyncMock())
        target=history_index.ProgressTarget(bot,123,old)
        with patch.dict(sys.modules,tg_stubs):
            await target.update("first",None)
            await target.update("second",None)
        old.edit_text.assert_awaited_once()
        bot.send_message.assert_not_awaited()

    async def test_flood_wait_preserves_cursor_until_success(self):
        class FloodWait(Exception):
            def __init__(self,value):self.value=value
        mt=NS(start=AsyncMock(),stop=AsyncMock(),get_messages=AsyncMock(side_effect=[FloodWait(29),[]]))
        client=Mock(return_value=mt)
        pg=ModuleType("pyrogram");pg.Client=client
        pgerr=ModuleType("pyrogram.errors");pgerr.FloodWait=FloodWait
        calls=[]
        def sql(query,args=()):
            calls.append((query,args))
            if query.startswith("WITH checkpoint"):return [(1,0)]
            if query.startswith("SELECT paused"):return [(False,)]
            return []
        bot=NS(send_message=AsyncMock(return_value=NS(edit_text=AsyncMock())))
        ctx=NS(bot=bot,bot_data={"index_job":"job","index_running":True})
        # Advance only the worker's monotonic clock; keep actual asyncio working.
        clock=[0.0]
        async def sleep(seconds):clock[0]+=seconds
        with patch.dict(sys.modules,{**tg_stubs,"pyrogram":pg,"pyrogram.errors":pgerr}),patch.dict(os.environ,{"API_ID":"1","API_HASH":"test","BOT_TOKEN":"test"}),patch.object(history_index,"time",NS(monotonic=lambda:clock[0],time=lambda:0)),patch.object(history_index.asyncio,"sleep",sleep):
            await history_index.history_worker(ctx,1,1,sql,-100123,None,"private",123,AsyncMock(),"job",transport="mtproto")
        self.assertEqual(client.call_args.kwargs["sleep_threshold"],0)
        self.assertEqual(mt.get_messages.await_count,2)
        self.assertGreaterEqual(clock[0],30)
        checkpoints=[args for query,args in calls if query.startswith("WITH checkpoint")]
        self.assertEqual(len(checkpoints),1)
        self.assertEqual(checkpoints[0][0],2)
        self.assertFalse(ctx.bot_data["index_running"])
