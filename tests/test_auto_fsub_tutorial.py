import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from test_compat import bot

UID=bot.ADMIN+77
TOKEN="a"*24
CID=-100123
LINK="https://t.me/+example"

def ctx():
    m=NS(chat=NS(type="private"),reply_video=AsyncMock(),reply_text=AsyncMock())
    u=NS(effective_user=NS(id=UID),effective_chat=m.chat,effective_message=m,callback_query=None)
    c=NS(bot=NS(get_chat_member=AsyncMock(return_value=NS(status="member")),send_message=AsyncMock(),send_video=AsyncMock(),send_document=AsyncMock(),send_photo=AsyncMock()),bot_data={},user_data={})
    return u,c,m

class AutoSubscription(unittest.IsolatedAsyncioTestCase):
    async def test_block_saves_pending_and_optional_retry(self):
        u,c,m=ctx()
        with patch.object(bot,"missing_subscriptions",AsyncMock(return_value=[LINK])),patch.object(bot,"db_query",AsyncMock(return_value=[])) as db:
            self.assertFalse(await bot.subscription_ok(u,c,42))
        self.assertIn("INSERT INTO fsub_pending",db.await_args.args[0])
        self.assertEqual(db.await_args.args[1][0],UID)
        self.assertTrue(m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard[-1][0].callback_data.startswith("fsubretry:"))

    async def test_join_event_target_and_registered_channel(self):
        u,c,m=ctx()
        u.chat_member=NS(chat=NS(id=CID,type="channel"),old_chat_member=NS(status="left"),new_chat_member=NS(status="member",user=NS(id=UID)))
        u.effective_user.id=999
        with patch.object(bot,"db_query",AsyncMock(side_effect=[[],[(CID,)]])),patch.object(bot,"resume_fsub_event",AsyncMock()) as resume:
            await bot.membership_changed(u,c)
        resume.assert_awaited_once_with(c,UID)

    async def test_all_members_and_atomic_claim(self):
        u,c,m=ctx()
        for claimed,expected in (([(UID,)],"resumed"),([],"expired")):
            with patch.object(bot,"db_query",AsyncMock(side_effect=[[(TOKEN,42,None,None)],[(False,False)],claimed])),patch.object(bot,"missing_subscriptions",AsyncMock(return_value=[])),patch.object(bot,"deliver_file",AsyncMock()) as deliver:
                self.assertEqual(await bot.resume_fsub(c,UID,TOKEN),expected)
                if claimed:
                    delivery=deliver.await_args.args
                    self.assertEqual(delivery[0].effective_chat.type,"private")
                    self.assertEqual(delivery[0].effective_user.id,UID)
                    self.assertEqual(delivery[2],42)
                    await delivery[0].effective_message.reply_video("file")
                    c.bot.send_video.assert_awaited_once_with(UID,"file")
                else:
                    deliver.assert_not_awaited()

    async def test_partial_membership_and_banned_are_not_claimed(self):
        u,c,m=ctx()
        for missing,access,expected in (([LINK],[],"waiting"),([],[(True,False)],"restricted")):
            with patch.object(bot,"db_query",AsyncMock(side_effect=[[(TOKEN,42,None,None)],access])),patch.object(bot,"missing_subscriptions",AsyncMock(return_value=missing)),patch.object(bot,"deliver_file",AsyncMock()) as deliver:
                self.assertEqual(await bot.resume_fsub(c,UID,TOKEN),expected)
                deliver.assert_not_awaited()

    async def test_batch_recovered_with_cursor(self):
        u,c,m=ctx()
        key="b"*12
        state={"ids":[41,42,43],"chat":UID,"created":int(bot.time.time()),"batch_cursor":1}
        with patch.object(bot,"db_query",AsyncMock(side_effect=[[(TOKEN,42,key,state)],[(False,False)],[(UID,)]])),patch.object(bot,"missing_subscriptions",AsyncMock(return_value=[])),patch.object(bot,"deliver_batch",AsyncMock()) as deliver:
            self.assertEqual(await bot.resume_fsub(c,UID), "resumed")
        self.assertEqual(deliver.await_args.args[1].user_data["search_pages"][key]["batch_cursor"],1)

class Tutorial(unittest.IsolatedAsyncioTestCase):
    async def test_tutorial_video_retains_verification_link(self):
        u,c,m=ctx()
        m.reply_markup=bot.InlineKeyboardMarkup([[bot.InlineKeyboardButton("Verify",url="https://softurl.in/foo")]])
        u.callback_query=NS(message=m)
        with patch.object(bot,"db_query",AsyncMock(return_value=[("file_id",)])):
            await bot.verification_help(u,c,movie_id=42)
        self.assertEqual(m.reply_video.await_args.kwargs["video"],"file_id")
        keys=m.reply_video.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertEqual(keys[0][0].url,"https://softurl.in/foo")
        m.reply_text.assert_not_awaited()

    async def test_missing_tutorial_fallback_keeps_batch(self):
        u,c,m=ctx()
        with patch.object(bot,"db_query",AsyncMock(return_value=[])),patch.dict(bot.os.environ,{"VERIFY_VIDEO_ID":""}):
            await bot.verification_help(u,c,batch_key="b"*12)
        self.assertIn("Get All Files",m.reply_text.await_args.args[0])
        self.assertEqual(m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data,"verifybatch:"+"b"*12)

    async def test_admin_upload_only_and_not_catalogued(self):
        for uid in (UID,bot.ADMIN):
            u,c,m=ctx()
            u.effective_user.id=uid
            m.caption="/verifyvideo"
            m.video=NS(file_id="video")
            with patch.object(bot,"db_query",AsyncMock()) as db,patch.object(bot,"sql") as sql:
                await bot.upload(u,c)
            sql.assert_not_called()
            self.assertEqual(db.await_count,int(uid==bot.ADMIN))
            if uid==bot.ADMIN:
                self.assertIn("verification_tutorial",db.await_args.args[0])
