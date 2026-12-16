import asyncio
import os
import re
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from search_filters import build_where, pattern_for, verification_stage, FILTERS, PAGE_SIZE


class TestFilters(unittest.TestCase):
    def test_query_parameters(self):
        where,args=build_where("all","My_Title 2024",{"season":"2","episode":"10","year":"2024","quality":"4k","language":"hindi"})
        self.assertEqual(where.count("%s"),len(args))
        self.assertNotIn("Title",where)
        self.assertIn("%title%",args)
        self.assertIn("2160p"," ".join(args))
        self.assertIn("~* %s",where)

    def test_number_boundaries(self):
        def matches(kind,value,s):
            pattern=pattern_for(kind,value)
            # Convert inverted POSIX classes separately.
            pattern=pattern.replace("[^[:alnum:]]","[^a-zA-Z0-9]").replace("[^[:digit:]]","[^0-9]").replace("[[:alnum:]]","[a-zA-Z0-9]").replace("[[:digit:]]","[0-9]")
            return bool(re.search(pattern,s,re.I))
        self.assertTrue(matches("sn","1","Title.S01E02.720p"))
        self.assertFalse(matches("sn","1","Title.S10E02.720p"))
        self.assertTrue(matches("ep","2","Title.S01E02.720p"))
        self.assertTrue(matches("ep","2","Movie Episode 02"))
        self.assertFalse(matches("ep","2","Title.S01E20.720p"))
        self.assertTrue(matches("yr","2024","Title_2024_1080p"))
        self.assertFalse(matches("yr","2024","Title_20245"))
        self.assertTrue(matches("ql","4k","Movie.2160p"))

    def test_filter_values(self):
        with self.assertRaises(ValueError):
            build_where("all","",{"year":"2024' OR TRUE"})
        for kind,(_,_,values) in FILTERS.items():
            for value in values[1:]:
                self.assertIsInstance(pattern_for(kind,value),str)
        self.assertEqual(PAGE_SIZE,8)


class TestStages(unittest.TestCase):
    def test_progress(self):
        now=1_000_000
        exp=now+12*3600
        self.assertEqual(verification_stage(now,None,1,None,3,4,4),1)
        self.assertEqual(verification_stage(now+4*3600-1,exp,1,now,3,4,4),0)
        self.assertEqual(verification_stage(now+4*3600,exp,1,now,3,4,4),2)
        self.assertEqual(verification_stage(now+8*3600,exp,2,now+4*3600,3,4,4),3)
        self.assertEqual(verification_stage(now+9*3600,exp,3,now+8*3600,3,4,4),0)
        self.assertEqual(verification_stage(exp,exp,3,now+8*3600,3,4,4),1)

    def test_legacy_and_one_stage(self):
        self.assertEqual(verification_stage(100,200,1,None,3,1,1),0)
        self.assertEqual(verification_stage(10000,20000,1,1,1,1,1),0)


# Load the real bot functions with small test doubles when dependencies are absent.
class Button:
    def __init__(self,text,**kwargs):
        self.text=text
        self.__dict__.update(kwargs)

class Markup:
    def __init__(self,inline_keyboard):
        self.inline_keyboard=inline_keyboard

def load_bot():
    os.environ.setdefault("ADMIN_ID","101")
    try:
        import telegram, psycopg
    except ImportError:
        telegram=types.ModuleType("telegram")
        telegram.InlineKeyboardButton=Button
        telegram.InlineKeyboardMarkup=Markup
        telegram.Update=object
        telegram.LabeledPrice=Button
        ext=types.ModuleType("telegram.ext")
        for name in ("PreCheckoutQueryHandler","ApplicationHandlerStop","ChatJoinRequestHandler","ChatMemberHandler","Application","CommandHandler","CallbackQueryHandler","MessageHandler","filters"):
            setattr(ext,name,type(name,(Exception,),{}))
        sys.modules["telegram"]=telegram
        sys.modules["telegram.ext"]=ext
        sys.modules["psycopg"]=types.ModuleType("psycopg")
    import bot
    return bot


bot=load_bot()

