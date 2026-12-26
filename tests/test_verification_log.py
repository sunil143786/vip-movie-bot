import unittest
from unittest.mock import AsyncMock,patch
from types import SimpleNamespace as NS
import verification_log as v

class VerificationLogTests(unittest.IsolatedAsyncioTestCase):
    def test_count_arguments_ist_and_identity(self):
        self.assertEqual(v.count_args("Website / App","  Member   Name  ",42,66600),(1,"Website / App","Member Name","42",66600))
        self.assertIn("FROM verified v",v.COUNT_CTE)
        self.assertIn("verification_log_summary.total+1",v.COUNT_CTE)
    async def test_existing_message_edited_once_no_new_log(self):
        row=(1,3,7,"Telegram bot","Example","42",100000,110000,-100123,25)
        db=AsyncMock(return_value=[row])
        bot=NS(edit_message_text=AsyncMock(),send_message=AsyncMock(),delete_message=AsyncMock())
        with patch.dict("os.environ",{"LOG_CHANNEL_ID":"-100123"}):
            await v.publish(db,bot)
        bot.edit_message_text.assert_awaited_once()
        self.assertEqual(bot.edit_message_text.await_args.kwargs["message_id"],25)
        text=bot.edit_message_text.await_args.kwargs["text"]
        self.assertIn("Total verifications: 7",text);self.assertIn("Latest member: Example",text)
        bot.send_message.assert_not_awaited();bot.delete_message.assert_not_awaited()
    async def test_first_message_persists_id(self):
        row=(1,1,1,"Website / App","example","7",100000,110000,None,None)
        db=AsyncMock(side_effect=[[row],[(1,)]])
        bot=NS(edit_message_text=AsyncMock(),send_message=AsyncMock(return_value=NS(message_id=88)),delete_message=AsyncMock())
        with patch.dict("os.environ",{"LOG_CHANNEL_ID":"-100123"}):
            await v.publish(db,bot)
        bot.send_message.assert_awaited_once();bot.edit_message_text.assert_not_awaited()
        self.assertEqual(db.await_args.args[1],(-100123,88,None,None))
