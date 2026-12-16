import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
from test_compat import bot
import member_plus as mp


def update(uid=202, chat_type="private", **kwargs):
    m=NS(reply_text=AsyncMock(),**kwargs)
    u=NS(effective_user=NS(id=uid),effective_chat=NS(type=chat_type),effective_message=m)
    c=NS(user_data={},bot=NS(send_message=AsyncMock()),args=[])
    return u,c,m


class TestMemberPlus(unittest.IsolatedAsyncioTestCase):
    def test_episode_filename_patterns(self):
        for name in ["Example.Series.S01E02.1080p.mkv",
                     "Example_Series_S01E02_720p.mkv",
                     "Example Series Season 1 Episode 2.mkv",
                     "[Catalogue] Example Series 1x02.mkv",
                     "Example Series S01E02-1080p.mkv"]:
            self.assertEqual(mp.episode_info(name),("example series","Example Series",1,2),name)
        for name in ("Example Film 2026 1080p.mkv","Series S01E01-E08.mkv",
                     "Series S01E01E02.mkv","Series S01 Complete.mkv"):
            self.assertIsNone(mp.episode_info(name),name)

    def test_private_ui_buttons(self):
        keys=[b.callback_data for row in mp.menu() for b in row]
        self.assertEqual(set(keys),{"mp:requests","mp:episodes","mp:actors","mp:reports"})
        self.assertEqual([b.callback_data for b in mp.file_buttons(42,"Series S01E02.mkv")],
                         ["mp:report:42","mp:followfile:42"])
        self.assertEqual([b.callback_data for b in mp.file_buttons(42,"Film.mkv")],["mp:report:42"])

    async def test_live_event_matches_and_deduplicates(self):
        db=AsyncMock(side_effect=[[(15,42,"Example Series S02E03.mkv",1000)],[],[],[]])
        await mp.process_events(db,1010)
        self.assertEqual(db.await_count,4)
        req,ep,cursor=[call.args for call in db.await_args_list[1:]]
        self.assertIn("ON CONFLICT DO NOTHING",req[0])
        self.assertIn("strpos",req[0])
        self.assertEqual(req[1][-1],"example series s02e03 mkv")
        self.assertEqual(ep[1],(2,3,42,1010,"example series",1000,2,3))
        self.assertIn("ON CONFLICT DO NOTHING",ep[0])
        self.assertEqual(cursor[1],(15,))

    async def test_request_scan_matches_historical_index_without_alerting_short_titles(self):
        db=AsyncMock(side_effect=[[(12,"Example Film"),(13,"Up")],[(42,)],[],[],[]])
        await mp.scan_pending_requests(db,2000)
        self.assertEqual(db.await_count,5)
        self.assertEqual(db.await_args_list[1].args[1],("%example%","example film"))
        self.assertEqual(db.await_args_list[2].args[1],(42,2000,12))
        self.assertEqual(db.await_args_list[-1].args[1],(2000,13))

    async def test_notify_uses_normal_access_callback_and_claims(self):
        db=AsyncMock(side_effect=[[(12,202,"Example Film",42)],[(12,)],[(9,203,"Example Series",1,2,43)],[(9,)]])
        b=NS(send_message=AsyncMock())
        await mp.send_notices(b,db,1000)
        self.assertEqual(b.send_message.await_count,2)
        calls=b.send_message.await_args_list
        self.assertEqual(calls[0].args[0],202)
        self.assertEqual(calls[1].args[0],203)
        self.assertEqual(calls[0].kwargs["reply_markup"].inline_keyboard[0][0].callback_data,"movie:42")
        self.assertEqual(calls[1].kwargs["reply_markup"].inline_keyboard[0][0].callback_data,"movie:43")
        self.assertIn("NOT notified",db.await_args_list[1].args[0])

    async def test_notification_already_claimed_no_duplicate(self):
        db=AsyncMock(side_effect=[[(12,202,"Example Film",42)],[],[(9,203,"Example Series",1,2,43)],[]])
        b=NS(send_message=AsyncMock())
        await mp.send_notices(b,db,1000)
        b.send_message.assert_not_awaited()

    async def test_follow_by_file_baseline(self):
        u,c,m=update()
        db=AsyncMock(side_effect=[[("Example.Series.S02E03.mkv",)],[(1,)]])
        await mp.route(u,c,db,101,"mp:followfile:42")
        self.assertEqual(db.await_args.args[1][4:6],(2,3))
        self.assertIn("followed",m.reply_text.await_args.args[0])

    async def test_report_real_delivery_then_reason(self):
        u,c,m=update(video=NS(file_id="file",file_unique_id="unique"))
        db=AsyncMock(side_effect=[[("name","file","unique","video")],[(1,"name")]])
        await mp.report_begin(u,c,db,42)
        self.assertEqual(c.user_data["member_report"][0],42)
        await mp.report_reason(u,c,db,101,42,"audio")
        self.assertEqual(c.bot.send_message.await_args.args[0],101)
        self.assertTrue(c.bot.send_message.await_args.kwargs["protect_content"])
        self.assertIn("Audio / language",c.bot.send_message.await_args.args[1])
        self.assertIn("Report #1",m.reply_text.await_args.args[0])
        self.assertNotIn("member_report",c.user_data)
        self.assertIn("ON CONFLICT",db.await_args.args[0])

    async def test_forged_or_cross_user_report_cannot_submit(self):
        u,c,m=update()
        db=AsyncMock()
        await mp.report_reason(u,c,db,101,42,"audio")
        db.assert_not_awaited()
        c.bot.send_message.assert_not_awaited()
        self.assertIn("expired",m.reply_text.await_args.args[0])

    async def test_nonowner_cannot_manage_reports_or_cast(self):
        u,c,m=update()
        db=AsyncMock()
        c.args=["42","Example Actor"]
        await mp.owner_command(u,c,db,101,"setcast")
        await mp.route(u,c,db,101,"mp:closereport:1")
        db.assert_not_awaited()

    async def test_group_actions_do_not_access_personal_data(self):
        u,c,m=update(chat_type="group")
        db=AsyncMock()
        await mp.route(u,c,db,101,"mp:requests")
        db.assert_not_awaited()

    async def test_actor_search_is_scoped_to_user(self):
        u,c,m=update()
        db=AsyncMock(side_effect=[[(True,)],[("example actor","Example Actor")],[(42,"Example Film",True)]])
        await mp.actor_results(m,db,202,5)
        self.assertEqual(db.await_args_list[1].args[1],(5,202))
        self.assertIn("member_cast",db.await_args.args[0])
        self.assertEqual(m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data,"movie:42")

    async def test_owner_match_requires_valid_ids(self):
        u,c,m=update(uid=101)
        db=AsyncMock(return_value=[(12,)])
        c.args=["12","42"]
        await mp.owner_command(u,c,db,101,"requestdone")
        self.assertEqual(db.await_args.args[1][1:],(12,42))
        self.assertIn("Notification queued",m.reply_text.await_args.args[0])

    async def test_new_request_button_sets_input_state(self):
        u,c,m=update()
        db=AsyncMock()
        await mp.route(u,c,db,101,"mp:requestnew")
        submit=AsyncMock()
        self.assertTrue(await mp.input_text(u,c,db,"Example Film",submit))
        submit.assert_awaited_once_with(u,c,"Example Film")

    def test_schema_no_percent_placeholder(self):
        for statement in mp.SCHEMA:
            self.assertNotIn("%s",statement)
        self.assertIn("member_episode_notices",mp.BACKUP_TABLES)