class TestBot(unittest.IsolatedAsyncioTestCase):
    def update(self, uid=202):
        m=types.SimpleNamespace(chat=types.SimpleNamespace(type="private"),reply_text=AsyncMock(),reply_document=AsyncMock(return_value=types.SimpleNamespace(chat_id=uid,message_id=1)),reply_video=AsyncMock(),reply_photo=AsyncMock())
        return types.SimpleNamespace(effective_chat=m.chat,effective_message=m,effective_user=types.SimpleNamespace(id=uid))

    async def test_premium_bypasses_verification(self):
        u=self.update()
        def query(q,args=()):
            if q.startswith("SELECT name,description"): return [("Authorized sample","", "file","document","free")]
            if q.startswith("SELECT enabled,minutes"): return [(False,10)]
            if q.startswith("SELECT protect"): return [(False,)]
            return []
        with patch.object(bot,"sql",side_effect=query),patch.object(bot,"active",return_value=True),patch.object(bot,"subscription_ok",AsyncMock(return_value=True)),patch.object(bot,"verification_link",AsyncMock()) as verify:
            self.assertTrue(await bot.deliver_file(u,None,1))
            verify.assert_not_awaited()
            u.effective_message.reply_document.assert_awaited_once()

    async def test_free_requires_verification_with_file_id(self):
        u=self.update()
        with patch.object(bot,"sql",return_value=[("Authorized sample","","file","document","free")]),patch.object(bot,"active",return_value=False),patch.object(bot,"subscription_ok",AsyncMock(return_value=True)),patch.object(bot,"verification_settings",return_value=(True,12)),patch.object(bot,"verified",return_value=False),patch.object(bot,"verification_link",AsyncMock()) as verify:
            self.assertIsNone(await bot.deliver_file(u,None,42))
            verify.assert_awaited_once_with(u,None,42)
            u.effective_message.reply_document.assert_not_awaited()

    async def test_free_verified_delivered(self):
        u=self.update()
        def query(q,args=()):
            if q.startswith("SELECT name,description"): return [("Authorized sample","", "file","document","free")]
            if q.startswith("SELECT enabled,minutes"): return [(False,10)]
            if q.startswith("SELECT protect"): return [(False,)]
            return []
        with patch.object(bot,"sql",side_effect=query),patch.object(bot,"active",return_value=False),patch.object(bot,"subscription_ok",AsyncMock(return_value=True)),patch.object(bot,"verification_settings",return_value=(True,12)),patch.object(bot,"verified",return_value=True):
            self.assertTrue(await bot.deliver_file(u,None,1))

    async def test_no_shortener_still_offers_premium(self):
        u=self.update()
        c=types.SimpleNamespace(bot=types.SimpleNamespace(username="example_bot"))
        with patch.dict(os.environ,{"SOFTURL_API":""}),patch.object(bot,"verification_policy",return_value=(True,12,3,4,4)),patch.object(bot,"next_verification",return_value=1),patch.object(bot,"active",return_value=False):
            await bot.verification_link(u,c,42)
        markup=u.effective_message.reply_text.await_args.kwargs["reply_markup"]
        self.assertTrue(any(b.callback_data=="plans" for row in markup.inline_keyboard for b in row))
        self.assertTrue(any(b.callback_data=="verify:42" for row in markup.inline_keyboard for b in row))

    async def test_success_has_original_file(self):
        u=self.update()
        calls=[]
        def query(q,args=()):
            calls.append((q,args))
            if q.startswith("SELECT stage,movie_id"): return [(1,42,None)]
            if q.startswith("WITH consumed"): return [(202,)]
            return []
        with patch.object(bot,"sql",side_effect=query),patch.object(bot,"verification_policy",return_value=(True,12,3,4,4)),patch.object(bot,"active",return_value=False),patch.object(bot,"next_verification",return_value=1):
            await bot.complete_verification(u,None,"example-token")
        self.assertTrue(any("uid=%s AND expiry>%s" in q for q,args in calls))
        markup=u.effective_message.reply_text.await_args.kwargs["reply_markup"]
        self.assertEqual(markup.inline_keyboard[0][0].callback_data,"movie:42")

    async def test_invalid_token_does_not_grant_access(self):
        u=self.update()
        with patch.object(bot,"sql",return_value=[]) as sql,patch.object(bot,"verification_policy",return_value=(True,12,3,4,4)):
            await bot.complete_verification(u,None,"bad")
        self.assertEqual(sql.call_count,1)
        self.assertIn("Invalid",u.effective_message.reply_text.await_args.args[0])


if __name__=="__main__":
    unittest.main()
