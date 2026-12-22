import ast
import os
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import httpx
import koyeb_deploy as deploy

SERVICE = "12345678-1234-1234-1234-123456789abc"
TOKEN = "test-token-not-a-real-secret"
OWNER = 101


def update(uid=OWNER, kind="private", cid=None, data=None):
    message = NS(reply_text=AsyncMock())
    return NS(effective_user=NS(id=uid), effective_chat=NS(type=kind, id=uid if cid is None else cid),
              effective_message=message, callback_query=NS(data=data, edit_message_text=AsyncMock()))


class TestGate(unittest.TestCase):
    def test_only_primary_owner_in_private_main_bot(self):
        self.assertTrue(deploy.owner_private(update(), OWNER, False))
        self.assertFalse(deploy.owner_private(update(222), OWNER, False))
        self.assertFalse(deploy.owner_private(update(kind="group"), OWNER, False))
        self.assertFalse(deploy.owner_private(update(cid=222), OWNER, False))
        self.assertFalse(deploy.owner_private(update(), OWNER, True))
        self.assertFalse(deploy.owner_private(NS(effective_user=None,effective_chat=None), OWNER, False))

    def test_expiry_replay_cancel_and_replacement(self):
        data = {}
        nonce = deploy.issue(data, now=100)
        self.assertIsNone(deploy.consume(data, "kdeploy:go:wrong", now=101))
        self.assertIsNone(deploy.consume(data, f"kdeploy:other:{nonce}", now=101))
        self.assertEqual(deploy.consume(data, f"kdeploy:cancel:{nonce}", now=101), "cancel")
        self.assertIsNone(deploy.consume(data, f"kdeploy:go:{nonce}", now=101))
        nonce = deploy.issue(data, now=100)
        self.assertIsNone(deploy.consume(data, f"kdeploy:go:{nonce}", now=160))
        nonce = deploy.issue(data, now=170)
        newer = deploy.issue(data, now=171)
        self.assertIsNone(deploy.consume(data, f"kdeploy:go:{nonce}", now=172))
        self.assertEqual(deploy.consume(data, f"kdeploy:go:{newer}", now=172), "go")
        self.assertIsNone(deploy.consume(data, f"kdeploy:go:{newer}", now=172))

    def test_cooldown(self):
        data = {}
        self.assertTrue(deploy.reserve(data, now=100))
        self.assertFalse(deploy.reserve(data, now=101))
        self.assertEqual(deploy.remaining(data, now=101), 299)
        self.assertTrue(deploy.reserve(data, now=400))

    def test_config(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(deploy.config())
        with patch.dict(os.environ, {"KOYEB_API_TOKEN": TOKEN, "KOYEB_SERVICE_ID": SERVICE}, clear=True):
            self.assertEqual(deploy.config(), (TOKEN, SERVICE))
            os.environ["KOYEB_SERVICE_ID"] = "other-service/../../apps"
            self.assertIsNone(deploy.config())
            os.environ["KOYEB_SERVICE_ID"] = SERVICE
            os.environ["KOYEB_API_TOKEN"] = "a\nb"
            self.assertIsNone(deploy.config())


class TestRequest(unittest.IsolatedAsyncioTestCase):
    async def test_fixed_api_contract(self):
        def respond(request):
            self.assertEqual(str(request.url), deploy.API_BASE + SERVICE + "/redeploy")
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.headers["authorization"], "Bearer " + TOKEN)
            self.assertEqual(request.content, b'{"skip_build":false}')
            return httpx.Response(200, json={"deployment": {"status": "PENDING"}})
        self.assertEqual(await deploy.trigger((TOKEN, SERVICE), transport=httpx.MockTransport(respond)),
                         ("accepted", 200))

    async def test_errors_safe_and_redirect_not_followed(self):
        for code, result in [(401, "rejected"), (403, "rejected"), (409, "rejected"),
                             (429, "rejected"), (500, "uncertain"), (302, "rejected")]:
            calls = []
            def respond(request):
                calls.append(request)
                return httpx.Response(code, text="sensitive response", headers={"Location": "https://other.invalid"})
            self.assertEqual(await deploy.trigger((TOKEN, SERVICE), transport=httpx.MockTransport(respond)),
                             (result, code))
            self.assertEqual(len(calls), 1)
        def timeout(request):
            raise httpx.ReadTimeout("private details", request=request)
        self.assertEqual(await deploy.trigger((TOKEN, SERVICE), transport=httpx.MockTransport(timeout)),
                         ("uncertain", None))


class TestHandlers(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # Extract just the actual handlers, without starting Telegram or PostgreSQL.
        source = (Path(__file__).resolve().parents[1] / "bot.py").read_text()
        tree = ast.parse(source)
        module = ast.Module(body=[node for node in tree.body if isinstance(node, ast.AsyncFunctionDef)
                                  and node.name in {"redeploy_command", "redeploy_callback"}], type_ignores=[])
        self.scope = dict(ADMIN=OWNER, koyeb_deploy=deploy,
                          clone_setup=NS(clone_mode=lambda: False),
                          InlineKeyboardButton=lambda text,callback_data: NS(text=text,callback_data=callback_data),
                          InlineKeyboardMarkup=lambda rows: rows)
        exec(compile(module,"bot.py","exec"), self.scope)
        self.c = NS(args=[], user_data={}, bot_data={})

    async def test_actual_handlers(self):
        with patch.object(deploy, "config", return_value=(TOKEN,SERVICE)), \
             patch.object(deploy, "trigger", new_callable=AsyncMock, return_value=("accepted",200)) as trigger:
            cmd=self.scope["redeploy_command"]
            cb=self.scope["redeploy_callback"]
            unauthorized=update(uid=222)
            await cmd(unauthorized,self.c)
            unauthorized.effective_message.reply_text.assert_not_called()
            owner=update()
            await cmd(owner,self.c)
            rows=owner.effective_message.reply_text.call_args.kwargs["reply_markup"]
            confirm=rows[0][0].callback_data
            await cb(update(uid=222,data=confirm),self.c)
            trigger.assert_not_called()
            await cb(update(data=rows[1][0].callback_data),self.c)
            trigger.assert_not_called()
            await cmd(owner,self.c)
            confirm=owner.effective_message.reply_text.call_args.kwargs["reply_markup"][0][0].callback_data
            request=update(data=confirm)
            await cb(request,self.c)
            trigger.assert_awaited_once_with((TOKEN,SERVICE))
            self.assertIn("accepted",request.callback_query.edit_message_text.call_args.args[0])
            await cb(update(data=confirm),self.c)
            self.assertEqual(trigger.await_count,1)
            await cmd(owner,self.c)
            self.assertIn("Wait",owner.effective_message.reply_text.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
