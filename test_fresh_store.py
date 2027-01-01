import ast
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from fresh_store import Store, spelling_candidates
from mongo_catalog import file_id

def row(uid,access="free"):
    return ("Original sample","caption","telegram-id","video",access,uid,123,None)

class UpdateOne:
    def __init__(self,query,update,upsert):
        self.query,self.update,self.upsert=query,update,upsert

class FreshTests(unittest.TestCase):
    def setUp(self):
        self.s=Store.__new__(Store)
        self.s.files=Mock()
        self.s.state=Mock()
        self.s.members=Mock()
        self.s.deletes=Mock()
    def test_dedupe(self):
        self.s.files.bulk_write.return_value=SimpleNamespace(acknowledged=True,upserted_ids={0:file_id("a")})
        with patch.dict(sys.modules,{"pymongo":SimpleNamespace(UpdateOne=UpdateOne)}):
            self.assertEqual(self.s.write([row("a"),row("a")],-1001),[file_id("a")])
            ops=self.s.files.bulk_write.call_args.args[0]
            self.assertEqual(len(ops),1)
            self.assertEqual(ops[0].update["$setOnInsert"]["source_channel"],-1001)
    def test_bad_access(self):
        with patch.dict(sys.modules,{"pymongo":SimpleNamespace(UpdateOne=UpdateOne)}):
            with self.assertRaises(ValueError):self.s.write([row("a","other")])
            self.s.files.bulk_write.assert_not_called()
    def test_ack_required(self):
        self.s.files.bulk_write.return_value=SimpleNamespace(acknowledged=False)
        with patch.dict(sys.modules,{"pymongo":SimpleNamespace(UpdateOne=UpdateOne)}):
            with self.assertRaises(RuntimeError):self.s.write([row("a")])
    def test_checkpoint_ownership(self):
        self.s.state.update_one.return_value=SimpleNamespace(matched_count=0)
        self.assertEqual(self.s.history_state("UPDATE index_checkpoint SET next_id=%s WHERE id=1 AND job_key=%s RETURNING id",(12,"old")),[])
        self.s.state.update_one.assert_called_once_with({"_id":"index","job_key":"old"},{"$max":{"next_id":12},"$unset":{"last_error":""}})
    def test_neon_sql_never_runs(self):
        with self.assertRaises(ValueError):self.s.history_state("SELECT * FROM catalogue")
    def test_vip_grant_and_revoke(self):
        self.s.grant(101,30)
        self.assertEqual(self.s.members.update_one.call_args.args[0],{"_id":101})
        self.s.revoke(101)
        self.s.members.update_one.assert_called_with({"_id":101},{"$set":{"expiry":0}},upsert=True)
    def test_catalogue_spelling(self):
        cursor=self.s.files.find.return_value.limit.return_value.max_time_ms
        cursor.return_value=[{"name":"Avatar 2009 720p Hindi.mkv"},{"name":"RRR 2022 1080p.mkv"}]
        self.assertEqual(spelling_candidates(self.s.files,"avtar")[0],"avatar")
        self.assertEqual(spelling_candidates(self.s.files,"rrrr")[0],"rrr")
        self.assertEqual(spelling_candidates(self.s.files,"avtar 2010"),(None,[]))
        cursor.return_value=[{"name":"Pushpa 2021.mp4"},{"name":"Puspa 2021.mp4"}]
        _,choices=spelling_candidates(self.s.files,"pushpaa")
        self.assertIn("pushpa",choices)
        cursor.side_effect=TimeoutError
        self.assertEqual(spelling_candidates(self.s.files,"avtar"),(None,[]))

    def test_runtime_has_no_pg_import(self):
        for name in ("mongo_bot.py","fresh_store.py"):
            tree=ast.parse(Path(name).read_text())
            imports=[n.module for n in ast.walk(tree) if isinstance(n,ast.ImportFrom)]
            imports.extend(a.name for n in ast.walk(tree) if isinstance(n,ast.Import) for a in n.names)
            self.assertFalse(any(x and ("psycopg" in x or x=="bot") for x in imports))
        self.assertNotIn("psycopg",Path("requirements-mongo.txt").read_text())

