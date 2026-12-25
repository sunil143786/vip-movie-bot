import asyncio
import os
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from urllib.parse import urlparse

from test_compat import bot
import media_stream as stream
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

ENV={"API_ID":"100","API_HASH":"test-hash","BOT_TOKEN":"never-expose-this","WEBHOOK_URL":"https://example.invalid","WEBHOOK_SECRET":"test-secret"}
TOKEN="a"*43
FILE="authorized-file-id"


class RangeTests(unittest.IsolatedAsyncioTestCase):
    def test_byte_ranges(self):
        for header, expected in [(None,(0,999,False)),("bytes=100-199",(100,199,True)),("bytes=990-",(990,999,True)),("bytes=-10",(990,999,True)),("bytes=0-5000",(0,999,True)),("bytes=-5000",(0,999,True))]:
            self.assertEqual(stream.byte_range(header,1000),expected)
        for header in ["bytes=1000-","bytes=8-3","bytes=-0","bytes=0-5,8-9","bytes=-","items=0-5"]:
            with self.assertRaises(ValueError):
                stream.byte_range(header,1000)

    async def test_cross_chunk_and_tail(self):
        data=b"A"*stream.CHUNK+b"B"*stream.CHUNK+b"tail"
        calls=[]
        async def generate(fid,offset,limit):
            calls.append((fid,offset,limit))
            for index in range(offset,offset+limit):
                yield data[index*stream.CHUNK:(index+1)*stream.CHUNK]
        start=stream.CHUNK-3
        end=len(data)-2
        got=b"".join([part async for part in stream.range_chunks(NS(stream_media=generate),FILE,len(data),start,end)])
        self.assertEqual(got,data[start:end+1])
        self.assertEqual(calls,[(FILE,0,3)])

    async def test_incomplete_transfer_rejected(self):
        async def generate(*args,**kwargs):
            yield b"x"
        with self.assertRaises(IOError):
            _=[part async for part in stream.range_chunks(NS(stream_media=generate),FILE,100,0,99)]

    def test_headers_and_config(self):
        headers=stream.media_headers('a\n"b.mkv',"document",100,2,10,True,True)
        self.assertEqual(headers["Content-Range"],"bytes 2-10/100")
        self.assertEqual(headers["Content-Length"],"9")
        self.assertTrue(headers["Content-Disposition"].startswith("attachment;"))
        self.assertNotIn("\n",headers["Content-Disposition"])
        with patch.dict(os.environ,ENV):
            self.assertTrue(stream.configured())
            with patch.dict(os.environ,{"WEBHOOK_URL":"http://example.invalid"}):
                self.assertFalse(stream.configured())
        self.assertFalse(stream.eligible("image.jpg","photo",100))
        self.assertFalse(stream.eligible("example.mp4","video",None))


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_permalink_or_private_grant_uses_database_mode(self):
        with patch.dict(os.environ,ENV),patch.object(bot,"db_query",AsyncMock(return_value=[("created",)])) as query:
            keys=await bot.browser_buttons(NS(bot_data={"stream_server":True}),202,42,"test.mp4",FILE,"video",100,False,True,10)
            self.assertEqual(len(keys[0]),2)
            urls=[x.url for x in keys[0]]
            self.assertEqual([urlparse(url).path.split("/")[1] for url in urls],["watch","download"])
            token=urlparse(urls[0]).path.split("/")[-1]
            args=query.await_args.args[1]
            self.assertEqual(args[:3],(stream.digest(token),202,42))
            self.assertEqual(args[3],int(time.time())+600)
            self.assertIn("CASE WHEN ss.share_links THEN NULL ELSE %s END",query.await_args.args[0])
            self.assertIn("ss.share_epoch",query.await_args.args[0])
            self.assertEqual(args[4],stream.digest(FILE))
            self.assertNotIn(ENV["BOT_TOKEN"],str(urls))
            self.assertNotIn(token,str(args))

    async def test_admin_share_toggle_is_private_and_revokes_permalinks(self):
        for uid,chat in ((202,"private"),(bot.ADMIN,"group"),(bot.ADMIN,"private")):
            m=NS(chat=NS(type=chat),reply_text=AsyncMock())
            u=NS(effective_user=NS(id=uid),effective_message=m,effective_chat=m.chat,
                 callback_query=NS(data="adm:sharelinks",message=m,answer=AsyncMock()))
            c=NS(user_data={})
            with patch.object(bot,"db_query",AsyncMock(return_value=[(False,)])) as query:
                await bot.buttons(u,c)
            if uid!=bot.ADMIN or chat!="private":
                query.assert_not_awaited()
            else:
                self.assertIn("share_epoch=share_epoch+1",query.await_args.args[0])
                self.assertIn("DELETE FROM stream_grants WHERE expiry IS NULL",query.await_args.args[0])
                self.assertIn("revoked",m.reply_text.await_args.args[0])

    async def test_protection_and_unconfigured_server(self):
        with patch.dict(os.environ,ENV),patch.object(bot,"db_query",AsyncMock()) as query:
            self.assertEqual(await bot.browser_buttons(NS(bot_data={"stream_server":True}),202,42,"test.mp4",FILE,"video",100,True,False,10),[])
            self.assertEqual(await bot.browser_buttons(NS(bot_data={}),202,42,"test.mp4",FILE,"video",100,False,False,10),[])
            query.assert_not_awaited()

    async def test_file_access_gate_precedes_browser_links(self):
        m=NS(reply_text=AsyncMock(),reply_video=AsyncMock(),reply_document=AsyncMock(),reply_photo=AsyncMock())
        u=NS(effective_chat=NS(type="private"),effective_user=NS(id=202),effective_message=m)
        c=NS(bot_data={"stream_server":True})
        with patch.object(bot,"db_query",AsyncMock(return_value=[("test.mp4","",FILE,"video","free",100)])),patch.object(bot,"subscription_ok",AsyncMock(return_value=True)),patch.object(bot,"active",return_value=False),patch.object(bot,"verification_settings",return_value=(True,12)),patch.object(bot,"verified",return_value=False),patch.object(bot,"verification_link",AsyncMock()) as verify,patch.object(bot,"browser_buttons",AsyncMock()) as buttons:
            await bot.deliver_file(u,c,42)
            verify.assert_awaited_once()
            buttons.assert_not_awaited()
            m.reply_video.assert_not_awaited()


