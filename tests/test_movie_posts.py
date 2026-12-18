import re
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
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

    async def test_inferred_year_in_text_only_post(self):
        u,c,m=self.context();db=AsyncMock(side_effect=[[(3,)],[(n,) for n in NAMES],[]])
        await posts.create_post(m,c,db,'Example Film')
        self.assertIn('Year: <b>2026</b>',m.reply_text.await_args.args[0])
        m.reply_photo.assert_not_awaited()
        self.assertTrue(m.reply_text.await_args.kwargs['disable_web_page_preview'])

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
        kw=m.reply_text.await_args.kwargs
        text=m.reply_text.await_args.args[0]
        m.reply_photo.assert_not_awaited()
        self.assertTrue(kw['disable_web_page_preview'])
        self.assertIn('Available files:</b> 3',text)
        self.assertIn('Hindi • English',text)
        self.assertIn('480p • 720p • 1080p',text)
        self.assertIn("kind IN ('video','document')",db.await_args_list[1].args[0])
        self.assertEqual(db.await_args_list[0].args[1],db.await_args_list[1].args[1])
        button=kw['reply_markup'].inline_keyboard[0][0]
        self.assertEqual(button.text,'📥 GET FILE')
        self.assertEqual(kw['reply_markup'].inline_keyboard[1][0].text,'💎 GET PREMIUM')
        self.assertTrue(kw['reply_markup'].inline_keyboard[1][0].url.endswith('?start=premium'))
        self.assertEqual(kw['reply_markup'].inline_keyboard[2][0].text,'📢 POST TO CHANNEL')
        self.assertRegex(button.url,r'\?start=post_[a-f0-9]{24}$')
        token=button.url.split('post_')[-1]
        self.assertEqual(db.await_args.args[1][:2],(token,'Example Film 2026'))
        self.assertIn(button.url,text);c.bot.send_photo.assert_not_awaited()

    async def test_no_indexed_file(self):
        u,c,m=self.context();db=AsyncMock(side_effect=[[(0,)],[]])
        await posts.create_post(m,c,db,'Unknown Movie')
        text=m.reply_text.await_args.args[0]
        self.assertIn('No matching files',text)
        self.assertNotIn('details unavailable',text)
        self.assertNotIn('IMDb',text);m.reply_photo.assert_not_awaited()

    async def test_failed_text_post_removes_post_key(self):
        u,c,m=self.context();m.reply_text.side_effect=[RuntimeError(),None]
        db=AsyncMock(side_effect=[[(1,)],[(NAMES[0],)],[],[]])
        await posts.create_post(m,c,db,'Example Film 2026')
        self.assertEqual(m.reply_text.await_count,2)
        m.reply_photo.assert_not_awaited()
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
        m.text="💎 VIP CINEMA COLLECTION\n\n🎬 Title: EXAMPLE FILM\n📥 Get File"
        m.entities=(NS(type="bold",offset=0,length=22),)
        m.reply_markup=posts.buttons(c.bot.username,TOKEN,draft=True)
        c.bot.get_chat=AsyncMock(return_value=target)
        c.bot.get_chat_member=AsyncMock(return_value=NS(status='administrator',can_post_messages=True))
        c.bot.send_message=AsyncMock(return_value=NS(message_id=75))
        c.bot.copy_message=AsyncMock(return_value=NS(message_id=75))
        return u,c,m

    async def test_manual_channel_publish_sends_original_text_with_public_buttons(self):
        u,c,m=self.publish_context(uid=202)
        with patch.object(bot,'db_query',AsyncMock(side_effect=[[('Example Film',)],[]])):
            await bot.buttons(u,c)
        c.bot.send_message.assert_not_awaited()
        state=c.user_data['vip_input'];nonce=state['nonce'];original=m.text;entities=m.entities
        m.text='@ExampleChannel'
        with patch.object(bot,'db_query',AsyncMock()) as db:
            await bot.text_search(u,c)
        self.assertIn('INSERT INTO movie_post_channels',db.await_args.args[0])
        self.assertEqual(db.await_args.args[1],(202,-1001234567890,'Cinema Example'))
        c.bot.send_message.assert_not_awaited()
        self.assertIn('Confirm channel post',m.reply_text.await_args.args[0])
        self.assertEqual(c.user_data['vip_input']['kind'],'post_publish_confirm')
        u.callback_query.data='postconfirm:'+nonce
        await bot.buttons(u,c)
        kw=c.bot.send_message.await_args.kwargs
        self.assertEqual(kw['chat_id'],-1001234567890)
        self.assertEqual(kw['text'],original)
        self.assertEqual(kw['entities'],entities)
        self.assertTrue(kw['disable_web_page_preview'])
        self.assertNotIn('photo',kw)
        c.bot.copy_message.assert_not_awaited()
        keys=kw['reply_markup'].inline_keyboard
        self.assertEqual(len(keys),2)
        self.assertEqual(keys[1][0].text,'💎 GET PREMIUM')
        self.assertTrue(keys[1][0].url.endswith('?start=premium'))
        self.assertEqual(keys[0][0].text,'📥 GET FILE')
        self.assertTrue(keys[0][0].url.endswith('post_'+TOKEN))
        self.assertEqual(c.bot.get_chat_member.await_count,4)
        await bot.buttons(u,c)
        c.bot.send_message.assert_awaited_once()

    async def test_publish_requires_private_draft_and_channel_rights(self):
        for uid,chat in ((202,'supergroup'),(bot.ADMIN,'supergroup')):
            u,c,m=self.publish_context(uid,chat)
            with patch.object(bot,'db_query',AsyncMock()) as db:
                await bot.buttons(u,c)
            db.assert_not_awaited()
            c.bot.send_message.assert_not_awaited()
        u,c,m=self.publish_context()
        with patch.object(bot,'db_query',AsyncMock(side_effect=[[('Example',)],[]])):
            await bot.buttons(u,c)
        c.bot.get_chat_member.return_value=NS(status='administrator',can_post_messages=False)
        m.text='-1001234567890'
        await bot.text_search(u,c)
        self.assertIn('Post Messages permission',m.reply_text.await_args.args[0])
        self.assertEqual(c.user_data['vip_input']['kind'],'post_publish')
        c.bot.send_message.assert_not_awaited()

    async def test_forged_publish_callback_rejected(self):
        u,c,m=self.publish_context(uid=202)
        m.reply_markup=posts.buttons(c.bot.username,TOKEN,draft=False)
        with patch.object(bot,'db_query',AsyncMock(side_effect=[[('Example',)],[]])):
            await bot.buttons(u,c)
        self.assertNotIn('vip_input',c.user_data)
        c.bot.send_message.assert_not_awaited()
        self.assertIn('original /post draft',m.reply_text.await_args.args[0])

    async def test_old_photo_draft_requires_recreation(self):
        u,c,m=self.publish_context(uid=202)
        m.text=None
        m.photo=[NS(file_id="old-card")]
        with patch.object(bot,'db_query',AsyncMock(side_effect=[[('Example',)],[]])):
            await bot.buttons(u,c)
        self.assertNotIn('vip_input',c.user_data)
        self.assertIn('create a new text post',m.reply_text.await_args.args[0])
        c.bot.send_message.assert_not_awaited()

    async def test_cancel_and_recheck_channel_permission_on_confirmation(self):
        u,c,m=self.publish_context()
        with patch.object(bot,'db_query',AsyncMock(side_effect=[[('Example',)],[]])):
            await bot.buttons(u,c)
        nonce=c.user_data['vip_input']['nonce']
        original=m.text
        m.text='https://t.me/ExampleChannel'
        with patch.object(bot,'db_query',AsyncMock()):
            await bot.text_search(u,c)
        u.callback_query.data='postcancel:'+nonce
        await bot.buttons(u,c)
        self.assertNotIn('vip_input',c.user_data)
        c.bot.send_message.assert_not_awaited()
        u.callback_query.data='postpub:'+TOKEN
        m.text=original
        with patch.object(bot,'db_query',AsyncMock(side_effect=[[('Example',)],[]])):
            await bot.buttons(u,c)
        nonce=c.user_data['vip_input']['nonce']
        m.text='https://t.me/ExampleChannel'
        with patch.object(bot,'db_query',AsyncMock()):
            await bot.text_search(u,c)
        c.bot.get_chat_member.side_effect=[NS(status='administrator',can_post_messages=True),NS(status='member')]
        u.callback_query.data='postconfirm:'+nonce
        await bot.buttons(u,c)
        self.assertIn('You must be allowed',m.reply_text.await_args.args[0])
        c.bot.send_message.assert_not_awaited()

    async def test_post_deep_link_preserves_private_search_and_strict_matching(self):
        for enabled in (True,False):
            u,c,m=self.context(202,args=['post_'+TOKEN]);m.text='/start'
            db=AsyncMock(side_effect=[[],[('Example Film 2026',)],[(enabled,)]])
            with patch.object(bot,'db_query',db),patch.object(bot,'listing',AsyncMock()) as listing,patch.object(bot,'deliver_file',AsyncMock()) as delivery:
                await bot.start(u,c)
            if enabled:listing.assert_awaited_once();self.assertTrue(listing.await_args.kwargs['strict']);self.assertEqual(listing.await_args.kwargs['name'],'Example Film 2026')
            else:listing.assert_not_awaited();self.assertIn('disabled',m.reply_text.await_args.args[0])
            delivery.assert_not_awaited()

    async def test_premium_deep_link_opens_existing_plan_menu(self):
        u,c,m=self.context(202,args=['premium']);m.text='/start'
        with patch.object(bot,'db_query',AsyncMock(return_value=[])),patch.object(bot,'plans_command',AsyncMock()) as plans:
            await bot.start(u,c)
        plans.assert_awaited_once_with(u,c)
        m.reply_text.assert_not_awaited()

    async def test_saved_channel_is_per_user_and_reused_in_new_context(self):
        stored={}
        async def db(query,args=()):
            if query.startswith('SELECT query FROM movie_posts'):
                return [('Example Film',)]
            if query.startswith('SELECT channel_id,title'):
                return [stored[args[0]]] if args[0] in stored else []
            if query.startswith('INSERT INTO movie_post_channels'):
                stored[args[0]]=args[1:]
                return []
            raise AssertionError(query)
        with patch.object(bot,'db_query',db):
            u,c,m=self.publish_context(202)
            await bot.buttons(u,c)
            self.assertIn('once',m.reply_text.await_args.args[0])
            m.text='@ExampleChannel'
            await bot.text_search(u,c)
            self.assertEqual(stored[202],(-1001234567890,'Cinema Example'))
            c.bot.send_message.assert_not_awaited()
            # Fresh context simulates a later draft, even after restart.
            u,c,m=self.publish_context(202)
            await bot.buttons(u,c)
            self.assertIn('Saved channel',m.reply_text.await_args.args[0])
            self.assertEqual(c.user_data['vip_input']['kind'],'post_publish_confirm')
            c.bot.get_chat.assert_not_awaited()
            u.callback_query.data='postconfirm:'+c.user_data['vip_input']['nonce']
            await bot.buttons(u,c)
            c.bot.send_message.assert_awaited_once()
            self.assertEqual(c.bot.get_chat_member.await_count,2)
            # Another member has no saved channel and cannot use the first member's default.
            u,c,m=self.publish_context(303)
            await bot.buttons(u,c)
            self.assertEqual(c.user_data['vip_input']['kind'],'post_publish')
            self.assertNotIn(303,stored)

    async def test_change_saved_channel_invalidates_old_confirmation(self):
        u,c,m=self.publish_context(202)
        db=AsyncMock(side_effect=[[('Example Film',)],[(-1001234567890,'First Channel')],[]])
        with patch.object(bot,'db_query',db):
            await bot.buttons(u,c)
            old=c.user_data['vip_input']['nonce']
            u.callback_query.data='postchange:'+old
            await bot.buttons(u,c)
            new=c.user_data['vip_input']['nonce']
            self.assertNotEqual(old,new)
            self.assertEqual(c.user_data['vip_input']['kind'],'post_publish')
            c.bot.get_chat.return_value=NS(id=-1009876543210,title='New Channel',type='channel')
            m.text='@NewChannel'
            await bot.text_search(u,c)
            self.assertEqual(db.await_args.args[1],(202,-1009876543210,'New Channel'))
            u.callback_query.data='postconfirm:'+old
            await bot.buttons(u,c)
            c.bot.send_message.assert_not_awaited()
            u.callback_query.data='postconfirm:'+new
            await bot.buttons(u,c)
            self.assertEqual(c.bot.send_message.await_args.kwargs['chat_id'],-1009876543210)

    async def test_revoked_saved_channel_permission_prevents_post(self):
        u,c,m=self.publish_context(202)
        with patch.object(bot,'db_query',AsyncMock(side_effect=[[('Example Film',)],[(-1001234567890,'Cinema Example')]])):
            await bot.buttons(u,c)
        c.bot.get_chat_member.side_effect=[NS(status='administrator',can_post_messages=True),NS(status='member')]
        u.callback_query.data='postconfirm:'+c.user_data['vip_input']['nonce']
        await bot.buttons(u,c)
        c.bot.send_message.assert_not_awaited()
        self.assertIn('You must be allowed',m.reply_text.await_args.args[0])

    def test_saved_channel_schema_is_created_and_backed_up(self):
        from unittest.mock import Mock
        sql=Mock()
        posts.setup(sql)
        self.assertIn('uid BIGINT PRIMARY KEY',sql.call_args.args[0])
        self.assertIn('movie_post_channels',posts.BACKUP_TABLES)

    def test_strict_post_does_not_fuzzy_replace_title(self):
        from unittest.mock import Mock
        q=Mock(side_effect=[[(0,)],[],[(True,)]])
        with patch.object(bot,'sql',q):
            data=bot.search_result_data('all','Missing Title',0,{},True)
        self.assertEqual(data[0],0);self.assertEqual(data[4],'');self.assertEqual(data[5],[])
        self.assertIn("kind IN ('video','document')",q.call_args_list[0].args[0])
        self.assertEqual(q.call_count,3)
