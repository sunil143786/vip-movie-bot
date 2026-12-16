import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from test_compat import bot
import force_subscribe as fs

CID=-1001234567890
LINK="https://t.me/+private-example"


def api(chat_type="supergroup",username=None,status="administrator"):
    return NS(id=101,get_chat=AsyncMock(return_value=NS(id=CID,type=chat_type,username=username)),
              get_chat_member=AsyncMock(return_value=NS(status=status)),
              create_chat_invite_link=AsyncMock(return_value=NS(invite_link=LINK)))


class TestEnvironment(unittest.IsolatedAsyncioTestCase):
    def test_env_inputs(self):
        self.assertIsNone(fs.environment({}))
        cid,link,signature=fs.environment({"AUTH_CHANNEL":str(CID),"AUTH_CHANNEL_LINK":LINK})
        self.assertEqual((cid,link),(CID,LINK))
        self.assertEqual(len(signature),64)
        self.assertNotIn(LINK,signature)
        for env in [{"AUTH_CHANNEL_LINK":LINK},{"AUTH_CHANNEL":"https://t.me/+abc"},{"AUTH_CHANNEL":"123"},{"AUTH_CHANNEL":"-100","AUTH_CHANNEL_LINK":"https://evil.invalid/join"},{"AUTH_CHANNEL":"-100","AUTH_CHANNEL_LINK":"https://t.me/c/123/9"}]:
            with self.assertRaises(fs.FsubConfigError):
                fs.environment(env)

    async def test_private_group_explicit_link_and_auto_enable(self):
        telegram=api()
        query=AsyncMock(side_effect=[[],[]])
        result=await fs.sync_environment(telegram,query,{"AUTH_CHANNEL":str(CID),"AUTH_CHANNEL_LINK":LINK})
        self.assertIn("configured successfully",result)
        telegram.get_chat_member.assert_awaited_once_with(CID,101)
        telegram.create_chat_invite_link.assert_not_awaited()
        update,args=query.await_args.args
        self.assertIn("WHERE env_managed AND id<>%s",update)
        self.assertIn("INSERT INTO fsub_channels(id,link,env_managed)",update)
        self.assertEqual(args[:3],(CID,CID,LINK))
        self.assertIs(args[-1],True)

    async def test_channel_auto_invite_and_unchanged_off(self):
        telegram=api("channel")
        env={"AUTH_CHANNEL":str(CID)}
        signature=fs.environment(env)[2]
        q=AsyncMock(side_effect=[[],[]])
        await fs.sync_environment(telegram,q,env)
        telegram.create_chat_invite_link.assert_awaited_once_with(CID,name="Force Subscribe",creates_join_request=False)
        self.assertIs(q.await_args.args[1][-1],True)
        telegram.create_chat_invite_link.reset_mock()
        q=AsyncMock(side_effect=[[(signature,LINK)],[]])
        await fs.sync_environment(telegram,q,env)
        telegram.create_chat_invite_link.assert_not_awaited()
        self.assertEqual(q.await_args.args[1][2],LINK)
        self.assertIs(q.await_args.args[1][-1],False)

    async def test_public_chat_uses_username(self):
        telegram=api(username="public_channel")
        self.assertEqual(await fs.resolve(telegram,CID),"https://t.me/public_channel")
        telegram.create_chat_invite_link.assert_not_awaited()

    async def test_wrong_public_link_and_not_admin(self):
        telegram=api(username="correct_channel")
        telegram.get_chat.side_effect=[NS(id=CID,type="channel",username="correct_channel"),NS(id=CID-1)]
        with self.assertRaises(fs.FsubConfigError):
            await fs.resolve(telegram,CID,"https://t.me/wrong_channel")
        telegram=api(status="member")
        query=AsyncMock(return_value=[])
        with self.assertRaises(fs.FsubConfigError):
            await fs.sync_environment(telegram,query,{"AUTH_CHANNEL":str(CID)})
        self.assertEqual(query.await_count,1)

    async def test_removal_preserves_manual_channels(self):
        query=AsyncMock(return_value=[])
        await fs.sync_environment(api(),query,{})
        statement=query.await_args.args[0]
        self.assertIn("DELETE FROM fsub_channels WHERE env_managed",statement)
        self.assertIn("WHERE NOT env_managed",statement)


class TestFsubCommands(unittest.IsolatedAsyncioTestCase):
    def update(self,cmd,uid=None):
        uid=bot.ADMIN if uid is None else uid
        m=NS(text=cmd,chat=NS(type="private"),reply_text=AsyncMock())
        return NS(effective_user=NS(id=uid),effective_chat=m.chat,effective_message=m)

    async def test_id_only_command_accepts_private_group(self):
        user=self.update("/fsubadd "+str(CID))
        context=NS(args=[str(CID)],bot=api(),bot_data={})
        query=AsyncMock(side_effect=[[],[]])
        with patch.object(bot,"db_query",query):
            await bot.admin(user,context)
        self.assertIn("chat saved",user.effective_message.reply_text.await_args.args[0])
        self.assertEqual(query.await_args.args[1],(CID,LINK))

    async def test_link_only_command_explains_id(self):
        user=self.update("/fsubadd "+LINK)
        context=NS(args=[LINK],bot=api(),bot_data={})
        with patch.object(bot,"db_query",AsyncMock()) as query:
            await bot.admin(user,context)
        self.assertIn("negative Telegram",user.effective_message.reply_text.await_args.args[0])
        query.assert_not_awaited()

    async def test_status_shows_variable_source_and_no_private_invite(self):
        user=self.update("/fsublist")
        context=NS(args=[],bot_data={"fsub_env_status":"AUTH_CHANNEL configured successfully."})
        with patch.object(bot,"db_query",AsyncMock(side_effect=[[(True,)],[(CID,True)]])):
            await bot.admin(user,context)
        message=user.effective_message.reply_text.await_args.args[0]
        self.assertIn("Force Subscribe: ON",message)
        self.assertIn("Variables",message)
        self.assertNotIn(LINK,message)

    async def test_membership_gate_uses_configured_chat_and_correct_retry(self):
        user=self.update("test",uid=bot.ADMIN+1)
        telegram=api()
        telegram.get_chat_member.return_value=NS(status="left")
        query=AsyncMock(side_effect=[[(True,)],[(CID,LINK)],[]])
        with patch.object(bot,"db_query",query):
            self.assertFalse(await bot.subscription_ok(user,NS(bot=telegram),42,batch_key="example"))
        markup=user.effective_message.reply_text.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertEqual(markup[0][0].url,LINK)
        self.assertEqual(markup[-1][0].callback_data,"batchget:example")

    async def test_member_passes(self):
        user=self.update("test",uid=bot.ADMIN+1)
        telegram=api(status="member")
        with patch.object(bot,"db_query",AsyncMock(side_effect=[[(True,)],[(CID,LINK)]])):
            self.assertTrue(await bot.subscription_ok(user,NS(bot=telegram),42))
        user.effective_message.reply_text.assert_not_awaited()
