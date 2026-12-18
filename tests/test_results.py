import os
import time
import types
import unittest
from unittest.mock import AsyncMock,patch

from test_compat import bot
from search_filters import FILTERS

NS=types.SimpleNamespace
KEY="abcdef012345"


class TestResultMenus(unittest.IsolatedAsyncioTestCase):
    def context(self,chat_id=202):
        m=NS(chat=NS(type="private" if chat_id>0 else "supergroup"),chat_id=chat_id,
             reply_text=AsyncMock(return_value=NS(chat_id=chat_id,message_id=1)),
             edit_text=AsyncMock(),reply_photo=AsyncMock(),from_user=NS(is_bot=False),text="Title")
        c=NS(bot=NS(username="test_catalogue_bot"),user_data={},args=[])
        u=NS(effective_user=NS(id=202,first_name="A & B"),effective_chat=m.chat,effective_message=m,message=m)
        return u,c,m

    def query(self, links=True):
        def sql(q,args=()):
            if q.startswith("SELECT COUNT(*) FROM catalogue"):return [(18,)]
            if q.startswith("SELECT id,name,file_size FROM catalogue"):return [(101,"Sample <Test>.mkv",1024**3),(102,"Sample2.mkv",512)]
            if q.startswith("SELECT result_links"):return [(links,)]
            if q.startswith("SELECT enabled,minutes"):return [(False,10)]
            if q.startswith("SELECT private_enabled"):return [(True,)]
            return []
        return sql

    async def test_link_result_rows_and_next(self):
        u,c,m=self.context()
        with patch.object(bot,"sql",side_effect=self.query()):
            await bot.listing(m,c,name="Sample")
        text=m.reply_text.await_args.args[0]
        markup=m.reply_text.await_args.kwargs["reply_markup"]
        rows=markup.inline_keyboard
        self.assertEqual([len(r) for r in rows[:4]],[1,2,2,1])
        self.assertIn("ʟᴀɴɢᴜᴀɢᴇ",rows[0][0].text)
        self.assertIn("ǫᴜᴀʟɪᴛʏ",rows[1][0].text)
        self.assertIn("ʏᴇᴀʀ",rows[1][1].text)
        key=next(iter(c.user_data["search_pages"]))
        self.assertTrue(rows[3][0].url.endswith("batch_"+key))
        self.assertIn("Sample &lt;Test&gt;.mkv",text)
        self.assertIn("start=file_101",text)
        self.assertEqual(len(rows[4]),2)
        self.assertEqual(rows[4][1].callback_data,f"pg:{key}:1")
        self.assertEqual(len(rows),5)
        self.assertFalse(any(getattr(b,"callback_data",None) in ("search","home") for row in rows for b in row))

    async def test_individual_file_buttons_and_middle_navigation(self):
        u,c,m=self.context()
        with patch.object(bot,"sql",side_effect=self.query(False)):
            await bot.listing(m,c,name="Sample",page=1)
        text=m.reply_text.await_args.args[0]
        rows=m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertNotIn("start=file_",text)
        self.assertTrue(rows[4][0].url.endswith("file_101"))
        self.assertTrue(rows[5][0].url.endswith("file_102"))
        self.assertEqual(len(rows[6]),3)

    async def test_filter_opens_full_choice_menu(self):
        u,c,m=self.context()
        with patch.object(bot,"sql",side_effect=self.query()):
            await bot.listing(m,c,name="Sample",page=1)
            key=next(iter(c.user_data["search_pages"]))
            u.callback_query=NS(message=m)
            await bot.search_callback(u,c,f"fm:{key}:lg:0")
        text=m.edit_text.await_args.args[0]
        rows=m.edit_text.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertIn("Choose Language",text)
        self.assertEqual(len(rows[0]),2)
        self.assertEqual(rows[-1][0].callback_data,f"pg:{key}:1")
        self.assertIn("gujarati",FILTERS["lg"][2])

    async def test_start_photo_and_real_home_actions(self):
        u,c,m=self.context()
        def sql(q,args=()):
            if q.startswith("SELECT enabled,minutes"): return [(True,10)]
            return [("Welcome custom!",)] if q.startswith("SELECT welcome") else []
        with patch.dict(os.environ,{"WELCOME_PHOTO_ID":"existing-photo-id"}),patch.object(bot,"sql",side_effect=sql):
            await bot.start(u,c)
        m.reply_photo.assert_awaited_once()
        kwargs=m.reply_photo.await_args.kwargs
        self.assertIn("Jai Shree Krishna",kwargs["caption"])
        self.assertIn("A &amp; B",kwargs["caption"])
        self.assertIn("Welcome custom!",kwargs["caption"])
        self.assertIn("Other chat messages auto-delete after 10 minutes",kwargs["caption"])
        self.assertIn("Welcome menu stays available",kwargs["caption"])
        markup=kwargs["reply_markup"]
        self.assertTrue(markup.inline_keyboard[0][0].url.endswith("?startgroup=start"))
        actions={getattr(b,"callback_data",None) for row in markup.inline_keyboard for b in row}
        self.assertTrue({"features","plans","about","all","advanced","support"}.issubset(actions))
        self.assertTrue({"font","voice","aiphoto","requestmovie","trending"}.isdisjoint(actions))
        self.assertTrue({"verify","profile","search"}.isdisjoint(actions))
        self.assertEqual([b.callback_data for b in markup.inline_keyboard[4]],["support"])
        self.assertEqual([b.callback_data for b in markup.inline_keyboard[2]],["all","about"])
        self.assertNotIn("with the buttons below",kwargs["caption"])
        self.assertIn("Verification appears when a file requires it.",kwargs["caption"])
        self.assertIn("Premium members",kwargs["caption"])


