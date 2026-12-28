import ast
import asyncio
import hashlib
import os
import secrets
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import urlparse
import httpx

ROOT=Path(__file__).resolve().parents[1]
def functions(names,env):
    tree=ast.parse((ROOT/"bot.py").read_text())
    nodes=[n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in names]
    exec(compile(ast.Module(body=nodes,type_ignores=[]),"<bot functions>","exec"),env)
    return env

class VerificationSpeedTests(unittest.IsolatedAsyncioTestCase):
    def harness(self,db,client):
        edited=AsyncMock()
        prompt=NS(edit_text=edited)
        message=NS(reply_text=AsyncMock(return_value=prompt))
        update=NS(effective_user=NS(id=12),effective_message=message,effective_chat=NS(type="private"),callback_query=None)
        ctx=NS(bot=NS(username="ExampleBot"),bot_data={"verification_http":client},user_data={})
        env=functions({"verification_access","verification_buttons","verification_link"},{
            "db_query":db,"os":os,"asyncio":asyncio,"time":time,"secrets":secrets,"hashlib":hashlib,"httpx":httpx,"urlparse":urlparse,
            "extras":NS(TRIAL_MINUTES=5),"InlineKeyboardButton":lambda text,**kw: (text,kw),"InlineKeyboardMarkup":lambda keys:keys,
            "deliver_file":AsyncMock()})
        return env,update,ctx,message,edited

    async def test_prompt_is_visible_while_slow_shortener_waits_then_updates_after_db(self):
        waiting=asyncio.Event();release=asyncio.Event()
        response=NS(raise_for_status=lambda:None,json=lambda:{"status":"success","shortenedUrl":"https://softurl.in/example"})
        async def get(*args,**kw):
            waiting.set()
            await release.wait()
            return response
        db=AsyncMock(return_value=[])
        env,u,c,msg,edited=self.harness(db,NS(is_closed=False,get=AsyncMock(side_effect=get)))
        with patch.dict(os.environ,{"SOFTURL_API":"test"}):
            task=asyncio.create_task(env["verification_link"](u,c,42,access_state=(True,12,False,False)))
            await asyncio.wait_for(waiting.wait(),1)
            msg.reply_text.assert_awaited_once()
            self.assertIn("Preparing your verification link",msg.reply_text.await_args.args[0])
            edited.assert_not_awaited()
            db.assert_not_awaited()
            release.set()
            await task
        db.assert_awaited_once()
        self.assertIn("INSERT INTO verification_tokens",db.await_args.args[0])
        self.assertEqual(db.await_args.args[1][-2:],(42,None))
        self.assertEqual(edited.await_args.kwargs["reply_markup"][0][0][1]["url"],"https://softurl.in/example")
        self.assertIn("12 hours",edited.await_args.args[0])

    async def test_failed_shortener_keeps_retry_button_without_token(self):
        db=AsyncMock()
        env,u,c,msg,edited=self.harness(db,NS(is_closed=False,get=AsyncMock(side_effect=TimeoutError())))
        with patch.dict(os.environ,{"SOFTURL_API":"test"}):
            await env["verification_link"](u,c,42,access_state=(True,12,False,False))
        db.assert_not_awaited()
        self.assertIn("Tap Verify Now to retry",edited.await_args.args[0])
        self.assertEqual(edited.await_args.kwargs["reply_markup"][0][0][1]["callback_data"],"verify:42")

    async def test_reuse_checks_exact_user_valid_token(self):
        db=AsyncMock(return_value=[(1,)])
        client=NS(is_closed=False,get=AsyncMock())
        env,u,c,msg,edited=self.harness(db,client)
        c.user_data["_verification_link"]={"target":(42,None),"expiry":int(time.time())+600,"digest":"digest","url":"https://softurl.in/example"}
        with patch.dict(os.environ,{"SOFTURL_API":"test"}):
            await env["verification_link"](u,c,42,access_state=(True,12,False,False))
        client.get.assert_not_awaited()
        self.assertEqual(db.await_args.args[1][:2],("digest",12))
        self.assertEqual(edited.await_args.kwargs["reply_markup"][0][0][1]["url"],"https://softurl.in/example")

    async def test_premium_skips_shortlink_and_prompt(self):
        db=AsyncMock()
        client=NS(is_closed=False,get=AsyncMock())
        env,u,c,msg,edited=self.harness(db,client)
        await env["verification_link"](u,c,42,access_state=(True,12,True,False))
        env["deliver_file"].assert_awaited_once_with(u,c,42)
        client.get.assert_not_awaited()
        msg.reply_text.assert_not_awaited()

    async def test_access_is_one_database_round_trip(self):
        db=AsyncMock(return_value=[(True,12,False,True)])
        env,*_=self.harness(db,None)
        self.assertEqual(await env["verification_access"](12),(True,12,False,True))
        db.assert_awaited_once()
