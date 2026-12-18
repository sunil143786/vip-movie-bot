import re
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from PIL import Image
from test_compat import bot
import movie_posts as posts

TOKEN='a'*24
NAMES=["Example.Film.2026.Hindi.720p.WEB-DL.mkv","Example.Film.2026.English.1080p.WEB-DL.mkv","Example.Film.2026.Hindi.480p.mkv"]

class PostTests(unittest.IsolatedAsyncioTestCase):
    def context(self,uid=101,chat='private',args=None):
        m=NS(text='/post',chat=NS(type=chat,id=uid),chat_id=uid,reply_text=AsyncMock(),reply_photo=AsyncMock(return_value=NS(message_id=1)),from_user=NS(is_bot=False))
        u=NS(effective_user=NS(id=uid,first_name='Member'),effective_chat=m.chat,effective_message=m,message=m)
        c=NS(args=args or [],user_data={},bot=NS(username='test_catalogue_bot',send_message=AsyncMock(),send_photo=AsyncMock()))
        return u,c,m

    def test_normalize_year_and_escape_metadata(self):
        self.assertEqual(posts.normalize_title('Example Film [2026]'),('Example Film','2026','Example Film 2026'))
        self.assertEqual(posts.normalize_title('1917'),('1917',None,'1917'))
        txt=posts.caption('Example <Film>','2026',NAMES,3)
        self.assertIn('EXAMPLE &lt;FILM&gt;',txt)
        self.assertIn('Hindi • English',txt)
        self.assertIn('480p • 720p • 1080p',txt)
        self.assertIn('WEB-DL',txt)
        self.assertNotIn('IMDb',txt)

    def test_vip_caption_highlights_title_and_keeps_details_honest(self):
        text=posts.caption('rrr','2022',[],61)
        self.assertIn('VIP CINEMA COLLECTION',text)
        self.assertIn('<b>Title:</b> <b>RRR</b>',text)
        self.assertIn('Year: <b>2022</b>',text)
        self.assertIn('Available files:</b> 61',text)
        self.assertNotIn('details unavailable',text)
        self.assertNotIn('IMDb',text)
        self.assertIn('&lt;EXAMPLE&gt;',posts.caption('<example>',None,[],0))
        self.assertNotIn('2022',posts.caption('rrr',None,[],61))

    def test_season_and_episode_metadata(self):
        text=posts.caption('Example Show Season 4',None,['Example Show S04E01 Hindi 720p.mkv','Example Show S04E02 1080p.mkv'],2)
        self.assertIn('<b>EXAMPLE SHOW</b>',text)
        self.assertIn('Season: <b>4</b>',text)
        self.assertIn('Episode tags: <b>1 • 2</b>',text)
        self.assertIn('Language: <b>Hindi</b>',text)
        self.assertIn('Year: <b>Not specified</b>',text)
        self.assertIn('latest 200 matches',posts.caption('Example',None,NAMES,250))

    def test_year_from_filenames_and_explicit_year_priority(self):
        self.assertIn('Year: <b>2026</b>',posts.caption('Example Film',None,NAMES,3))
        self.assertIn('Years: <b>2024 • 2026</b>',posts.caption('Example',None,NAMES+['Example.2024.1080p.mkv'],4))
        self.assertIn('Year: <b>2025</b>',posts.caption('Example','2025',NAMES,3))

    async def test_inferred_year_on_title_card(self):
        u,c,m=self.context();db=AsyncMock(side_effect=[[(3,)],[(n,) for n in NAMES],[]])
        with patch.object(posts,'title_card',return_value=object()) as card:
            await posts.create_post(m,c,db,'Example Film')
        card.assert_called_once_with('Example Film','2026')

    def test_title_card_is_valid_jpeg(self):
        img=posts.title_card('Extraordinary Long Example Movie Title', '2026')
        with Image.open(img) as poster:
            self.assertEqual(poster.size,(900,1200));self.assertEqual(poster.format,'JPEG')

    async def test_manual_post_available_to_members_and_admins(self):
        for uid,chat,allowed in ((bot.ADMIN,'private',True),(202,'private',True),(bot.ADMIN,'supergroup',False),(202,'supergroup',False)):
            u,c,m=self.context(uid,chat,['Example','Film','2026'])
            with patch.object(posts,'create_post',AsyncMock()) as create,patch.object(bot,'db_query',AsyncMock(return_value=[(True,)])):
                await bot.post_command(u,c)
            if allowed:create.assert_awaited_once();self.assertEqual(create.await_args.args[-1],'Example Film 2026')
            else:create.assert_not_awaited()
            c.bot.send_photo.assert_not_awaited()

    async def test_member_post_respects_disabled_private_search(self):
        u,c,m=self.context(202,args=['Example'])
        with patch.object(posts,'create_post',AsyncMock()) as create,patch.object(bot,'db_query',AsyncMock(return_value=[(False,)])):
            await bot.post_command(u,c)
        create.assert_not_awaited()
        self.assertIn('disabled',m.reply_text.await_args.args[0])

    async def test_post_prompt_consumes_member_next_title(self):
        u,c,m=self.context(202)
        with patch.object(bot,'db_query',AsyncMock(return_value=[(True,)])):
            await bot.post_command(u,c)
            self.assertEqual(c.user_data['vip_input']['kind'],'post')
            m.text='Example Film'
            with patch.object(posts,'create_post',AsyncMock()) as create:
                await bot.text_search(u,c)
            create.assert_awaited_once();self.assertNotIn('vip_input',c.user_data)

    async def test_catalogue_metadata_and_stable_get_file_url(self):
        u,c,m=self.context();db=AsyncMock(side_effect=[[(3,)],[(n,) for n in NAMES],[]])
        await posts.create_post(m,c,db,'Example Film (2026)')
        kw=m.reply_photo.await_args.kwargs
        self.assertEqual(m.reply_photo.await_args.args[0].read(2),b'\xff\xd8')
        self.assertIn('Available files:</b> 3',kw['caption'])
        self.assertIn('Hindi • English',kw['caption'])
        self.assertIn('480p • 720p • 1080p',kw['caption'])
        self.assertIn("kind IN ('video','document')",db.await_args_list[1].args[0])
        self.assertEqual(db.await_args_list[0].args[1],db.await_args_list[1].args[1])
        button=kw['reply_markup'].inline_keyboard[0][0]
        self.assertEqual(button.text,'📥 GET FILE')
        self.assertEqual(kw['reply_markup'].inline_keyboard[1][0].text,'📢 POST TO CHANNEL')
        self.assertRegex(button.url,r'\?start=post_[a-f0-9]{24}$')
        token=button.url.split('post_')[-1]
        self.assertEqual(db.await_args.args[1][:2],(token,'Example Film 2026'))
        self.assertIn(button.url,kw['caption']);c.bot.send_photo.assert_not_awaited()

    async def test_no_indexed_file(self):
        u,c,m=self.context();db=AsyncMock(side_effect=[[(0,)],[]])
        await posts.create_post(m,c,db,'Unknown Movie')
        kw=m.reply_photo.await_args.kwargs
        self.assertIn('No matching files',kw['caption'])
        self.assertNotIn('details unavailable',kw['caption'])
        self.assertNotIn('IMDb',kw['caption']);self.assertTrue(m.reply_photo.await_args.args[0].read(2)==b'\xff\xd8')

    async def test_failed_card_removes_post_key(self):
        u,c,m=self.context();m.reply_photo.side_effect=RuntimeError()
        db=AsyncMock(side_effect=[[(1,)],[(NAMES[0],)],[],[]])
        await posts.create_post(m,c,db,'Example Film 2026')
        self.assertEqual(m.reply_photo.await_count,1)
        self.assertIn('DELETE FROM movie_posts',db.await_args.args[0])
        self.assertIn('Please retry',m.reply_text.await_args.args[0])

    def publish_context(self,uid=None,chat='private'):
        uid=bot.ADMIN if uid is None else uid
        u,c,m=self.context(uid,chat)
        m.message_id=42
        u.callback_query=NS(message=m,data='postpub:'+TOKEN,answer=AsyncMock())
        target=NS(id=-1001234567890,title='Cinema Example',type='channel')
        c.bot.id=123
        m.from_user=NS(id=123,is_bot=True)
        m.photo=[NS(file_id="example")]
        m.reply_markup=posts.buttons(c.bot.username,TOKEN,draft=True)
        c.bot.get_chat=AsyncMock(return_value=target)
        c.bot.get_chat_member=AsyncMock(return_value=NS(status='administrator',can_post_messages=True))
        c.bot.copy_message=AsyncMock(return_value=NS(message_id=75))
        return u,c,m

    async def test_manual_channel_publish_copies_original_with_only_public_button(self):
        u,c,m=self.publish_context(uid=202)
        with patch.object(bot,'db_query',AsyncMock(return_value=[('Example Film',)])):
            await bot.buttons(u,c)
        c.bot.copy_message.assert_not_awaited()
        state=c.user_data['vip_input'];nonce=state['nonce']
        m.text='@ExampleChannel'
        await bot.text_search(u,c)
        c.bot.copy_message.assert_not_awaited()
        self.assertIn('Confirm channel post',m.reply_text.await_args.args[0])
        self.assertEqual(c.user_data['vip_input']['kind'],'post_publish_confirm')
        u.callback_query.data='postconfirm:'+nonce
        await bot.buttons(u,c)
        kw=c.bot.copy_message.await_args.kwargs
        self.assertEqual(kw['chat_id'],-1001234567890)
        self.assertEqual(kw['from_chat_id'],202)
        self.assertEqual(kw['message_id'],42)
        self.assertNotIn('caption',kw) # keep original text and caption entities
        keys=kw['reply_markup'].inline_keyboard
        self.assertEqual(len(keys),1)
        self.assertEqual(keys[0][0].text,'📥 GET FILE')
        self.assertTrue(keys[0][0].url.endswith('post_'+TOKEN))
        self.assertEqual(c.bot.get_chat_member.await_count,4)
        await bot.buttons(u,c)
        c.bot.copy_message.assert_awaited_once()

    async def test_publish_requires_private_draft_and_channel_rights(self):
        for uid,chat in ((202,'supergroup'),(bot.ADMIN,'supergroup')):
            u,c,m=self.publish_context(uid,chat)
            with patch.object(bot,'db_query',AsyncMock()) as db:
                await bot.buttons(u,c)
            db.assert_not_awaited()
            c.bot.copy_message.assert_not_awaited()
        u,c,m=self.publish_context()
        with patch.object(bot,'db_query',AsyncMock(return_value=[('Example',)])):
            await bot.buttons(u,c)
        c.bot.get_chat_member.return_value=NS(status='administrator',can_post_messages=False)
        m.text='-1001234567890'
        await bot.text_search(u,c)
        self.assertIn('Post Messages permission',m.reply_text.await_args.args[0])
        self.assertEqual(c.user_data['vip_input']['kind'],'post_publish')
        c.bot.copy_message.assert_not_awaited()

    async def test_forged_publish_callback_rejected(self):
        u,c,m=self.publish_context(uid=202)
        m.reply_markup=posts.buttons(c.bot.username,TOKEN,draft=False)
        with patch.object(bot,'db_query',AsyncMock(return_value=[('Example',)])):
            await bot.buttons(u,c)
        self.assertNotIn('vip_input',c.user_data)
        c.bot.copy_message.assert_not_awaited()
        self.assertIn('original /post draft',m.reply_text.await_args.args[0])

    async def test_cancel_and_recheck_channel_permission_on_confirmation(self):
        u,c,m=self.publish_context()
        with patch.object(bot,'db_query',AsyncMock(return_value=[('Example',)])):
            await bot.buttons(u,c)
        nonce=c.user_data['vip_input']['nonce']
        m.text='https://t.me/ExampleChannel'
        await bot.text_search(u,c)
        u.callback_query.data='postcancel:'+nonce
        await bot.buttons(u,c)
        self.assertNotIn('vip_input',c.user_data)
        c.bot.copy_message.assert_not_awaited()
        u.callback_query.data='postpub:'+TOKEN
        with patch.object(bot,'db_query',AsyncMock(return_value=[('Example',)])):
            await bot.buttons(u,c)
        nonce=c.user_data['vip_input']['nonce']
        await bot.text_search(u,c)
        c.bot.get_chat_member.side_effect=[NS(status='administrator',can_post_messages=True),NS(status='member')]
        u.callback_query.data='postconfirm:'+nonce
        await bot.buttons(u,c)
        self.assertIn('You must be allowed',m.reply_text.await_args.args[0])
        c.bot.copy_message.assert_not_awaited()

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