class IndexStatusTests(unittest.IsolatedAsyncioTestCase):
    def status_fn(self, store, is_admin=True):
        from unittest.mock import AsyncMock
        import time
        tree=ast.parse(Path("mongo_bot.py").read_text())
        node=next(n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name=="status")
        panel=AsyncMock()
        async def work(fn,*args):return fn(*args)
        scope={"admin":lambda u:is_admin,"STORE":store,"work":work,"time":time,
               "panel":panel,"btn":lambda *a,**k:a,"back_panel":lambda x:[x]}
        exec(compile(ast.Module(body=[node],type_ignores=[]),"<status>","exec"),scope)
        return scope["status"],panel

    async def test_callback_and_command_status(self):
        store=Mock()
        store.job.return_value={"next_id":120,"last_id":200,"resume_enabled":True}
        store.files.estimated_document_count.return_value=661927
        store.members.count_documents.return_value=3
        status,panel=self.status_fn(store)
        for callback in (True,False):
            update=SimpleNamespace(message=None if callback else Mock(),callback_query=Mock() if callback else None,effective_message=Mock())
            ctx=SimpleNamespace(bot_data={"index_running":True})
            await status(update,ctx)
            text=panel.await_args.args[2]
            self.assertIn("661,927",text)
            self.assertIn("120 / 200",text)
            self.assertIn("Running",text)
        self.assertEqual(panel.await_count,2)
        store.files.count_documents.assert_not_called()

    async def test_status_survives_failed_individual_reads(self):
        store=Mock()
        store.job.side_effect=RuntimeError("temporary")
        store.files.estimated_document_count.side_effect=TimeoutError
        store.members.count_documents.return_value=1
        status,panel=self.status_fn(store)
        await status(SimpleNamespace(message=None,callback_query=Mock()),SimpleNamespace(bot_data={}))
        self.assertIn("Checkpoint unavailable",panel.await_args.args[2])
        self.assertIn("Files saved: Unavailable",panel.await_args.args[2])

    async def test_status_owner_only(self):
        store=Mock()
        status,panel=self.status_fn(store,is_admin=False)
        await status(None,None)
        panel.assert_not_awaited()
        store.job.assert_not_called()

