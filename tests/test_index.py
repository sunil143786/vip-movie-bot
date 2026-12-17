import os
import threading
import sys
import types
import unittest
from unittest.mock import AsyncMock,patch

from test_compat import bot
from index_wizard import parse_channel_link,parse_reference,first_after_skip,classify_message
from history_index import history_worker

NS=types.SimpleNamespace


class TestIndexParsing(unittest.TestCase):
    def test_links(self):
        self.assertEqual(parse_channel_link("https://t.me/c/1234567890/123"),(-1001234567890,123))
        self.assertEqual(parse_channel_link("https://t.me/my_channel/456?single"),("@my_channel",456))
        self.assertEqual(parse_channel_link("https://t.me/s/my_channel/456"),("@my_channel",456))
        for link in ("https://evil.example/t.me/c/12345/1","https://t.me/+invite",
                     "https://t.me/c/12345/0","https://t.me/user/2147483648",
                     "https://t.me/c/12345/root/12","https://t.me@evil.example/c/12/3"):
            with self.subTest(link=link),self.assertRaises(ValueError):
                parse_channel_link(link)

    def test_forward_and_skip(self):
        message=NS(forward_origin=NS(chat=NS(type="channel",id=-10012345),message_id=42))
        self.assertEqual(parse_reference(message),(-10012345,42))
        self.assertEqual(first_after_skip("0",42),1)
        self.assertEqual(first_after_skip("41",42),42)
        for value in ("42","-1","1.5","100000000000","abc"):
            with self.assertRaises(ValueError):
                first_after_skip(value,42)

    def test_supported_formats(self):
        movie=NS(document=NS(mime_type="video/x-matroska",file_name="sample.mkv"))
        self.assertEqual(classify_message(movie)[0],"supported")
        self.assertEqual(classify_message(NS(video=NS(mime_type="video/mp4")))[0],"supported")
        self.assertEqual(classify_message(NS(document=NS(mime_type="application/octet-stream",file_name="sample.mkv")))[0],"supported")
        self.assertEqual(classify_message(NS(document=NS(mime_type="application/pdf")))[0],"unsupported")
        self.assertEqual(classify_message(NS(photo=[1]))[0],"unsupported")
        self.assertEqual(classify_message(NS(text="hello"))[0],"nonmedia")
        self.assertEqual(classify_message(None)[0],"missing")
        self.assertEqual(classify_message(NS(empty=True))[0],"missing")
        self.assertEqual(classify_message(NS(has_protected_content=True,video=NS(mime_type="video/mp4")))[0],"unsupported")