class AccessTests(unittest.IsolatedAsyncioTestCase):
    def row(self,**settings):
        values=dict(name="Authorized <video>.mp4",fid=FILE,kind="video",size=20,uid=202,file_hash=stream.digest(FILE),protected=False,maintenance=False,banned=False,verify=True,premium=True,verified=False,fsub=False,shared=False)
        values.update(settings)
        return tuple(values.values())

    async def test_access_expiry_and_revocation(self):
        for changes in (dict(protected=True),dict(maintenance=True),dict(banned=True),dict(premium=False,verified=False),dict(file_hash="changed")):
            svc=stream.StreamService(NS(),AsyncMock(return_value=[self.row(**changes)]),101)
            with self.assertRaises(web.HTTPForbidden):
                await svc.authorize(TOKEN)
        svc=stream.StreamService(NS(),AsyncMock(return_value=[]),101)
        with self.assertRaises(web.HTTPNotFound):
            await svc.authorize(TOKEN)
        with self.assertRaises(web.HTTPNotFound):
            await svc.authorize("short")

    async def test_verified_free_and_force_subscribe(self):
        api=NS(get_chat_member=AsyncMock(return_value=NS(status="left")))
        sql=AsyncMock(side_effect=[[self.row(premium=False,verified=True,fsub=True)],[(1,False)]])
        svc=stream.StreamService(api,sql,101)
        with self.assertRaises(web.HTTPForbidden):
            await svc.authorize(TOKEN)
        sql.side_effect=[[self.row(premium=False,verified=True,fsub=True)],[(1,True)]]
        self.assertEqual((await svc.authorize(TOKEN))[1],FILE)

    async def test_permanent_bearer_grant_no_recipient_verification_or_expiry(self):
        db=AsyncMock(return_value=[self.row(shared=True,premium=False,verified=False,fsub=True)])
        api=NS(get_chat_member=AsyncMock())
        svc=stream.StreamService(api,db,101)
        self.assertEqual((await svc.authorize(TOKEN))[1],FILE)
        api.get_chat_member.assert_not_awaited()
        self.assertIn("g.expiry IS NULL AND ss.share_links AND g.share_epoch=ss.share_epoch",db.await_args.args[0])

    async def test_shared_link_still_revocable(self):
        for change in (dict(protected=True),dict(maintenance=True),dict(banned=True),dict(file_hash="replaced")):
            svc=stream.StreamService(NS(),AsyncMock(return_value=[self.row(shared=True,**change)]),101)
            with self.assertRaises(web.HTTPForbidden):
                await svc.authorize(TOKEN)
        svc=stream.StreamService(NS(),AsyncMock(return_value=[]),101)
        with self.assertRaises(web.HTTPNotFound):
            await svc.authorize(TOKEN)

    async def test_download_retries_saved_reference_on_stale_file(self):
        data=b"0123456789abcdefghij"
        async def generate(fid,offset,limit):
            if fid==FILE:
                raise IOError("stale file reference")
            if fid=="fresh-reference":
                yield data
        async def query(statement,args):
            if statement.startswith("SELECT stream_reference"):
                return [("fresh-reference",202,4,"unique")]
            return [self.row()]
        service=stream.StreamService(NS(),query,101)
        service.get_client=AsyncMock(return_value=NS(stream_media=generate))
        ptb=NS(bot=NS(),update_queue=asyncio.Queue())
        async with TestClient(TestServer(stream.create_web_app(ptb,service,"test-secret"))) as client:
            response=await client.get("/download/"+TOKEN,headers={"Range":"bytes=3-7"})
            self.assertEqual(response.status,206)
            self.assertEqual(await response.read(),data[3:8])
            self.assertTrue(response.headers["Content-Disposition"].startswith("attachment;"))

    async def test_transient_timeout_retries_same_reference(self):
        data=b"0123456789abcdefghij"
        attempts=[]
        async def generate(fid,offset,limit):
            attempts.append(fid)
            if len(attempts)==1:
                await asyncio.sleep(1)
            yield data
        service=stream.StreamService(NS(),AsyncMock(return_value=[]),101)
        with patch.object(stream,"FIRST_CHUNK_TIMEOUT",0.02),patch.object(stream,"RETRY_BACKOFF",0):
            iterator,first=await service.open_range(NS(stream_media=generate),FILE,"video",20,3,7)
            try:
                self.assertEqual(first,data[3:8])
                self.assertEqual(attempts,[FILE,FILE])
            finally:
                await iterator.aclose()

    async def test_first_chunk_budget_and_transmission_limit(self):
        self.assertGreaterEqual(stream.FIRST_CHUNK_TIMEOUT,40)
        self.assertLessEqual(stream.OPEN_RANGE_BUDGET,65)
        from unittest.mock import Mock
        from types import ModuleType
        import sys
        client=NS(start=AsyncMock(),stop=AsyncMock())
        fake=ModuleType("pyrogram")
        fake.Client=Mock(return_value=client)
        service=stream.StreamService(NS(),AsyncMock(),101)
        with patch.dict(sys.modules,{"pyrogram":fake}),patch.dict(os.environ,ENV):
            self.assertIs(await service.get_client(),client)
            self.assertIs(await service.get_client(),client)
            fake.Client.assert_called_once()
            self.assertEqual(fake.Client.call_args.kwargs["max_concurrent_transmissions"],stream.MAX_STREAMS)
        await service.close()

    async def test_real_http_endpoints(self):
        data=b"0123456789abcdefghij"
        async def generate(fid,offset,limit):
            yield data
        service=stream.StreamService(NS(),AsyncMock(return_value=[self.row()]),101)
        service.get_client=AsyncMock(return_value=NS(stream_media=generate))
        ptb=NS(bot=NS(),update_queue=asyncio.Queue())
        async with TestClient(TestServer(stream.create_web_app(ptb,service,"test-secret"))) as client:
            page=await client.get("/watch/"+TOKEN)
            self.assertEqual(page.status,200)
            self.assertIn("&lt;video&gt;",await page.text())
            self.assertEqual(page.headers["Cache-Control"],"private, no-store")
            head=await client.head("/media/"+TOKEN)
            self.assertEqual(head.headers["Content-Length"],"20")
            service.get_client.assert_not_awaited()
            res=await client.get("/media/"+TOKEN,headers={"Range":"bytes=3-7"})
            self.assertEqual(res.status,206)
            self.assertEqual(await res.read(),data[3:8])
            self.assertEqual(res.headers["Content-Range"],"bytes 3-7/20")
            res=await client.get("/download/"+TOKEN)
            self.assertEqual(await res.read(),data)
            self.assertTrue(res.headers["Content-Disposition"].startswith("attachment;"))
            res=await client.get("/media/"+TOKEN,headers={"Range":"bytes=25-"})
            self.assertEqual(res.status,416)
            self.assertEqual(res.headers["Content-Range"],"bytes */20")
            res=await client.post("/telegram",json={"update_id":1})
            self.assertEqual(res.status,403)
            with patch("telegram.Update",NS(de_json=lambda payload,bot:payload)):
                res=await client.post("/telegram",json={"update_id":1},headers={"X-Telegram-Bot-Api-Secret-Token":"test-secret"})
            self.assertEqual(res.status,200)
            self.assertEqual(await ptb.update_queue.get(),{"update_id":1})
            service.sql.return_value=[]
            res=await client.get("/download/"+TOKEN)
            self.assertEqual(res.status,404)
