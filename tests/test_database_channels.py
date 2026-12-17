import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from test_compat import bot
import database_channels as dc


class DatabaseChannelTests(unittest.IsolatedAsyncioTestCase):
    def context(self, uid=None):
        m=NS(chat=NS(type="private"),text="",reply_text=AsyncMock())
        u=NS(effective_user=NS(id=bot.ADMIN if uid is None else uid),effective_chat=m.chat,effective_message=m)
        c=NS(user_data={},bot_data={})
        return u,c,m

    def test_parse_and_migration(self):
        self.assertEqual(dc.reference(NS(text="-10012345")),-10012345)
        self.assertEqual(dc.reference(NS(forward_origin=NS(chat=NS(type="channel",id=-10012345),message_id=1))),-10012345)
        with self.assertRaises(ValueError): dc.numeric_id("123")
        with self.assertRaises(ValueError): dc.numeric_id("-100999999999999999999999")
        sql=Mock()
        dc.setup(sql,"-10012345")
        statements=[c.args[0] for c in sql.call_args_list]
        self.assertTrue(any("auto_index BOOLEAN NOT NULL DEFAULT TRUE" in q for q in statements))
        self.assertIn("ON CONFLICT(id) DO NOTHING",statements[-1])
        self.assertNotIn("active=TRUE",statements[-1])

    async def test_add_id_or_forwarded_post(self):
        for msg in (NS(text="-10012345"),NS(text=None,forward_origin=NS(chat=NS(type="channel",id=-10012345),message_id=10))):
            u,c,m=self.context()
            await bot.database_action(u,c,"add")
            self.assertEqual(c.user_data["index_wizard"]["stage"],"dbadd")
            m.text=msg.text
            m.forward_origin=getattr(msg,"forward_origin",None)
            channel=NS(id=-10012345,title="Movies",type="channel")
            with patch.object(bot,"authorized_index_channel",AsyncMock(return_value=channel)) as auth,patch.object(bot,"db_query",AsyncMock()) as db:
                with self.assertRaises(bot.ApplicationHandlerStop): await bot.index_wizard_input(u,c)
            auth.assert_awaited_once_with(c,-10012345)
            db.assert_awaited_once_with(dc.REGISTER_SQL,(-10012345,"Movies"))
            self.assertNotIn("index_wizard",c.user_data)

    async def test_unauthorized_and_restricted_channel(self):
        u,c,m=self.context(202)
        await bot.database_action(u,c,"add")
        self.assertFalse(c.user_data)
        u,c,m=self.context()
        m.text="-10012345"
        with patch.object(bot,"authorized_index_channel",AsyncMock(side_effect=bot.IndexChannelError("Bot not admin"))),patch.object(bot,"db_query",AsyncMock()) as db:
            await bot.database_input(u,c,"dbadd")
            db.assert_not_awaited()
        self.assertIn("Bot not admin",m.reply_text.await_args.args[0])

    async def test_remove_keeps_files_and_cancels_only_own_checkpoint(self):
        u,c,m=self.context()
        m.text="-10012345"
        with patch.object(bot,"db_query",AsyncMock(return_value=[(-10012345,)])) as db:
            await bot.database_input(u,c,"dbremove")
        q,params=db.await_args.args
        self.assertIn("active=FALSE",q)
        self.assertIn("WHERE channel=%s",q)
        self.assertNotIn("DELETE FROM catalogue",q)
        self.assertEqual(params,(-10012345,"-10012345"))
        self.assertIn("Saved files kept",m.reply_text.await_args.args[0])

    async def test_remove_blocked_during_history_scan(self):
        u,c,m=self.context()
        c.bot_data["index_running"]=True
        m.text="-10012345"
        with patch.object(bot,"db_query",AsyncMock()) as db:
            await bot.database_input(u,c,"dbremove")
            db.assert_not_awaited()

    async def test_list_pagination_counts_and_toggle(self):
        u,c,m=self.context()
        db=AsyncMock(side_effect=[[],[(31,False,100)], [(-10012345,"Movies",7)]])
        with patch.object(bot,"db_query",db):
            await bot.database_action(u,c,"toggle")
        self.assertIn("auto_index=NOT auto_index",db.await_args_list[0].args[0])
        self.assertIn("7 files",m.reply_text.await_args.args[0])
        self.assertIn("Auto Index: OFF",m.reply_text.await_args.args[0])
        self.assertIn("catalogue_channel_files",db.await_args_list[2].args[0])

    async def test_live_index_guard(self):
        media=NS(mime_type="video/mp4",file_name="sample.mp4",file_unique_id="same",file_id="fid",file_size=100)
        m=NS(chat_id=-10098765,video=media,caption="")
        u=NS(channel_post=m); c=NS()
        for registered, authorized in ((False,False),(True,False),(True,True)):
            with patch.object(bot,"db_query",AsyncMock(return_value=[(1,)] if registered else [])),patch.object(bot,"authorized_index_channel",AsyncMock(side_effect=None if authorized else bot.IndexChannelError())),patch.object(bot,"index_media",Mock(return_value=[])) as index,patch.object(bot,"send_log",AsyncMock()):
                await bot.channel_index(u,c)
                self.assertEqual(index.call_count,int(registered and authorized))

    def test_live_atomic_guard_dedup_and_source_tracking(self):
        media=NS(mime_type="video/mp4",file_name="sample.mp4",file_unique_id="same",file_id="fid",file_size=100)
        m=NS(chat_id=-10098765,video=media,caption="")
        with patch.object(bot,"sql",return_value=[(1,)]) as sql:
            self.assertEqual(bot.index_media(m),[(1,)])
        q,args=sql.call_args.args
        self.assertIn("c.active",q)
        self.assertIn("s.auto_index",q)
        self.assertIn("ON CONFLICT(unique_file_id) DO NOTHING",q)
        self.assertIn("catalogue_channel_files",q)
        self.assertEqual(q.count("%s"),len(args))

    async def test_redeploy_resumes_latest_committed_checkpoint(self):
        app=NS(bot=NS(),bot_data={})
        db=AsyncMock(side_effect=[[("-10012345","mtproto","old")],[(201,900)]])
        worker=AsyncMock()
        with patch.object(bot,"db_query",db),patch.object(bot,"authorized_index_channel",AsyncMock()),patch.object(bot,"index_credentials_ready",return_value=True),patch.object(bot,"range_worker",worker):
            await bot.auto_resume_index(app)
            await app.bot_data["resume_task"]
        self.assertEqual(worker.await_args.args[1:4],(201,900,"-10012345"))
        self.assertIn("RETURNING next_id,last_id",db.await_args.args[0])
        self.assertIn("resume_enabled AND NOT paused",db.await_args.args[0])

    async def test_redeploy_does_not_resume_manual_cancel(self):
        app=NS(bot=NS(),bot_data={})
        db=AsyncMock(side_effect=[[("-10012345","botapi","old")],[]])
        with patch.object(bot,"db_query",db),patch.object(bot,"authorized_index_channel",AsyncMock()),patch.object(bot,"index_credentials_ready",return_value=False),patch.object(bot,"range_worker",AsyncMock()) as worker:
            await bot.auto_resume_index(app)
        worker.assert_not_awaited()
        self.assertFalse(app.bot_data["index_running"])
        self.assertNotIn("resume_task",app.bot_data)

    async def test_redeploy_retries_temporary_failure_without_disabling_resume(self):
        app=NS(bot=NS(),bot_data={})
        db=AsyncMock(side_effect=[OSError("temporary"),[]])
        with patch.object(bot,"db_query",db),patch.object(bot.asyncio,"sleep",AsyncMock()) as sleep:
            await bot.auto_resume_index(app)
        sleep.assert_awaited_once_with(30)
        self.assertTrue(all("SELECT" in call.args[0] for call in db.await_args_list))
