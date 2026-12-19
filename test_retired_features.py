"""Verify retired feature entry points without a running Telegram or PostgreSQL."""
import ast
import unittest
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock
import group_clone
import developer_studio
import sponsored_ads
import help_catalog


def bot_functions(*names, **namespace):
    tree=ast.parse(Path(__file__).with_name("bot.py").read_text())
    nodes=[node for node in tree.body if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)) and node.name in names]
    assert len(nodes)==len(names)
    exec(compile(ast.Module(body=nodes,type_ignores=[]),"bot.py","exec"),namespace)
    return namespace


class RetirementTests(unittest.IsolatedAsyncioTestCase):
    def test_commands_and_features_hidden(self):
        removed={"clone","clonebot","setcloneprice","clonerelease","delclone","cloneusers","cloneadminrelease",
                 "studio","botsetup","logomaker","aivoice","serviceorder","myservices","serviceorders","servicequote",
                 "servicereject","servicedeliver","servicerefund","advertise","adrequest","myads","sponsors","ads",
                 "adapprove","adreject","adstop","tickets"}
        names={row[0] for _,rows in help_catalog.MEMBER_SECTIONS+help_catalog.ADMIN_SECTIONS for row in rows}
        self.assertFalse(removed & names)
        self.assertIn("support",names)
        self.assertIn("search",names)
        self.assertIn("ticketsadmin",names)
        text=help_catalog.features_text()
        for name in ("Clone Bot","Studio","Logo Maker","Natural AI Voice","Sponsored Ads","Recent & Trending","My Tickets"):
            self.assertNotIn(name,text)

    def test_home_menu_no_retired_entries(self):
        class Button:
            def __init__(self,text,**kwargs):
                self.text=text
                self.callback_data=kwargs.get("callback_data")
        ns=bot_functions("home",InlineKeyboardButton=Button,InlineKeyboardMarkup=lambda rows:rows,
                         vip_features=Obj(tr=lambda lang,en,hi:en))
        rows=ns["home"]("ExampleBot")
        callbacks={b.callback_data for row in rows for b in row}
        self.assertEqual(callbacks,{None,"features","plans","about","advanced","support"})

    async def test_old_checkout_rejected(self):
        db=AsyncMock()
        ns=bot_functions("stars_checkout",group_clone=group_clone,developer_studio=developer_studio,
                         sponsored_ads=sponsored_ads,db_query=db)
        for payload in ("gc:old","studio:12","sponsor:12"):
            q=Obj(invoice_payload=payload,answer=AsyncMock())
            await ns["stars_checkout"](Obj(pre_checkout_query=q),None)
            self.assertFalse(q.answer.await_args.kwargs["ok"])
        db.assert_not_awaited()

    async def test_old_commands_do_not_call_booking(self):
        for fn,module,commands in (
            ("studio_command",developer_studio,["studio","botsetup","logomaker","aivoice","myservices","serviceorder","servicequote"]),
            ("sponsor_command",sponsored_ads,["advertise","sponsors","myads","adrequest","adapprove"]),
            ("group_clone_command",group_clone,["clone","clonebot","setcloneprice"]),
        ):
            ns=bot_functions(fn,"retired_reply",group_clone=group_clone,developer_studio=developer_studio,
                             sponsored_ads=sponsored_ads,db_query=AsyncMock(),is_admin=lambda _:True,ADMIN=1)
            for cmd in commands:
                m=Obj(text="/"+cmd,reply_text=AsyncMock())
                u=Obj(effective_user=Obj(id=1),effective_chat=Obj(id=1,type="private"),effective_message=m)
                await ns[fn](u,Obj(args=[]))
                self.assertIn("removed",m.reply_text.await_args.args[0])
            ns["db_query"].assert_not_awaited()

    async def test_old_clone_link_closed_before_token_read(self):
        from cryptography.fernet import Fernet
        db=AsyncMock()
        factory=group_clone.Factory(db,"https://example.com",Fernet.generate_key(),1)
        try:
            for request in (Obj(method="GET"),Obj(method="POST",post=AsyncMock())):
                response=await factory.connect(request)
                self.assertNotIn('name="token"',response.text)
                self.assertIn("closed",response.text)
            db.assert_not_awaited()
        finally:
            await factory.close()


if __name__=="__main__":
    unittest.main()