class ThumbnailTests(unittest.IsolatedAsyncioTestCase):
    def functions(self):
        import asyncio,re
        from unittest.mock import AsyncMock
        scope={"asyncio":asyncio,"re":re,"MAX_THUMB":512*1024,
               "mongo_stream":SimpleNamespace(mtproto_configured=lambda:True)}
        for file,names in (("history_index.py",{"thumbnail_file_id"}),("fresh_web.py",{"image_type","load_catalogue_thumbnail"})):
            tree=ast.parse(Path(file).read_text())
            nodes=[n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in names]
            exec(compile(ast.Module(body=nodes,type_ignores=[]),file,"exec"),scope)
        return scope

    def test_chooses_valid_thumbnail_from_both_api_shapes(self):
        f=self.functions()["thumbnail_file_id"]
        bad=SimpleNamespace(file_id="fullfile_123456",width=900,height=900)
        good=SimpleNamespace(file_id="thumbnail_123456",width=320,height=180,file_size=1000)
        media=SimpleNamespace(file_id=bad.file_id,thumbnail=bad,thumbs=[good])
        self.assertEqual(f(media),good.file_id)
        self.assertIsNone(f(SimpleNamespace(file_id=bad.file_id,thumbnail=bad)))

    def test_new_source_and_thumb_repair_metadata(self):
        store=Store.__new__(Store)
        store.files=Mock()
        store.files.bulk_write.return_value=SimpleNamespace(acknowledged=True,upserted_ids={})
        row=("sample","caption","file_12345678","video","free","unique",123,"thumb_12345678",345)
        with patch.dict(sys.modules,{"pymongo":SimpleNamespace(UpdateOne=UpdateOne)}):
            store.write([row],-100123)
        op=store.files.bulk_write.call_args.args[0][0]
        self.assertEqual(op.update["$set"]["thumbnail_file_id"],row[7])
        self.assertEqual(op.update["$set"]["thumb_source_channel"],-100123)
        self.assertEqual(op.update["$set"]["thumb_source_message_id"],345)
        self.assertNotIn("thumbnail_file_id",op.update["$setOnInsert"])
        self.assertEqual(op.update["$setOnInsert"]["source_channel"],-100123)
        with patch.dict(sys.modules,{"pymongo":SimpleNamespace(UpdateOne=UpdateOne)}):
            store.write([row[:7]+(None,)],-100123)
        op=store.files.bulk_write.call_args.args[0][0]
        self.assertNotIn("$set",op.update)

    async def test_bot_api_then_mtproto_fallback_and_no_full_media(self):
        from unittest.mock import AsyncMock
        f=self.functions()["load_catalogue_thumbnail"]
        bot=SimpleNamespace(get_file=AsyncMock(side_effect=RuntimeError("old thumbnail reference")))
        data=b"\xff\xd8\xff"+b"test image"
        class FakeClient:
            def __init__(self):self.calls=[]
            async def stream_media(self,fid,limit):
                self.calls.append((fid,limit))
                yield data
        client=FakeClient()
        stream=SimpleNamespace(get_client=AsyncMock(return_value=client))
        ft=SimpleNamespace(THUMBNAIL=1,PHOTO=2)
        fi=SimpleNamespace(decode=lambda fid:SimpleNamespace(file_type=1 if fid.startswith("thumb") else 3))
        with patch.dict(sys.modules,{"pyrogram.file_id":SimpleNamespace(FileId=fi,FileType=ft)}):
            row={"file_id":"fullfile_123456","thumbnail_file_id":"thumb_12345678"}
            self.assertEqual(await f(bot,stream,row),(data,"image/jpeg"))
            self.assertEqual(client.calls,[("thumb_12345678",1)])
            self.assertIsNone(await f(bot,stream,{"file_id":"fullfile_123456","thumbnail_file_id":"fullfile_123456"}))
            self.assertIsNone(await f(bot,stream,{"file_id":"fullfile_123456","thumbnail_file_id":"otherfile_123456"}))
            self.assertEqual(len(client.calls),1)

    async def test_refresh_from_matching_source_message(self):
        from unittest.mock import AsyncMock
        scope=self.functions()
        f=scope["load_catalogue_thumbnail"]
        data=b"\xff\xd8\xff"+b"test"
        bot=SimpleNamespace(get_file=AsyncMock(side_effect=RuntimeError))
        media=SimpleNamespace(file_id="fullfile_123456",file_unique_id="unique",thumbnail=SimpleNamespace(file_id="thumb_12345678"))
        msg=SimpleNamespace(video=media,empty=False,has_protected_content=False)
        async def chunks(fid,limit):yield data
        client=SimpleNamespace(get_messages=AsyncMock(return_value=msg),stream_media=chunks)
        stream=SimpleNamespace(get_client=AsyncMock(return_value=client))
        ft=SimpleNamespace(THUMBNAIL=1,PHOTO=2)
        fi=SimpleNamespace(decode=lambda fid:SimpleNamespace(file_type=1))
        with patch.dict(sys.modules,{"pyrogram.file_id":SimpleNamespace(FileId=fi,FileType=ft),"history_index":SimpleNamespace(thumbnail_file_id=scope["thumbnail_file_id"])}):
            row={"file_id":media.file_id,"unique_file_id":"unique","thumb_source_channel":-100123,"thumb_source_message_id":345}
            self.assertEqual(await f(bot,stream,row),(data,"image/jpeg"))
            client.get_messages.assert_awaited_once_with(-100123,345)
            row["unique_file_id"]="other"
            self.assertIsNone(await f(bot,stream,row))
            row["unique_file_id"]="unique";msg.has_protected_content=True
            self.assertIsNone(await f(bot,stream,row))

if __name__=="__main__":unittest.main()
