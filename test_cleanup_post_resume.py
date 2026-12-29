import unittest
import asyncio
import time
import os
import sys
from types import SimpleNamespace as NS
from unittest.mock import Mock,AsyncMock,patch
from fresh_store import Store
import mongo_cleanup as mc
import mongo_posts as mp

class Restore(unittest.IsolatedAsyncioTestCase):
    def message(self,chat=1,kind="private",mid=4):
        return NS(chat=NS(id=chat,type=kind),message_id=mid,from_user=NS(is_bot=False),text="Title",delete=AsyncMock())
    def store(self):
        s=NS(state=Mock(),channels=Mock(),schedule_delete=Mock(),deletes=Mock())
        s.state.find_one.return_value={}
        s.channels.find_one.return_value=None
        return s
    def test_general_default_exclusions(self):
        s=self.store()
        mc.general_queue(s,self.message(),True)
        args=s.schedule_delete.call_args.args
        self.assertEqual((args[0],args[1],args[3]),(1,4,mc.GENERAL))
        self.assertAlmostEqual(args[2],time.time()+600,delta=2)
        s.schedule_delete.reset_mock()
        mc.general_queue(s,self.message(-1001,"supergroup"),True)
        s.schedule_delete.assert_not_called()
        with patch.dict(os.environ,{"LOG_CHANNEL_ID":"-1001"}):
            mc.general_queue(s,self.message(-1001,"supergroup"))
        s.schedule_delete.assert_not_called()
        s.state.find_one.return_value={"private_cleanup":False}
        mc.general_queue(s,self.message())
        s.schedule_delete.assert_not_called()
    async def test_group_search_independent_of_off_and_retry(self):
        s=self.store()
        s.state.find_one.return_value={"private_cleanup":False}
        q=self.message(-1001,"supergroup",1);r=self.message(-1001,"supergroup",2)
        q.delete.side_effect=RuntimeError("network")
        await mc.group_search(s,q,r)
        first,second=[x.args for x in s.schedule_delete.call_args_list]
        self.assertEqual((first[0],first[1],first[3]),(-1001,2,mc.GROUP_SEARCH))
        self.assertEqual(first[2]-second[2],600)
        self.assertEqual(second[1],1)
        s.deletes.delete_one.assert_not_called()
    async def test_resume_retries_transient_startup_error(self):
        resume=AsyncMock(side_effect=[RuntimeError("network"),None])
        with patch.object(mc.asyncio,"sleep",AsyncMock()):
            await mc.recover_index(resume,"ctx")
        self.assertEqual(resume.await_count,2)
    def test_claim_resume_atomic(self):
        fake=NS(ReturnDocument=NS(AFTER=True))
        s=object.__new__(Store);s.state=Mock()
        s.state.find_one_and_update.return_value={"next_id":201}
        with patch.dict(sys.modules,{"pymongo":fake}):
            result=s.claim_resume({"job_key":"old"},"new","mtproto",True)
        selector,changes=s.state.find_one_and_update.call_args.args
        self.assertEqual(result["next_id"],201)
        self.assertEqual(selector["job_key"],"old")
        self.assertTrue(selector["resume_enabled"])
        self.assertFalse(selector["paused"])
        self.assertNotIn("next_id",changes["$set"])
    def test_delivered_file_has_fixed_ten_minute_lifetime(self):
        s=self.store()
        s.state.find_one.return_value={"private_cleanup":True,"cleanup_minutes":30}
        message=self.message()
        message.reply_markup=NS(inline_keyboard=[[NS(callback_data="extra:save:123")]])
        mc.general_queue(s,message)
        self.assertAlmostEqual(s.schedule_delete.call_args.args[2],time.time()+600,delta=2)
    def test_failure_does_not_override_pause(self):
        s=object.__new__(Store);s.state=Mock()
        s.record_index_failure("job","NetworkError")
        selector,changes=s.state.update_one.call_args.args
        self.assertEqual(selector,{"_id":"index","job_key":"job","resume_enabled":True,"paused":False})
        self.assertEqual(changes,{"$set":{"last_error":"NetworkError"}})
        s.set_job_control("job",True)
        self.assertTrue(s.state.update_one.call_args.args[1]["$set"]["owner_control"])
    def test_reported_recovery_only_exact_legacy_checkpoint(self):
        s=object.__new__(Store);s.state=Mock()
        s.recover_reported_checkpoint()
        selector,changes=s.state.update_one.call_args.args
        self.assertEqual(selector["next_id"],1501)
        self.assertEqual(selector["owner_control"],{"$exists":False})
        self.assertTrue(changes["$set"]["reported_recovery"])
    async def test_continuous_supervisor_polls_again(self):
        resume=AsyncMock(side_effect=[None,asyncio.CancelledError()])
        with patch.object(mc.asyncio,"sleep",AsyncMock()):
            with self.assertRaises(asyncio.CancelledError):
                await mc.recover_index(resume,"ctx",continuous=True)
        self.assertEqual(resume.await_count,2)
    def test_post_caption_uses_catalogue_and_escapes(self):
        title,year,query=mp.normalize_title("Example Film (2026)")
        self.assertEqual(query,"Example Film 2026")
        self.assertIn("2026",mp.caption(title,year,["example Hindi 1080p.mp4"],1))
        self.assertIn("Hindi",mp.caption(title,year,["example Hindi 1080p.mp4"],1))
        self.assertIn("&lt;",mp.caption("<Title>",None,[],0))
    async def test_post_channel_requires_admin_permissions(self):
        bot=NS(id=1,get_chat=AsyncMock(return_value=NS(id=-1001,type="channel")),get_chat_member=AsyncMock(side_effect=[NS(status="administrator",can_post_messages=True),NS(status="member")]))
        with self.assertRaises(ValueError):await mp.checked_channel(bot,-1001,2)
