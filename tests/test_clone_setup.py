import os
import unittest
from types import SimpleNamespace as NS
from urllib.parse import urlparse, parse_qs
from unittest.mock import AsyncMock, MagicMock, patch
from test_compat import bot
import clone_setup as clone
import media_stream


class TestCloneSetup(unittest.IsolatedAsyncioTestCase):
    def test_static_deploy_url_never_collects_secrets(self):
        env={"BOT_TOKEN":"PRIVATE_TEST_TOKEN", "DATABASE_URL":"PRIVATE_TEST_DATABASE", "WEBHOOK_SECRET":"PRIVATE_TEST_SECRET", "ADMIN_ID":"321"}
        with patch.dict(os.environ,env):
            url=clone.deploy_url()
        for val in env.values():
            self.assertNotIn(val,url)
        parsed=urlparse(url)
        self.assertEqual(parsed.netloc,"app.koyeb.com")
        args=parse_qs(parsed.query)
        self.assertEqual(args["env[CLONE_MODE]"],["1"])
        self.assertEqual(args["ports"],["8000;http;/"])
        self.assertEqual(args["repository"],["github.com/sunil143786/vip-movie-bot"])
        self.assertNotIn("env[BOT_TOKEN]",args)
        self.assertNotIn("env[DATABASE_URL]",args)

    def fake_connection(self,rows):
        conn=MagicMock()
        cur=conn.cursor.return_value.__enter__.return_value
        cur.fetchone.side_effect=rows
        return conn,cur

    def test_fresh_clone_claims_and_same_id_restarts(self):
        conn,cur=self.fake_connection([None,(False,)])
        clone.claim_database(conn,123,True)
        self.assertIn("pg_advisory_xact_lock",cur.execute.call_args_list[0].args[0])
        self.assertEqual(cur.execute.call_args.args[1],(123,))
        conn,cur=self.fake_connection([(123,)])
        clone.claim_database(conn,123,True)
        self.assertFalse(any("INSERT INTO" in call.args[0] for call in cur.execute.call_args_list))

    def test_legacy_database_cannot_be_claimed_by_clone(self):
        conn,cur=self.fake_connection([None,(True,)])
        with self.assertRaises(clone.CloneConfigError):
            clone.claim_database(conn,789,True)
        self.assertFalse(any("INSERT INTO" in call.args[0] for call in cur.execute.call_args_list))
        # Existing original installation can bind its own existing database.
        conn,cur=self.fake_connection([None])
        clone.claim_database(conn,123,False)
        self.assertEqual(cur.execute.call_args.args[1],(123,))

    def test_already_bound_other_bot_fails_even_without_clone_flag(self):
        for flag in (False,True):
            conn,cur=self.fake_connection([(123,)])
            with self.assertRaises(clone.CloneConfigError):
                clone.claim_database(conn,789,flag)
            self.assertFalse(any("INSERT INTO" in call.args[0] for call in cur.execute.call_args_list))

    def test_rotated_token_keeps_identity(self):
        self.assertEqual(clone.token_bot_id("123:abc"),clone.token_bot_id("123:xyz"))
        with self.assertRaisesRegex(clone.CloneConfigError,"BOT_TOKEN") as err:
            clone.token_bot_id("example-secret")
        self.assertNotIn("example-secret",str(err.exception))

    def test_clone_domain_fallback_and_wrong_app_guard(self):
        with patch.dict(os.environ,{"CLONE_MODE":"1","WEBHOOK_URL":"","KOYEB_PUBLIC_DOMAIN":"new-bot.koyeb.app"}):
            self.assertEqual(media_stream.browser_base(),"https://new-bot.koyeb.app")
            self.assertEqual(clone.clone_webhook_url(media_stream.browser_base(),"new-bot.koyeb.app","new_secret"),"https://new-bot.koyeb.app/telegram")
        with patch.dict(os.environ,{"CLONE_MODE":"0","WEBHOOK_URL":"","KOYEB_PUBLIC_DOMAIN":"another.koyeb.app"}):
            self.assertIsNone(media_stream.browser_base())
        with self.assertRaises(clone.CloneConfigError):
            clone.clone_webhook_url("https://old-bot.koyeb.app","new-bot.koyeb.app","new_secret")
        with self.assertRaises(clone.CloneConfigError):
            clone.clone_webhook_url("https://new-bot.koyeb.app","new-bot.koyeb.app","")

    async def test_existing_webhook_never_overwritten(self):
        expected="https://clone.koyeb.app/telegram"
        api=NS(get_webhook_info=AsyncMock(return_value=NS(url="https://original.koyeb.app/telegram")),set_webhook=AsyncMock())
        with self.assertRaises(clone.CloneConfigError):
            await clone.check_webhook(api,expected)
        api.set_webhook.assert_not_awaited()
        for url in ("",expected):
            api.get_webhook_info.return_value=NS(url=url)
            await clone.check_webhook(api,expected)
        api.set_webhook.assert_not_awaited()

    async def test_clone_admin_menu_only(self):
        for uid,chat_type,allowed in ((bot.ADMIN,"private",True),(202,"private",False),(bot.ADMIN,"group",False)):
            m=NS(chat=NS(type=chat_type),reply_text=AsyncMock())
            q=NS(data="adm:clone",message=m,answer=AsyncMock())
            u=NS(callback_query=q,effective_user=NS(id=uid))
            await bot.buttons(u,NS(user_data={},bot_data={}))
            if allowed:
                self.assertIn("Do not send its token here",m.reply_text.await_args.args[0])
                self.assertEqual(m.reply_text.await_args.kwargs["parse_mode"],"HTML")
                markup=m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard
                self.assertEqual(markup[1][0].url,clone.deploy_url())
                self.assertEqual(markup[2][0].callback_data,"adm:cloneopts")
            else:
                m.reply_text.assert_not_awaited()

    async def test_admin_clone_command_private(self):
        for uid,chat_type,allowed in ((bot.ADMIN,"private",True),(202,"private",False),(bot.ADMIN,"group",False)):
            m=NS(chat=NS(type=chat_type),reply_text=AsyncMock(),text="/clone")
            u=NS(effective_user=NS(id=uid),effective_message=m)
            await bot.admin(u,NS(args=[]))
            if allowed: m.reply_text.assert_awaited_once()
            else: m.reply_text.assert_not_awaited()


    def test_guide_is_readable_static_html_with_safe_examples(self):
        from html.parser import HTMLParser
        class CheckHTML(HTMLParser):
            def __init__(self):
                super().__init__()
                self.stack=[]
            def handle_starttag(self, tag, attrs):
                self_outer.assertIn(tag, {"b","i","code"})
                self_outer.assertFalse(attrs)
                self.stack.append(tag)
            def handle_endtag(self, tag):
                self_outer.assertEqual(self.stack.pop(),tag)
        self_outer=self
        for guide in (clone.SETUP_TEXT,clone.OPTIONAL_TEXT):
            self.assertLess(len(guide.encode("utf-16-le"))//2,4096)
            parser=CheckHTML()
            parser.feed(guide)
            self.assertFalse(parser.stack)
        for name in ("BOT_TOKEN","DATABASE_URL","ADMIN_ID","WEBHOOK_SECRET","WEBHOOK_URL","CLONE_MODE","PORT"):
            self.assertIn(f"<b>{name}</b>",clone.SETUP_TEXT)
        for n in range(1,7):
            self.assertIn(f"STEP {n}",clone.SETUP_TEXT)
        for name in ("INDEX_CHANNEL_ID","AUTH_CHANNEL","API_ID","API_HASH","SOFTURL_API","OPENAI_API_KEY","WELCOME_PHOTO_ID"):
            self.assertIn(f"<b>{name}</b>",clone.OPTIONAL_TEXT)
        self.assertIn("YOUR_NEW_BOT_TOKEN",clone.SETUP_TEXT)
        self.assertIn("YOUR_NEW_DATABASE_URL",clone.SETUP_TEXT)

    async def test_optional_examples_private_admin_only(self):
        for uid,chat_type,allowed in ((bot.ADMIN,"private",True),(202,"private",False),(bot.ADMIN,"group",False)):
            m=NS(chat=NS(type=chat_type),reply_text=AsyncMock())
            q=NS(data="adm:cloneopts",message=m,answer=AsyncMock())
            await bot.buttons(NS(callback_query=q,effective_user=NS(id=uid)),NS(user_data={},bot_data={}))
            if allowed:
                m.reply_text.assert_awaited_once()
                self.assertEqual(m.reply_text.await_args.args[0],clone.OPTIONAL_TEXT)
                self.assertEqual(m.reply_text.await_args.kwargs["parse_mode"],"HTML")
                self.assertEqual(m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data,"adm:clone")
            else:
                m.reply_text.assert_not_awaited()


class TestAssignedClone(unittest.IsolatedAsyncioTestCase):
    def update(self, uid, command, args=(), chat_type="private"):
        m=NS(chat=NS(type=chat_type,id=uid),text=command,reply_text=AsyncMock())
        u=NS(effective_user=NS(id=uid),effective_chat=m.chat,effective_message=m)
        c=NS(args=list(args),user_data={},bot_data={},bot=NS(username="MainBot",send_message=AsyncMock()))
        return u,c,m

    def test_delegate_never_admin_on_main(self):
        with patch.dict(os.environ,{"CLONE_MODE":"0","CLONE_ADMIN_ID":"202"}):
            self.assertEqual(bot.admin_ids(),(bot.ADMIN,))
            self.assertFalse(bot.is_admin(202))
        with patch.dict(os.environ,{"CLONE_MODE":"1","CLONE_ADMIN_ID":"202"}):
            self.assertTrue(bot.is_admin(bot.ADMIN))
            self.assertTrue(bot.is_admin(202))
            self.assertFalse(bot.is_admin(203))
        with patch.dict(os.environ,{"CLONE_MODE":"1","CLONE_ADMIN_ID":"not-an-id"}):
            with self.assertRaises(clone.CloneConfigError):
                bot.admin_ids()

    async def test_assignment_link_has_only_public_configuration(self):
        u,c,m=self.update(bot.ADMIN,"/clone",["202"])
        with patch.dict(os.environ,{"CLONE_MODE":"0","BOT_TOKEN":"secret_token","DATABASE_URL":"secret_db"}), patch.object(bot,"db_query",AsyncMock(side_effect=[[(1,)],[(44,)]])) as db:
            await bot.admin(u,c)
        self.assertEqual(db.await_count,2)
        markup=m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard
        url=markup[1][0].url
        args=parse_qs(urlparse(url).query)
        self.assertEqual(args["env[ADMIN_ID]"],[str(bot.ADMIN)])
        self.assertEqual(args["env[CLONE_ADMIN_ID]"],["202"])
        self.assertRegex(args["name"][0],r"^vip-clone-[0-9a-f]{12}$")
        self.assertNotIn("secret_token",url)
        self.assertNotIn("secret_db",url)
        self.assertIn("/giveclone 202",m.reply_text.await_args.args[0])

    async def test_delegate_can_open_admin_panel_not_create_clone_or_backup(self):
        with patch.dict(os.environ,{"CLONE_MODE":"1","CLONE_ADMIN_ID":"202"}):
            for cmd in ("/clone","/giveclone"):
                u,c,m=self.update(202,cmd,["303"])
                with patch.object(bot,"db_query",AsyncMock()) as db:
                    await bot.admin(u,c)
                    db.assert_not_awaited()
                    m.reply_text.assert_not_awaited()
            u,c,m=self.update(202,"/backup")
            with patch.object(bot,"backup_data",AsyncMock()) as backup:
                await bot.backup_command(u,c)
                backup.assert_not_awaited()
            u,c,m=self.update(202,"/admin")
            with patch.object(bot,"db_query",AsyncMock(return_value=[(0,0,0,0,False,False,True,True,False,True,True,True)])):
                await bot.admin(u,c)
            buttons=[getattr(b,"callback_data",None) for row in m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard for b in row]
            self.assertIn("adm:dashboard",buttons)
            self.assertNotIn("adm:clone",buttons)
            for action in ("adm:clone","adm:cloneopts","adm:cloneassign","adm:give:44:examplebot"):
                u,c,m=self.update(202,"/admin")
                u.callback_query=NS(data=action,message=m,answer=AsyncMock())
                with patch.object(bot,"db_query",AsyncMock()) as db:
                    await bot.buttons(u,c)
                    db.assert_not_awaited()
                    c.bot.send_message.assert_not_awaited()

    async def test_handoff_confirmation_and_duplicate_claim(self):
        u,c,m=self.update(bot.ADMIN,"/giveclone",["202","@ExampleCloneBot"])
        with patch.object(bot,"db_query",AsyncMock(return_value=[(44,)])):
            await bot.admin(u,c)
        c.bot.send_message.assert_not_awaited()
        action=m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data
        self.assertLessEqual(len(action.encode()),64)
        u.callback_query=NS(data=action,message=m,answer=AsyncMock())
        with patch.object(bot,"db_query",AsyncMock(side_effect=[[(202,)],[]])):
            await bot.buttons(u,c)
            await bot.buttons(u,c)
        c.bot.send_message.assert_awaited_once()
        self.assertEqual(c.bot.send_message.await_args.args[0],202)
        link=c.bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard[0][0].url
        self.assertEqual(link,"https://t.me/exampleclonebot")

    async def test_failed_handoff_can_retry(self):
        u,c,m=self.update(bot.ADMIN,"/giveclone")
        c.bot.send_message.side_effect=RuntimeError("offline")
        with patch.object(bot,"db_query",AsyncMock(side_effect=[[(202,)],[]])) as db:
            await bot.deliver_clone(m,c,"give:44:examplebot")
        self.assertIn("SET bot_username=NULL,shared_at=NULL",db.await_args.args[0])
        self.assertIn("retry",m.reply_text.await_args.args[0])

    def test_delegate_menu_omits_owner_controls(self):
        import help_catalog
        names=dict(help_catalog.owner_command_menu(False))
        self.assertIn("admin",names)
        self.assertNotIn("clone",names)
        self.assertNotIn("giveclone",names)
        self.assertNotIn("backup",names)

    async def test_assign_example_owner_only_and_complete(self):
        for uid,chat_type,allowed in ((bot.ADMIN,"private",True),(202,"private",False),(bot.ADMIN,"group",False)):
            u,c,m=self.update(uid,"/clone",chat_type=chat_type)
            u.callback_query=NS(data="adm:cloneassign",message=m,answer=AsyncMock())
            await bot.buttons(u,c)
            if not allowed:
                m.reply_text.assert_not_awaited()
                continue
            guide=m.reply_text.await_args.args[0]
            self.assertEqual(guide,clone.ASSIGN_EXAMPLE)
            self.assertEqual(m.reply_text.await_args.kwargs["parse_mode"],"HTML")
            for expected in ("/myid","/clone 123456789","/giveclone 123456789 @MyNewCloneBot","CLONE_ADMIN_ID","Healthy","/admin","Send Clone Link"):
                self.assertIn(expected,guide)
            self.assertLess(len(guide.encode("utf-16-le"))//2,4096)
            c.bot.send_message.assert_not_awaited()
