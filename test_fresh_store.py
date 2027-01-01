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

if __name__=="__main__":unittest.main()
