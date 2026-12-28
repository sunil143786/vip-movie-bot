import ast
import asyncio
import json
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

KEY="abc123abc123"
ROOT=Path(__file__).resolve().parents[1]


class SharedGroupSearchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.rows={}
        self.db=AsyncMock(side_effect=self.query)
        self.env={
            "db_query":self.db,"time":time,"json":json,"asyncio":asyncio,
            "group_filter_enabled":Mock(return_value=True),"listing":AsyncMock(),
        }
        names={"remember_search_page","save_search_page","load_group_search_page",
               "search_callback","get_batch_state"}
        tree=ast.parse((ROOT/"bot.py").read_text())
        code=ast.Module(body=[n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in names],type_ignores=[])
        exec(compile(code,"bot.py","exec"),self.env)
        self.state=dict(chat=-100123,created=int(time.time()),mode="all",name="Example",
                        selections={"quality":"all"},page=0,pages=3,ids=[10,11],
                        strict=False,requester={"id":1,"name":"Original"})
        self.first=NS(user_data={})
        self.second=NS(user_data={})

    async def query(self,query,args):
        if query.startswith("INSERT"):
            key,chat,state,expires=args
            self.rows[key]=(chat,json.loads(state),expires)
            return []
        key,now,*chat=args
        row=self.rows.get(key)
        if row and row[2]>now and row[0]<0 and (not chat or row[0]==chat[0]):
            return [(row[0],row[1])]
        return []

    async def save(self,group=True):
        await self.env["save_search_page"](self.first,KEY,self.state,group)

    async def callback(self,ctx,chat):
        message=NS(chat_id=chat,chat=NS(type="supergroup" if chat<0 else "private"),reply_text=AsyncMock())
        update=NS(callback_query=NS(message=message),effective_user=NS(id=2))
        await self.env["search_callback"](update,ctx,f"pg:{KEY}:1")
        return message

    async def test_other_member_can_paginate_after_restart(self):
        await self.save()
        self.assertEqual(self.first.user_data,{})
        await self.callback(self.second,-100123)
        self.env["listing"].assert_awaited_once()
        self.assertEqual(self.env["listing"].await_args.kwargs["page"],1)
        self.assertEqual(self.env["listing"].await_args.kwargs["requester"],self.state["requester"])

    async def test_other_group_cannot_edit(self):
        await self.save()
        msg=await self.callback(self.second,-100456)
        self.env["listing"].assert_not_awaited()
        self.assertIn("expired",msg.reply_text.await_args.args[0])

    async def test_batch_progress_independent(self):
        await self.save()
        load=self.env["get_batch_state"]
        one=await load(self.first,KEY)
        one["batch_cursor"]=1
        one["batch_busy"]=True
        two=await load(self.second,KEY)
        self.assertNotIn("batch_cursor",two)
        self.assertNotIn("batch_busy",two)
        self.assertIs(await load(self.first,KEY),one)
        self.assertNotIn("batch_cursor",self.rows[KEY][1])

    async def test_private_search_not_shared(self):
        self.state["chat"]=123
        await self.save(False)
        self.assertEqual(self.rows,{})
        self.assertIs(await self.env["get_batch_state"](self.first,KEY),self.state)
        self.assertIsNone(await self.env["get_batch_state"](self.second,KEY))

    async def test_expired_or_bad_key(self):
        self.state["created"]-=3601
        await self.save()
        self.assertIsNone(await self.env["get_batch_state"](self.second,KEY))
        self.db.reset_mock()
        self.assertIsNone(await self.env["get_batch_state"](self.second,"invalid"))
        self.db.assert_not_called()