class TestBatch(unittest.IsolatedAsyncioTestCase):
    def context(self,chat=-1001234):
        m=NS(reply_text=AsyncMock())
        u=NS(effective_chat=NS(type="private"),effective_user=NS(id=202),effective_message=m,message=m)
        state={"created":int(time.time()),"chat":chat,"ids":[1,2]}
        c=NS(args=[],user_data={"search_pages":{KEY:state}},bot=NS(username="test_catalogue_bot"))
        return u,c,state

    async def test_batch_resumes_without_resending_completed_file(self):
        u,c,state=self.context()
        with patch.object(bot,"group_filter_enabled",return_value=True),patch.object(bot,"deliver_file",AsyncMock(side_effect=[True,None,True])) as send,patch.object(bot.asyncio,"sleep",AsyncMock()):
            await bot.deliver_batch(u,c,KEY)
            self.assertEqual(state["batch_cursor"],1)
            self.assertFalse(state["batch_busy"])
            await bot.deliver_batch(u,c,KEY)
            self.assertEqual(state["batch_cursor"],2)
            self.assertEqual(state["batch_sent"],2)
            self.assertEqual([call.args[2] for call in send.await_args_list],[1,2,2])
            self.assertTrue(all(call.kwargs["batch_key"]==KEY for call in send.await_args_list))
            await bot.deliver_batch(u,c,KEY)
            self.assertEqual(send.await_count,3)

    async def test_expired_or_foreign_page_cannot_send(self):
        u,c,state=self.context()
        c.user_data={}
        with patch.object(bot,"deliver_file",AsyncMock()) as deliver:
            await bot.deliver_batch(u,c,KEY)
            deliver.assert_not_awaited()
        self.assertIn("expired",u.effective_message.reply_text.await_args.args[0])

    async def test_start_batch_link(self):
        u,c,state=self.context()
        c.args=["batch_"+KEY]
        with patch.object(bot,"sql",return_value=[]),patch.object(bot,"deliver_batch",AsyncMock()) as send:
            await bot.start(u,c)
        send.assert_awaited_once_with(u,c,KEY)

    async def test_verification_returns_to_same_batch(self):
        u,c,state=self.context()
        def query(q,args=()):
            if q.startswith("SELECT stage,movie_id"):return [(1,1,KEY)]
            if q.startswith("WITH consumed"):return [(202,)]
            return []
        with patch.object(bot,"sql",side_effect=query),patch.object(bot,"verification_policy",return_value=(True,12,3,4,4)),patch.object(bot,"active",return_value=False),patch.object(bot,"next_verification",return_value=1):
            await bot.complete_verification(u,c,"test-token")
        markup=u.effective_message.reply_text.await_args.kwargs["reply_markup"]
        self.assertEqual(markup.inline_keyboard[0][0].callback_data,"batchget:"+KEY)

    async def test_batch_verification_buttons(self):
        keys=bot.verification_buttons(batch_key=KEY)
        self.assertEqual(keys[0][0].callback_data,"verifybatch:"+KEY)
        self.assertEqual(keys[1][0].callback_data,"verifybatchhelp:"+KEY)
        self.assertEqual(keys[2][0].callback_data,"plans")