class TestIndexWizard(unittest.IsolatedAsyncioTestCase):
    def create(self):
        m=NS(chat=NS(type="private"),reply_text=AsyncMock(),text="",forward_origin=None)
        u=NS(effective_user=NS(id=bot.ADMIN),effective_chat=m.chat,effective_message=m)
        c=NS(args=[],user_data={},bot_data={},bot=NS())
        return u,c,m

    async def test_complete_wizard_and_confirm(self):
        u,c,m=self.create()
        channel=NS(id=-1001234567890,title="Authorized test channel",type="channel")
        with patch.object(bot,"index_credentials_ready",return_value=True),patch.object(bot,"authorized_index_channel",AsyncMock(return_value=channel)),patch.object(bot,"sql",return_value=[]),patch.object(bot,"launch_index",AsyncMock(return_value=True)) as launch:
            await bot.index_command(u,c)
            self.assertEqual(c.user_data["index_wizard"]["stage"],"reference")
            m.text="https://t.me/c/1234567890/300"
            with self.assertRaises(bot.ApplicationHandlerStop):
                await bot.index_wizard_input(u,c)
            self.assertEqual(c.user_data["index_wizard"]["stage"],"skip")
            self.assertEqual(c.user_data["index_wizard"]["last"],300)
            m.text="100"
            with self.assertRaises(bot.ApplicationHandlerStop):
                await bot.index_wizard_input(u,c)
            state=c.user_data["index_wizard"]
            self.assertEqual((state["stage"],state["first"],state["last"]),("confirm",101,300))
            markup=m.reply_text.await_args.kwargs["reply_markup"]
            self.assertTrue(markup.inline_keyboard[0][0].callback_data.startswith("ixconfirm:"))
            launch.assert_not_awaited()
            q=NS(message=m,edit_message_text=AsyncMock())
            u.callback_query=q
            await bot.index_confirmation(u,c,"ixconfirm:"+state["nonce"])
            launch.assert_awaited_once_with(c,str(channel.id),101,300,m,register=True,title=channel.title,transport="mtproto")
            self.assertNotIn("index_wizard",c.user_data)

    async def test_unauthorized_user_cannot_start(self):
        u,c,m=self.create()
        u.effective_user.id=bot.ADMIN+1
        await bot.index_command(u,c)
        self.assertFalse(c.user_data)
        m.reply_text.assert_not_awaited()

    async def test_reject_non_admin_channel(self):
        u,c,m=self.create()
        c.bot=NS(id=999,get_chat=AsyncMock(return_value=NS(type="channel",id=-10012345)),get_chat_member=AsyncMock(return_value=NS(status="member")))
        with self.assertRaises(ValueError):
            await bot.authorized_index_channel(c,-10012345)

    async def test_bot_admin_alone_can_index(self):
        u,c,m=self.create()
        channel=NS(id=-1001234567890,title="Authorized channel",type="channel")
        bot_id=bot.ADMIN+100
        async def membership(chat_id,user_id):
            self.assertEqual(chat_id,channel.id)
            if user_id==bot_id:
                return NS(status="administrator")
            return NS(status="member")
        c.bot=NS(id=bot_id,get_chat=AsyncMock(return_value=channel),
                 get_chat_member=AsyncMock(side_effect=membership))
        m.reply_to_message=NS(forward_origin=NS(chat=channel,message_id=300))
        with patch.object(bot,"index_credentials_ready",return_value=True),patch.object(bot,"sql",return_value=[]),patch.object(bot,"launch_index",AsyncMock(return_value=True)) as launch:
            await bot.index_command(u,c)
            self.assertEqual(c.user_data["index_wizard"]["stage"],"skip")
            m.text="0"
            with self.assertRaises(bot.ApplicationHandlerStop):
                await bot.index_wizard_input(u,c)
            state=c.user_data["index_wizard"]
            u.callback_query=NS(message=m,edit_message_text=AsyncMock())
            await bot.index_confirmation(u,c,"ixconfirm:"+state["nonce"])
            launch.assert_awaited_once_with(c,str(channel.id),1,300,m,register=True,title=channel.title,transport="mtproto")
        self.assertEqual(c.bot.get_chat_member.await_count,3)
        self.assertTrue(all(call.args==(channel.id,bot_id) for call in c.bot.get_chat_member.await_args_list))

    async def test_protected_channel_still_denied(self):
        _,c,_=self.create()
        c.bot=NS(id=999,get_chat=AsyncMock(return_value=NS(type="channel",id=-10012345,has_protected_content=True)),get_chat_member=AsyncMock())
        with self.assertRaisesRegex(bot.IndexChannelError,"restricts saving content"):
            await bot.authorized_index_channel(c,-10012345)
        c.bot.get_chat_member.assert_not_awaited()

    async def test_permission_error_explains_missing_bot_role(self):
        u,c,m=self.create()
        channel=NS(id=-10012345,type="channel")
        c.bot=NS(id=999,get_chat=AsyncMock(return_value=channel),get_chat_member=AsyncMock(return_value=NS(status="member")))
        m.reply_to_message=NS(forward_origin=NS(chat=channel,message_id=42))
        await bot.index_command(u,c)
        self.assertIn("bot is not a channel administrator",m.reply_text.await_args.args[0])
        self.assertNotIn("index_wizard",c.user_data)

    async def test_unreachable_channel_safe_error(self):
        _,c,_=self.create()
        c.bot=NS(id=999,get_chat=AsyncMock(side_effect=RuntimeError("private error data")),get_chat_member=AsyncMock())
        with self.assertRaises(bot.IndexChannelError) as exc:
            await bot.authorized_index_channel(c,-10012345)
        self.assertIn("Channel unavailable",str(exc.exception))
        self.assertNotIn("private error data",str(exc.exception))

    async def test_close_does_not_start(self):
        u,c,m=self.create()
        channel=NS(id=-1001234567890,title="Authorized",type="channel")
        with patch.object(bot,"sql",return_value=[]),patch.object(bot,"launch_index",AsyncMock()) as launch:
            await bot.index_confirm(m,c,channel,1,100)
            nonce=c.user_data["index_wizard"]["nonce"]
            q=NS(message=m,edit_message_text=AsyncMock())
            u.callback_query=q
            await bot.index_confirmation(u,c,"ixclose:"+nonce)
            launch.assert_not_awaited()
            self.assertNotIn("index_wizard",c.user_data)


