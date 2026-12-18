import unittest
import asyncio
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
import chat_cleanup as cleanup


def message(chat=202, kind="private", mid=10, **kwargs):
    return NS(chat=NS(id=chat,type=kind),message_id=mid,
              from_user=NS(is_bot=False),**kwargs)


class FakeBot:
    def __init__(self, token):
        self.token = token

    async def send_message(self, chat_id, text):
        return message(chat_id,"private" if chat_id>0 else "supergroup")

    async def send_photo(self, chat_id, photo, **kwargs):
        return message(chat_id,mid=11)

    async def send_document(self, chat_id, document, **kwargs):
        return message(chat_id,mid=12)

    async def send_invoice(self, chat_id, **kwargs):
        return message(chat_id,mid=14)


class TestChatCleanup(unittest.IsolatedAsyncioTestCase):
    async def test_member_commands_and_media_scheduled(self):
        db = AsyncMock()
        handler = cleanup.incoming_handler(db)
        with patch.object(cleanup.time,"time",return_value=1000):
            await handler(NS(message=message(text="/start")),None)
            await handler(NS(message=message(mid=11,photo=[1])),None)
            await handler(NS(message=message(-1005,"supergroup",text="hello")),None)
        self.assertEqual(db.await_count,3)
        self.assertEqual(db.await_args_list[0].args[1],(202,10,1000,True,202,202))
        self.assertEqual(db.await_args_list[2].args[1],(-1005,10,1000,False,-1005,-1005))
        sql=db.await_args.args[0]
        self.assertIn("%s+minutes*60",sql)
        self.assertIn("AND enabled",sql)
        self.assertIn("filter_groups",sql)
        self.assertIn("index_channels",sql)
        self.assertIn("ON CONFLICT DO NOTHING",sql)

    async def test_exclusions(self):
        db=AsyncMock()
        handler=cleanup.incoming_handler(db,cleanup.excluded_chats("-1001",None,"-1002",""))
        bot_msg=message(text="bot")
        bot_msg.from_user.is_bot=True
        for item in [message(-1001,"supergroup",text="protected"),
                     message(-1002,"supergroup",text="storage"),
                     message(-1007,"channel",text="post"),
                     message(dice=1),message(successful_payment=1),
                     message(refunded_payment=1),message(new_chat_members=[1]),
                     message(text="auto",is_automatic_forward=True),
                     message(text="anon",sender_chat=NS()),bot_msg,None]:
            await handler(NS(message=item),None)
        db.assert_not_awaited()

    async def test_bot_replies_scheduled_once_and_return_message(self):
        db=AsyncMock()
        bot=cleanup.make_bot("token",db,{-1001},202,FakeBot)
        result=await bot.send_message(202,"reply")
        self.assertEqual(result.message_id,10)
        await bot.send_photo(202,"photo")
        await bot.send_document(202,"file")
        await bot.send_message(-1001,"log")
        await bot.send_invoice(202)
        await bot.send_document(202,"backup",filename="vip-backup-1.json.gz")
        self.assertEqual(db.await_count,3)

    async def test_welcome_text_photo_not_queued_but_other_sends_are(self):
        db=AsyncMock()
        bot=cleanup.make_bot("token",db,base_class=FakeBot)
        with cleanup.keep_welcome():
            self.assertEqual((await bot.send_message(202,"welcome")).message_id,10)
            self.assertEqual((await bot.send_photo(202,"welcome photo")).message_id,11)
            db.assert_not_awaited()
            await bot.send_message(-1005,"group")
            db.assert_awaited_once()
        await bot.send_message(202,"search result")
        await bot.send_document(202,"file")
        self.assertEqual(db.await_count,3)

    async def test_welcome_exception_scope_does_not_leak(self):
        db=AsyncMock()
        bot=cleanup.make_bot("token",db,base_class=FakeBot)
        with self.assertRaises(RuntimeError):
            with cleanup.keep_welcome():
                raise RuntimeError("send failed")
        await bot.send_message(202,"normal")
        db.assert_awaited_once()

    async def test_welcome_scope_isolated_from_concurrent_request(self):
        db=AsyncMock()
        bot=cleanup.make_bot("token",db,base_class=FakeBot)
        ready=asyncio.Event()
        done=asyncio.Event()
        async def entry():
            with cleanup.keep_welcome():
                ready.set()
                await done.wait()
                await bot.send_message(202,"welcome")
        task=asyncio.create_task(entry())
        await ready.wait()
        await bot.send_message(303,"search result")
        done.set()
        await task
        db.assert_awaited_once()
        self.assertEqual(db.await_args.args[1][0],303)

    async def test_failed_schedule_does_not_repeat_or_block_send(self):
        db=AsyncMock(side_effect=RuntimeError("database unavailable"))
        bot=cleanup.make_bot("token",db,base_class=FakeBot)
        self.assertEqual((await bot.send_message(202,"reply")).message_id,10)
        db.assert_awaited_once()

    async def test_group_search_pair_is_atomic_fixed_10_minutes(self):
        db=AsyncMock()
        query=message(-1005,"supergroup",10,text="Sample Film")
        result=message(-1005,"supergroup",11)
        with patch.object(cleanup.time,"time",return_value=1000):
            await cleanup.queue_group_search(db,query,result)
        self.assertEqual(db.await_args.args[1],(-1005,1600,[11,10],-1005,-1005))
        sql=db.await_args.args[0]
        self.assertIn("group_search_enabled",sql)
        self.assertIn("ON CONFLICT(chat,message) DO UPDATE",sql)
        self.assertIn("index_channels",sql)

    async def test_group_search_rejects_other_chat_and_preserves_anonymous_messages(self):
        db=AsyncMock()
        query=message(-1005,"supergroup",10,text="Sample",sender_chat=NS())
        await cleanup.queue_group_search(db,query,message(-1006,"supergroup",11))
        await cleanup.queue_group_search(db,query,message(-1005,"supergroup",11),{-1005})
        db.assert_not_awaited()
        await cleanup.queue_group_search(db,query,message(-1005,"supergroup",11))
        self.assertEqual(db.await_args.args[1][2],[11])

    async def test_worker_groups_and_excludes(self):
        db=AsyncMock(side_effect=[[(1,10,True),(1,11,True),(-1001,12,True),(-1002,13,False)],[]])
        bot=NS(delete_messages=AsyncMock(),delete_message=AsyncMock())
        await cleanup.drain_due(db,bot,{-1001},(ValueError,))
        bot.delete_messages.assert_awaited_once_with(chat_id=1,message_ids=[10,11])
        bot.delete_message.assert_not_awaited()
        self.assertEqual(set(zip(*db.await_args.args[1])),{(1,10),(1,11),(-1001,12),(-1002,13)})

    async def test_worker_retries_transient_errors(self):
        db=AsyncMock(return_value=[(1,10,True)])
        bot=NS(delete_messages=AsyncMock(side_effect=TimeoutError()),delete_message=AsyncMock())
        await cleanup.drain_due(db,bot,set(),(ValueError,))
        db.assert_awaited_once()

    async def test_worker_single_fallback(self):
        db=AsyncMock(side_effect=[[(1,10,True),(1,11,True),(1,12,True)],[]])
        bot=NS(delete_messages=AsyncMock(side_effect=ValueError()),delete_message=AsyncMock(side_effect=[None,ValueError(),TimeoutError()]))
        await cleanup.drain_due(db,bot,set(),(ValueError,))
        self.assertEqual(bot.delete_message.await_count,3)
        self.assertEqual(db.await_args.args[1],([1,1],[10,11]))

    def test_integration(self):
        root=Path(__file__).resolve().parents[1]
        code=(root/"bot.py").read_text()
        self.assertIn("chat_cleanup.make_bot(token,db_query,CLEANUP_EXCLUDED,ADMIN)",code)
        self.assertIn("chat_cleanup.incoming_handler(db_query,CLEANUP_EXCLUDED)),group=-5",code)
        self.assertIn("chat_cleanup_migrated=TRUE WHERE id=1 AND NOT chat_cleanup_migrated",code)
        self.assertIn("chat_cleanup.py",(root/"Dockerfile").read_text())
        self.assertNotIn("INSERT INTO pending_deletes VALUES",code)
