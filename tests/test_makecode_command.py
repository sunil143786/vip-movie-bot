import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from test_compat import bot
import vip_features as vf


class MakeCodeCommandTests(unittest.IsolatedAsyncioTestCase):
    def update(self,uid,args,chat="private"):
        m=NS(chat=NS(type=chat,id=uid),reply_text=AsyncMock())
        return NS(effective_user=NS(id=uid),effective_chat=m.chat,effective_message=m),NS(args=args),m

    async def test_nonowner_sees_permission_message_without_db(self):
        u,c,m=self.update(bot.ADMIN+1,["30","5","24"])
        with patch.object(bot,"db_query",AsyncMock()) as db:
            await bot.makecode_command(u,c)
            db.assert_not_awaited()
        self.assertIn("admin-only",m.reply_text.await_args.args[0])
        self.assertIn(str(bot.ADMIN+1),m.reply_text.await_args.args[0])
        self.assertIn("ADMIN_ID",m.reply_text.await_args.args[0])

    async def test_owner_short_and_full_commands(self):
        for args,expected in ((["2"],(2,1,24)),(["30","5"],(30,5,24)),(["30","5","24"],(30,5,24))):
            u,c,m=self.update(bot.ADMIN,args)
            with patch.object(vf,"make_code",AsyncMock()) as create:
                await bot.makecode_command(u,c)
                create.assert_awaited_once_with(m,bot.db_query,*expected)

    async def test_owner_generation_returns_real_format_without_storing_code(self):
        u,c,m=self.update(bot.ADMIN,["2"])
        with patch.object(bot,"db_query",AsyncMock()) as db:
            await bot.makecode_command(u,c)
        query,args=db.await_args.args
        self.assertIn("INSERT INTO vip_codes",query)
        self.assertEqual(args[1:3],(2,1))
        self.assertEqual(len(args[0]),64)
        self.assertRegex(m.reply_text.await_args.args[0],r"JK-[A-F0-9]{16}")

    async def test_invalid_or_group_input_no_code(self):
        for args,chat in (([],"private"),(["no"],"private"),(["2","1","1","2"],"private"),(["2"],"group")):
            u,c,m=self.update(bot.ADMIN,args,chat)
            with patch.object(bot,"db_query",AsyncMock()) as db:
                await bot.makecode_command(u,c)
                db.assert_not_awaited()
            m.reply_text.assert_awaited_once()
        u,c,m=self.update(bot.ADMIN,["999"])
        with patch.object(bot,"db_query",AsyncMock()) as db:
            await bot.makecode_command(u,c)
            db.assert_not_awaited()
        self.assertIn("1–365",m.reply_text.await_args.args[0])

    async def test_makecode_help_explains_examples_and_defaults(self):
        for args in ([],["invalid"],["999"]):
            u,c,m=self.update(bot.ADMIN,args)
            with patch.object(bot,"db_query",AsyncMock()) as db:
                await bot.makecode_command(u,c)
                db.assert_not_awaited()
            help=m.reply_text.await_args.args[0]
            for example in ("/makecode 30 —","/makecode 30 1 —","/makecode 30 5 24","DAYS =","USES =","HOURS =","default 24"):
                self.assertIn(example,help)
        u,c,m=self.update(bot.ADMIN,["30","1"])
        with patch.object(vf,"make_code",AsyncMock()) as create:
            await bot.makecode_command(u,c)
            create.assert_awaited_once_with(m,bot.db_query,30,1,24)

    async def test_generation_failure_visible(self):
        u,c,m=self.update(bot.ADMIN,["2"])
        with patch.object(bot,"db_query",AsyncMock(side_effect=RuntimeError("offline"))):
            await bot.makecode_command(u,c)
        self.assertIn("Could not confirm",m.reply_text.await_args.args[0])