class TestHistoryWorker(unittest.IsolatedAsyncioTestCase):
    async def test_batch_counts_progress_and_checkpoint(self):
        job="testjob"
        video=lambda n: NS(mime_type="video/mp4",file_name=f"sample{n}.mp4",file_id=f"file{n}",file_unique_id=f"uniq{n}",file_size=100)
        posts=[NS(id=1,video=video(1)),NS(id=2,video=video(1)),NS(id=3,empty=True),
               NS(id=4,text="nonmedia"),NS(id=5,document=NS(mime_type="application/pdf"))]
        client=NS(start=AsyncMock(),stop=AsyncMock(),get_messages=AsyncMock(return_value=posts))
        pyrogram=types.ModuleType("pyrogram")
        pyrogram.Client=lambda *a,**kw:client
        errors=types.ModuleType("pyrogram.errors")
        errors.FloodWait=type("FloodWait",(Exception,),{})
        progress=NS(edit_text=AsyncMock())
        c=NS(bot_data={"index_job":job,"index_running":True,"index_stop":False},
             bot=NS(send_message=AsyncMock(return_value=progress)))
        queries=[]
        def query(q,args=()):
            queries.append((q,args))
            if q.startswith("WITH checkpoint"):
                return [(1,1)] # Checkpoint advanced; second file is a duplicate.
            if q.startswith("SELECT paused"):
                return [(False,)]
            return []
        with patch.dict(sys.modules,{"pyrogram":pyrogram,"pyrogram.errors":errors}),patch.dict(os.environ,{"API_ID":"123","API_HASH":"test-placeholder","BOT_TOKEN":"test-placeholder"}):
            await history_worker(c,1,6,query,"-1001234567890","", "free",bot.ADMIN,AsyncMock(),job,progress)
        client.get_messages.assert_awaited_once_with(-1001234567890,[1,2,3,4,5,6])
        client.stop.assert_awaited_once()
        final=progress.edit_text.await_args.args[0]
        self.assertIn("INDEXING COMPLETE",final)
        self.assertIn("Files saved: 1",final)
        self.assertIn("Duplicate files skipped: 1",final)
        self.assertIn("Deleted / missing messages skipped: 2",final)
        self.assertIn("Non-media messages skipped: 1",final)
        self.assertIn("Unsupported media skipped: 1",final)
        writes=[(q,args) for q,args in queries if q.startswith("WITH checkpoint")]
        self.assertEqual(len(writes),1)
        self.assertEqual(writes[0][1][:2],(7,job))
        self.assertIn("ON CONFLICT(unique_file_id) DO NOTHING",writes[0][0])
        self.assertFalse(any(q.startswith("UPDATE index_checkpoint SET next_id") for q,_ in queries))
        self.assertFalse(c.bot_data["index_running"])
        self.assertFalse(any("DELETE FROM catalogue" in q for q,_ in queries))

    async def test_cancel_before_fetch(self):
        job="testjob"
        c=NS(bot_data={"index_job":job,"index_running":True,"index_stop":True},bot=NS(send_message=AsyncMock()))
        progress=NS(edit_text=AsyncMock())
        pyrogram=types.ModuleType("pyrogram")
        pyrogram.Client=lambda *a,**kw: self.fail("Should not start MTProto for cancelled job")
        errors=types.ModuleType("pyrogram.errors")
        errors.FloodWait=type("FloodWait",(Exception,),{})
        with patch.dict(sys.modules,{"pyrogram":pyrogram,"pyrogram.errors":errors}),patch.dict(os.environ,{"API_ID":"123","API_HASH":"test-placeholder","BOT_TOKEN":"test-placeholder"}):
            await history_worker(c,1,6,lambda q,args=():[(False,)] if q.startswith("SELECT paused") else [],"-1001234567890","","free",bot.ADMIN,AsyncMock(),job,progress)
        self.assertIn("INDEXING CANCELLED",progress.edit_text.await_args.args[0])
        self.assertFalse(c.bot_data["index_running"])


