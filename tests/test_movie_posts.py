import re
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from PIL import Image
from test_compat import bot
import movie_posts as posts

TOKEN='a'*24
META={'Title':'Example Film','Year':'2026','imdbRating':'7.2','imdbVotes':'500','Genre':'Crime, Drama','Plot':'A short original example.','Poster':'https://m.media-amazon.com/poster.jpg','imdbID':'tt1234567'}

class PostTests(unittest.IsolatedAsyncioTestCase):
    def context(self,uid=101,chat='private',args=None):
        m=NS(text='/post',chat=NS(type=chat,id=uid),chat_id=uid,reply_text=AsyncMock(),reply_photo=AsyncMock(return_value=NS(message_id=1)),from_user=NS(is_bot=False))
        u=NS(effective_user=NS(id=uid,first_name='Member'),effective_chat=m.chat,effective_message=m,message=m)
        c=NS(args=args or [],user_data={},bot=NS(username='test_catalogue_bot',send_message=AsyncMock(),send_photo=AsyncMock()))
        return u,c,m

    def test_normalize_year_and_escape_metadata(self):
        self.assertEqual(posts.normalize_title('Example Film [2026]'),('Example Film','2026','Example Film 2026'))
        self.assertEqual(posts.normalize_title('1917'),('1917',None,'1917'))
        self.assertFalse(posts.verified_match(META,'Example Film','2025'))
        self.assertFalse(posts.verified_match(META,'Different Film','2026'))
        self.assertTrue(posts.verified_match(META,'Example.Film','2026'))
        self.assertIsNone(posts.safe_poster({'Poster':'https://evil.example/poster.jpg'}))
        txt=posts.caption('Example Film','2026',{**META,'Plot':'<b>fake markup</b>'},2)
        self.assertIn('&lt;b&gt;',txt);self.assertIn('7.2/10 (500 votes)',txt)
        self.assertIn('Crime, Drama',txt)

    def test_vip_caption_highlights_title_and_keeps_details_honest(self):
        text=posts.caption('rrr','2022',None,61)
        self.assertIn('VIP CINEMA COLLECTION',text)
        self.assertIn('<b>RRR</b> <b>(2022)</b>',text)
        self.assertIn('Available files:</b> 61 matching file',text)
        self.assertIn('not an official poster',text)
        self.assertNotIn('IMDb rating:',text)
        self.assertIn('&lt;EXAMPLE&gt;',posts.caption('<example>',None,None,0))
        self.assertNotIn('(2022)',posts.caption('rrr',None,None,61))

    def test_title_card_is_valid_jpeg(self):
        img=posts.title_card('Extraordinary Long Example Movie Title', '2026')
        with Image.open(img) as poster:
            self.assertEqual(poster.size,(900,1200));self.assertEqual(poster.format,'JPEG')

    async def test_manual_admin_command_only(self):
        for uid,chat,allowed in ((bot.ADMIN,'private',True),(202,'private',False),(bot.ADMIN,'supergroup',False)):
            u,c,m=self.context(uid,chat,['Example','Film','2026'])
            with patch.object(posts,'create_post',AsyncMock()) as create:
                await bot.admin(u,c)
            if allowed:create.assert_awaited_once();self.assertEqual(create.await_args.args[-1],'Example Film 2026')
            else:create.assert_not_awaited()
            c.bot.send_photo.assert_not_awaited()

    async def test_post_prompt_consumes_admin_next_title(self):
        u,c,m=self.context(bot.ADMIN)
        await bot.admin(u,c)
        self.assertEqual(c.user_data['vip_input']['kind'],'post')
        m.text='Example Film'
        with patch.object(posts,'create_post',AsyncMock()) as create:
            await bot.text_search(u,c)
        create.assert_awaited_once();self.assertNotIn('vip_input',c.user_data)

    async def test_real_metadata_and_stable_get_file_url(self):
        u,c,m=self.context();db=AsyncMock(side_effect=[[(3,)],[]])
        with patch.object(posts,'metadata',AsyncMock(return_value=META)):
            await posts.create_post(m,c,db,'Example Film (2026)')
        kw=m.reply_photo.await_args.kwargs;self.assertEqual(m.reply_photo.await_args.args[0],META['Poster'])
        self.assertIn('7.2/10',kw['caption']);self.assertIn('3 matching file',kw['caption'])
        button=kw['reply_markup'].inline_keyboard[0][0]
        self.assertEqual(button.text,'📥 GET FILE')
        self.assertRegex(button.url,r'\?start=post_[a-f0-9]{24}$')
        token=button.url.split('post_')[-1]
        self.assertEqual(db.await_args.args[1][:2],(token,'Example Film 2026'))
        self.assertIn(button.url,kw['caption']);c.bot.send_photo.assert_not_awaited()

    async def test_unavailable_poster_and_no_indexed_file(self):
        u,c,m=self.context();db=AsyncMock(side_effect=[[(0,)],[]])
        with patch.object(posts,'metadata',AsyncMock(return_value=None)):
            await posts.create_post(m,c,db,'Unknown Movie')
        kw=m.reply_photo.await_args.kwargs
        self.assertIn('not indexed yet',kw['caption']);self.assertIn('not an official poster',kw['caption'])
        self.assertNotIn('IMDb rating:',kw['caption']);self.assertTrue(m.reply_photo.await_args.args[0].read(2)==b'\xff\xd8')

    async def test_failed_remote_poster_falls_back_to_card(self):
        u,c,m=self.context();m.reply_photo.side_effect=[RuntimeError(),NS(message_id=1)]
        db=AsyncMock(side_effect=[[(1,)],[]])
        with patch.object(posts,'metadata',AsyncMock(return_value=META)):
            await posts.create_post(m,c,db,'Example Film 2026')
        self.assertEqual(m.reply_photo.await_count,2);self.assertIn('official poster unavailable',m.reply_photo.await_args.kwargs['caption'])

    async def test_post_deep_link_preserves_private_search_and_strict_matching(self):
        for enabled in (True,False):
            u,c,m=self.context(202,args=['post_'+TOKEN]);m.text='/start'
            db=AsyncMock(side_effect=[[],[('Example Film 2026',)],[(enabled,)]])
            with patch.object(bot,'db_query',db),patch.object(bot,'listing',AsyncMock()) as listing,patch.object(bot,'deliver_file',AsyncMock()) as delivery:
                await bot.start(u,c)
            if enabled:listing.assert_awaited_once();self.assertTrue(listing.await_args.kwargs['strict']);self.assertEqual(listing.await_args.kwargs['name'],'Example Film 2026')
            else:listing.assert_not_awaited();self.assertIn('disabled',m.reply_text.await_args.args[0])
            delivery.assert_not_awaited()

    def test_strict_post_does_not_fuzzy_replace_title(self):
        from unittest.mock import Mock
        q=Mock(side_effect=[[(0,)],[],[(True,)]])
        with patch.object(bot,'sql',q):
            data=bot.search_result_data('all','Missing Title',0,{},True)
        self.assertEqual(data[0],0);self.assertEqual(data[4],'');self.assertEqual(data[5],[])
        self.assertIn("kind IN ('video','document')",q.call_args_list[0].args[0])
        self.assertEqual(q.call_count,3)
