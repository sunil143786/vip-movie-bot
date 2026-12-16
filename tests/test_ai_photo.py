import base64
import io
import json
import os
import types
import unittest
from unittest.mock import AsyncMock,patch

import httpx
from PIL import Image

from test_compat import bot
import ai_photo

NS=types.SimpleNamespace


def jpeg():
    image=Image.new("RGB",(32,40),(123,99,77))
    out=io.BytesIO()
    image.save(out,format="JPEG")
    return out.getvalue()


def safety(flagged=False,score=0):
    return {"results":[{"flagged":flagged,"categories":{"sexual":flagged,"sexual/minors":False},
                        "category_scores":{"sexual":score,"sexual/minors":0}}]}


class TestSafePhotoEngine(unittest.IsolatedAsyncioTestCase):
    async def test_safe_preset_only_with_input_and_output_moderation(self):
        raw=jpeg();calls=[]
        def handler(request):
            calls.append(request.url.path)
            if request.url.path=="/v1/moderations":
                payload=json.loads(request.content)
                self.assertEqual(payload["model"],"omni-moderation-latest")
                self.assertTrue(payload["input"][0]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
                return httpx.Response(200,json=safety())
            self.assertEqual(request.url.path,"/v1/images/edits")
            body=request.content.decode("utf-8","replace")
            self.assertIn("gpt-image-2.5-flare",body)
            self.assertIn("Never undress a person",body)
            self.assertIn("long-sleeved smart-casual",body)
            self.assertIn('name="image[]"',body)
            return httpx.Response(200,json={"data":[{"b64_json":base64.b64encode(raw).decode()}]})
        reserve=AsyncMock(return_value=True)
        client=httpx.AsyncClient
        with patch.object(ai_photo.httpx,"AsyncClient",side_effect=lambda **kwargs:client(transport=httpx.MockTransport(handler),**kwargs)):
            output=await ai_photo.edit_photo(raw,"outfit","test-placeholder",reserve)
        self.assertEqual(calls,["/v1/moderations","/v1/images/edits","/v1/moderations"])
        reserve.assert_awaited_once()
        self.assertTrue(output.startswith(b"\xff\xd8"))

    async def test_unknown_preset_rejected_without_api_call(self):
        reserve=AsyncMock()
        with patch.object(ai_photo.httpx,"AsyncClient") as client:
            with self.assertRaises(ai_photo.PhotoError):
                await ai_photo.edit_photo(jpeg(),"arbitrary_prompt","test-placeholder",reserve)
        client.assert_not_called()
        reserve.assert_not_awaited()

    async def test_input_flagged_or_sexual_score_never_generates(self):
        calls=[]
        def handler(request):
            calls.append(request.url.path)
            return httpx.Response(200,json=safety(False,0.8))
        client=httpx.AsyncClient
        reserve=AsyncMock(return_value=True)
        with patch.object(ai_photo.httpx,"AsyncClient",side_effect=lambda **kwargs:client(transport=httpx.MockTransport(handler),**kwargs)):
            with self.assertRaises(ai_photo.PhotoBlocked):
                await ai_photo.edit_photo(jpeg(),"outfit","test-placeholder",reserve)
        self.assertEqual(calls,["/v1/moderations"])
        reserve.assert_not_awaited()

    async def test_output_flagged_not_delivered(self):
        raw=jpeg();responses=iter([safety(),{"data":[{"b64_json":base64.b64encode(raw).decode()}]},safety(True)])
        client=httpx.AsyncClient
        reserve=AsyncMock(return_value=True)
        with patch.object(ai_photo.httpx,"AsyncClient",side_effect=lambda **kwargs:client(transport=httpx.MockTransport(lambda r:httpx.Response(200,json=next(responses))),**kwargs)):
            with self.assertRaises(ai_photo.PhotoBlocked):
                await ai_photo.edit_photo(raw,"enhance","test-placeholder",reserve)
        reserve.assert_awaited_once()

    async def test_quota_rejection_prevents_paid_image_request(self):
        calls=[]
        client=httpx.AsyncClient
        reserve=AsyncMock(return_value=False)
        def handler(request):
            calls.append(request.url.path)
            return httpx.Response(200,json=safety())
        with patch.object(ai_photo.httpx,"AsyncClient",side_effect=lambda **kwargs:client(transport=httpx.MockTransport(handler),**kwargs)):
            with self.assertRaises(ai_photo.PhotoQuota):
                await ai_photo.edit_photo(jpeg(),"studio","test-placeholder",reserve)
        self.assertEqual(calls,["/v1/moderations"])


class TestPremiumPhotoWorkflow(unittest.IsolatedAsyncioTestCase):
    def context(self,uid=None):
        m=NS(reply_text=AsyncMock(),reply_photo=AsyncMock(),photo=[NS(file_id="valid-photo",file_size=100)],caption=None,forward_origin=None,has_protected_content=False)
        u=NS(effective_user=NS(id=uid if uid is not None else bot.ADMIN+10),effective_chat=NS(type="private"),effective_message=m)
        c=NS(args=[],user_data={},bot=NS(get_file=AsyncMock(return_value=NS(file_size=100,download_as_bytearray=AsyncMock(return_value=jpeg())))))
        return u,c,m

    async def test_all_three_tools_require_premium_even_for_admin(self):
        u,c,m=self.context(bot.ADMIN)
        with patch.dict(os.environ,{"OPENAI_API_KEY":"test-placeholder"}),patch.object(bot,"active",return_value=False),patch.object(bot,"synthesize_voice") as synth:
            c.args=["Test"]
            await bot.font_command(u,c)
            await bot.voice_command(u,c)
            await bot.ai_photo_begin(u,c)
        self.assertEqual(m.reply_text.await_count,3)
        synth.assert_not_called()
        self.assertNotIn("ai_photo",c.user_data)
        for call in m.reply_text.await_args_list:
            self.assertIn("only to active Premium",call.args[0])
            self.assertEqual(call.kwargs["reply_markup"].inline_keyboard[0][0].callback_data,"plans")

    async def test_photo_workflow_requires_consent_and_rejects_replay(self):
        u,c,m=self.context()
        with patch.dict(os.environ,{"OPENAI_API_KEY":"test-placeholder"}),patch.object(bot,"active",return_value=True),patch.object(bot,"edit_photo",AsyncMock(return_value=jpeg())) as edit:
            await bot.ai_photo_begin(u,c)
            await bot.upload(u,c)
            nonce=c.user_data["ai_photo"]["nonce"]
            await bot.ai_photo_callback(u,c,f"aiphoto:pick:{nonce}:outfit")
            self.assertIn("sent to OpenAI",m.reply_text.await_args.args[0])
            c.bot.get_file.assert_not_awaited()
            edit.assert_not_awaited()
            await bot.ai_photo_callback(u,c,f"aiphoto:confirm:{nonce}:outfit")
            m.reply_photo.assert_awaited_once()
            self.assertEqual(m.reply_photo.await_args.kwargs["photo"].getvalue(),jpeg())
            self.assertNotIn("ai_photo",c.user_data)
            await bot.ai_photo_callback(u,c,f"aiphoto:confirm:{nonce}:outfit")
            edit.assert_awaited_once()
        self.assertEqual(edit.await_args.args[1],"outfit")

    async def test_revoked_premium_between_select_and_confirm(self):
        u,c,m=self.context()
        with patch.dict(os.environ,{"OPENAI_API_KEY":"test-placeholder"}),patch.object(bot,"active",return_value=True):
            await bot.ai_photo_begin(u,c)
            await bot.upload(u,c)
            nonce=c.user_data["ai_photo"]["nonce"]
            await bot.ai_photo_callback(u,c,f"aiphoto:pick:{nonce}:outfit")
        with patch.object(bot,"active",return_value=False),patch.object(bot,"edit_photo",AsyncMock()) as edit:
            await bot.ai_photo_callback(u,c,f"aiphoto:confirm:{nonce}:outfit")
        edit.assert_not_awaited()
        self.assertNotIn("ai_photo",c.user_data)
        self.assertIn("only to active Premium",m.reply_text.await_args.args[0])

    async def test_admin_qr_upload_not_intercepted(self):
        u,c,m=self.context(bot.ADMIN)
        with patch.dict(os.environ,{"OPENAI_API_KEY":"test-placeholder"}),patch.object(bot,"active",return_value=True):
            await bot.ai_photo_begin(u,c)
            m.caption="/paymentqr"
            await bot.upload(u,c)
        self.assertIn("BHARATPE_QR_FILE_ID",m.reply_text.await_args.args[0])

    async def test_daily_quota_is_one_atomic_database_operation(self):
        with patch.object(bot,"sql",return_value=[(1,)]) as query:
            self.assertTrue(await bot.reserve_photo_edit(123))
        statement,args=query.call_args.args
        self.assertIn("ON CONFLICT(day) DO UPDATE",statement)
        self.assertIn("ai_photo_usage.total<%s",statement)
        self.assertEqual(args[-3:],(10,"123",2))
        query.assert_called_once()