class TestFastIndex(unittest.IsolatedAsyncioTestCase):
    async def test_resume_upgrades_to_mtproto_without_restarting(self):
        c=NS(bot_data={})
        m=NS(chat=NS(type="private"),reply_text=AsyncMock())
        with patch.dict(os.environ,{"API_ID":"123","API_HASH":"test-placeholder"}),patch.object(bot,"sql",return_value=[("-10012345",201,500,"old-job",True,"botapi")]),patch.object(bot,"authorized_index_channel",AsyncMock(return_value=NS(id=-10012345))),patch.object(bot,"launch_index",AsyncMock(return_value=True)) as launch:
            await bot.resume_index(c,m)
        launch.assert_awaited_once_with(c,"-10012345",201,500,transport="mtproto")
        self.assertIn("fast MTProto mode",m.reply_text.await_args.args[0])

    async def test_atomic_batches_include_empty_ranges_and_do_not_block_event_loop(self):
        job="fast-test"
        current_thread=threading.get_ident()
        client=NS(start=AsyncMock(),stop=AsyncMock(),get_messages=AsyncMock(return_value=[]))
        pyrogram=types.ModuleType("pyrogram")
        pyrogram.Client=lambda *a,**kw:client
        errors=types.ModuleType("pyrogram.errors")
        errors.FloodWait=type("FloodWait",(Exception,),{})
        progress=NS(edit_text=AsyncMock())
        c=NS(bot_data={"index_job":job,"index_running":True,"index_stop":False},bot=NS())
        writes=[]
        def sql(q,args=()):
            if q.startswith("WITH checkpoint"):
                writes.append((args,threading.get_ident()))
                return [(1,0)]
            if q.startswith("SELECT paused"):
                return [(False,)]
            return []
        with patch.dict(sys.modules,{"pyrogram":pyrogram,"pyrogram.errors":errors}),patch.dict(os.environ,{"API_ID":"123","API_HASH":"test-placeholder","BOT_TOKEN":"test-placeholder"}):
            await history_worker(c,5,255,sql,"-10012345","","free",bot.ADMIN,AsyncMock(),job,progress,"mtproto")
        self.assertEqual([call.args[1] for call in client.get_messages.await_args_list],[list(range(5,105)),list(range(105,205)),list(range(205,256))])
        self.assertEqual([args[0] for args,_ in writes],[105,205,256])
        self.assertTrue(all(t!=current_thread for _,t in writes))
        self.assertTrue(all(args[1:]==(job,[],[],[],[],[],[],[],-10012345) for args,_ in writes))
        self.assertIn("INDEXING COMPLETE",progress.edit_text.await_args.args[0])

    async def test_failed_atomic_save_does_not_advance_cursor(self):
        job="failed-save"
        client=NS(start=AsyncMock(),stop=AsyncMock(),get_messages=AsyncMock(return_value=[]))
        pyrogram=types.ModuleType("pyrogram")
        pyrogram.Client=lambda *a,**kw:client
        errors=types.ModuleType("pyrogram.errors")
        errors.FloodWait=type("FloodWait",(Exception,),{})
        progress=NS(edit_text=AsyncMock())
        c=NS(bot_data={"index_job":job,"index_running":True,"index_stop":False},bot=NS())
        def sql(q,args=()):
            if q.startswith("WITH checkpoint"):raise OSError("database unavailable")
            if q.startswith("SELECT paused"):return [(True,)]
            return []
        with patch.dict(sys.modules,{"pyrogram":pyrogram,"pyrogram.errors":errors}),patch.dict(os.environ,{"API_ID":"123","API_HASH":"test-placeholder","BOT_TOKEN":"test-placeholder"}):
            await history_worker(c,1,200,sql,"-10012345","","free",bot.ADMIN,AsyncMock(),job,progress,"mtproto")
        client.get_messages.assert_awaited_once()
        self.assertIn("INDEXING PAUSED",progress.edit_text.await_args.args[0])
        self.assertIn("Next message ID: 1",progress.edit_text.await_args.args[0])
        self.assertFalse(c.bot_data["index_running"])
