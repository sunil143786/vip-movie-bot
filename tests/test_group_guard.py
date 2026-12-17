import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from test_compat import bot
import group_guard as gg

CFG=(True,True,True,True,True,True,list(gg.DEFAULT_WORDS))

class TestGuard(unittest.IsolatedAsyncioTestCase):
    def make(self,text="Example Film",status="member",args=(),edited=False):
        m=NS(text=text,message_id=1,reply_text=AsyncMock())
        u=NS(effective_chat=NS(id=-1001,type="supergroup"),effective_user=NS(id=123,is_bot=False,full_name="User"),effective_message=m,edited_message=m if edited else None)
        c=NS(bot_data={},args=args,bot=NS(id=999,get_chat_member=AsyncMock(return_value=NS(status=status)),delete_message=AsyncMock(),ban_chat_member=AsyncMock(),unban_chat_member=AsyncMock()))
        return u,c,m
    async def test_default_off(self):
        u,c,m=self.make("https://example.com")
        db=AsyncMock(return_value=[(None,)*7])
        self.assertFalse(await gg.inspect(u,c,db,()))
        c.bot.delete_message.assert_not_awaited()
        self.assertFalse(gg.smart_enabled(c,-1001))
    async def test_link_and_bad_word(self):
        for text in ("https://example.com","bad "+gg.DEFAULT_WORDS[0],"www.example.com"):
            u,c,m=self.make(text)
            db=AsyncMock(return_value=[CFG])
            self.assertTrue(await gg.inspect(u,c,db,()))
            c.bot.delete_message.assert_awaited_once_with(chat_id=-1001,message_id=1)
            self.assertEqual(db.await_count,1)
    async def test_normal_and_admin(self):
        for txt,status in (("Example Film","member"),("https://example.com","administrator")):
            u,c,m=self.make(txt,status)
            db=AsyncMock(side_effect=[[CFG],[]])
            self.assertFalse(await gg.inspect(u,c,db,()))
            c.bot.delete_message.assert_not_awaited()
            self.assertIn("INSERT INTO group_guard_activity",db.await_args.args[0])
            self.assertTrue(gg.smart_enabled(c,-1001))
            self.assertFalse(gg.smart_enabled(c,-1002))
    async def test_edited_link_and_delete_failure(self):
        u,c,m=self.make("https://example.com",edited=True)
        c.bot.delete_message.side_effect=RuntimeError()
        self.assertTrue(await gg.inspect(u,c,AsyncMock(return_value=[CFG]),()))
    async def test_hidden_link(self):
        u,c,m=self.make("click here")
        m.entities=[NS(type="text_link")]
        self.assertTrue(await gg.inspect(u,c,AsyncMock(return_value=[CFG]),()))
    async def test_excluded(self):
        u,c,m=self.make("https://example.com")
        db=AsyncMock()
        self.assertFalse(await gg.inspect(u,c,db,(-1001,)))
        db.assert_not_awaited()
    def test_spam(self):
        c=NS(bot_data={})
        for i in range(2):
            self.assertFalse(gg.spam(c,1,2,"same",i))
        self.assertTrue(gg.spam(c,1,2,"same",2))
        self.assertFalse(gg.spam(c,2,2,"same",2))
        self.assertFalse(gg.spam(c,1,2,"same",40))
        for i in range(5):
            self.assertEqual(gg.spam(c,3,2,str(i),i),False)
        self.assertTrue(gg.spam(c,3,2,"last",5))
    async def test_only_admin_can_enable(self):
        u,c,m=self.make("/groupguard on",args=["on"])
        db=AsyncMock(return_value=[])
        await gg.command(u,c,db,())
        self.assertEqual(db.await_count,1)
        self.assertIn("administrators",m.reply_text.await_args.args[0])
        u,c,m=self.make("/groupguard on","administrator",["on"])
        db=AsyncMock(side_effect=[[],[(None,)*7],[]])
        await gg.command(u,c,db,())
        self.assertEqual(db.await_args.args[1],(-1001,True))
        self.assertIn("Protection: ON",m.reply_text.await_args.args[0])
    async def test_admin_protection(self):
        u,c,m=self.make("/groupmod ban","administrator",["ban"])
        m.reply_to_message=NS(from_user=NS(id=456,is_bot=False))
        c.bot.get_chat_member.side_effect=[NS(status="administrator",can_restrict_members=True),NS(status="administrator")]
        await gg.command(u,c,AsyncMock(side_effect=[[],[CFG]]),())
        c.bot.ban_chat_member.assert_not_awaited()
        self.assertIn("protected",m.reply_text.await_args.args[0])
    async def test_authorized_ban(self):
        u,c,m=self.make("/groupmod ban","administrator",["ban"])
        m.reply_to_message=NS(from_user=NS(id=456,is_bot=False))
        c.bot.get_chat_member.side_effect=[NS(status="administrator",can_restrict_members=True),NS(status="member")]
        await gg.command(u,c,AsyncMock(side_effect=[[],[CFG]]),())
        c.bot.ban_chat_member.assert_awaited_once_with(-1001,456)
    async def test_reports(self):
        u,c,m=self.make("/grouptop","creator")
        await gg.command(u,c,AsyncMock(side_effect=[[],[CFG],[(456,"<b>",10)]]),())
        self.assertIn("&lt;b&gt;",m.reply_text.await_args.args[0])
        u,c,m=self.make("/groupinactive 7","creator",["7"])
        c.bot.get_chat_member.side_effect=[NS(status="creator"),NS(status="member"),NS(status="left")]
        rows=[(456,"Active before",int(time.time())-8*86400),(789,"Departed",0)]
        await gg.command(u,c,AsyncMock(side_effect=[[],[CFG],rows]),())
        text=m.reply_text.await_args.args[0]
        self.assertIn("Active before",text)
        self.assertNotIn("Departed",text)
    async def test_wrapper_stops_search(self):
        u,c,m=self.make()
        with patch.object(gg,"inspect",AsyncMock(return_value=True)):
            with self.assertRaises(bot.ApplicationHandlerStop):
                await bot.group_guard_message(u,c)