class TestGroupResultHeader(unittest.IsolatedAsyncioTestCase):
    async def test_group_header_mention_and_filter_pagination(self):
        u,c,m=TestResultMenus().context(-1001234)
        u.effective_user.full_name="A <B> & C"
        requester=bot.result_requester(u.effective_user)
        with patch.object(bot,"sql",side_effect=TestResultMenus().query()),patch.object(bot,"group_filter_enabled",return_value=True):
            await bot.listing(m,c,name="Rrr",requester=requester)
            first=m.reply_text.await_args.args[0]
            self.assertIn("🎬 <b>Movie / Series:</b> RRR",first)
            expected='<a href="tg://user?id=202">A &lt;B&gt; &amp; C</a>'
            self.assertIn(expected,first)
            self.assertIn("Files found:</b> 18",first)
            key=next(iter(c.user_data["search_pages"]))
            u.callback_query=NS(message=m)
            # Telegram callback messages are authored by the bot, not by the searcher.
            m.from_user=NS(id=999,is_bot=True,full_name="Bot")
            await bot.search_callback(u,c,f"fm:{key}:lg:0")
            self.assertIn(expected,m.edit_text.await_args.args[0])
            await bot.search_callback(u,c,f"pg:{key}:1")
            self.assertIn(expected,m.edit_text.await_args.args[0])
            self.assertIn("Movie / Series:</b> RRR",m.edit_text.await_args.args[0])
            self.assertNotIn("tg://user?id=999",m.edit_text.await_args.args[0])

    async def test_private_result_unchanged(self):
        u,c,m=TestResultMenus().context()
        with patch.object(bot,"sql",side_effect=TestResultMenus().query()):
            await bot.listing(m,c,name="Sample",requester=(202,"Member"))
        text=m.reply_text.await_args.args[0]
        self.assertIn("Results for Sample",text)
        self.assertNotIn("Requested by",text)

    def test_bot_or_invalid_user_not_mentioned(self):
        self.assertIsNone(bot.result_requester(NS(id=999,is_bot=True,full_name="Bot")))
        self.assertIsNone(bot.result_requester(NS(id=-1002,is_bot=False,full_name="Group")))


class TestPageJump(unittest.IsolatedAsyncioTestCase):
    async def test_small_page_grid_and_jump(self):
        u,c,m=TestResultMenus().context()
        with patch.object(bot,"sql",side_effect=TestResultMenus().query()):
            await bot.listing(m,c,name="Sample",language="hindi")
            key=next(iter(c.user_data["search_pages"]))
            pages=c.user_data["search_pages"][key]["pages"]
            buttons=[b for row in m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard for b in row]
            self.assertTrue(any(b.text==f"JUMP PAGE 1/{pages}" and b.callback_data==f"jump:{key}:0" for b in buttons if hasattr(b,"callback_data")))
            u.callback_query=NS(message=m)
            await bot.search_callback(u,c,f"jump:{key}:0")
            grid=m.edit_text.await_args.kwargs["reply_markup"].inline_keyboard
            self.assertIn("Choose Page",m.edit_text.await_args.args[0])
            self.assertEqual([b.callback_data for row in grid[:-1] for b in row],[f"pg:{key}:{i}" for i in range(pages)])
            await bot.search_callback(u,c,f"pg:{key}:{pages-1}")
            latest=list(c.user_data["search_pages"].values())[-1]
            self.assertEqual(latest["page"],pages-1)
            self.assertEqual(latest["selections"]["language"],"hindi")

    async def test_large_page_number_keypad_and_requester(self):
        u,c,m=TestResultMenus().context(-1001234)
        requester=(202,"A & B")
        data=(12640,1580,0,[(101,"Example",100)],"",[],True)
        with patch.object(bot,"search_result_data",return_value=data) as search,patch.object(bot,"group_filter_enabled",return_value=True),patch.object(bot.vip_features,"record_search",AsyncMock()):
            await bot.listing(m,c,name="Example",requester=requester)
            key=next(iter(c.user_data["search_pages"]))
            u.callback_query=NS(message=m)
            for digits in (0,1,15,158,1580):
                await bot.search_callback(u,c,f"jump:{key}:{digits}")
                self.assertIn('tg://user?id=202',m.edit_text.await_args.args[0])
                grid=m.edit_text.await_args.kwargs["reply_markup"].inline_keyboard
                self.assertLessEqual(sum(len(row) for row in grid),20)
                self.assertTrue(all(len(b.callback_data.encode())<=64 for row in grid for b in row))
            self.assertIn("Selected: <b>1580</b>",m.edit_text.await_args.args[0])
            self.assertEqual(grid[-2][0].callback_data,f"pg:{key}:1579")
            await bot.search_callback(u,c,f"pg:{key}:1579")
            self.assertEqual(search.call_args.args[2],1579)

    async def test_invalid_and_foreign_jump_rejected(self):
        u,c,m=TestResultMenus().context()
        with patch.object(bot,"sql",side_effect=TestResultMenus().query()):
            await bot.listing(m,c,name="Sample")
            key=next(iter(c.user_data["search_pages"]))
            u.callback_query=NS(message=m)
            for data in (f"jump:{key}:999999",f"jump:{key}:bad",f"pg:{key}:99999",f"pg:{key}:-1"):
                await bot.search_callback(u,c,data)
            m.edit_text.assert_not_awaited()
            c.user_data["search_pages"][key]["chat"]=-1001
            await bot.search_callback(u,c,f"jump:{key}:0")
            self.assertIn("expired",m.reply_text.await_args.args[0])
