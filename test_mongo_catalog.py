import ast
import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import mongo_catalog as mc

class UpdateOne:
    def __init__(self, selector, update, upsert):
        self.selector, self.update, self.upsert = selector, update, upsert

class FakeCollection:
    def __init__(self):
        self.rows = {}
    def bulk_write(self, ops, ordered):
        new = {}
        for i, op in enumerate(ops):
            doc = op.update["$setOnInsert"]
            ident = doc["_id"]
            if ident in self.rows:
                if self.rows[ident]["unique_file_id"] != doc["unique_file_id"]:
                    raise ValueError("collision")
            else:
                self.rows[ident] = doc
                new[i] = ident
        return SimpleNamespace(upserted_ids=new)

def row(unique):
    return ("Example Movie", "caption", "telegram-file-id", "video", "free", unique, 123, None)

class CatalogueTests(unittest.TestCase):
    def test_id_namespace(self):
        self.assertEqual(mc.file_id("same"), mc.file_id("same"))
        self.assertNotEqual(mc.file_id("same"), mc.file_id("different"))
        self.assertEqual(len(str(mc.file_id("same"))),18)
        self.assertTrue(mc.is_mongo_id(mc.file_id("same")))
        self.assertFalse(mc.is_mongo_id(1))

    def test_no_duplicate_legacy_or_mongo(self):
        coll=FakeCollection()
        calls=[]
        def sql(q,a):
            calls.append(q)
            self.assertTrue(q.startswith("SELECT unique_file_id"))
            return [("old",)]
        with patch.object(mc,"collection",return_value=coll), patch.dict(sys.modules,{"pymongo":SimpleNamespace(UpdateOne=UpdateOne)}):
            result=mc.write_batch(sql,[row("old"),row("new"),row("new")],-1001)
            self.assertEqual(result,[mc.file_id("new")])
            self.assertEqual(mc.write_batch(sql,[row("new"),row("old")]),[])
        self.assertEqual(len(coll.rows),1)
        self.assertEqual(len(calls),2)

    def test_legacy_failure_does_not_write_mongo(self):
        def sql(*args):
            raise RuntimeError("Neon down")
        with patch.object(mc,"collection") as collection:
            with self.assertRaises(RuntimeError):
                mc.write_batch(sql,[row("new")])
            collection.assert_not_called()

    def test_combined_page_boundaries(self):
        neon=[(i,"Old",1) for i in range(10,0,-1)]
        mongo=[(mc.file_id(str(i)),"New",1) for i in range(3)]
        calls=[]
        def sql(q,args):
            if "COUNT(*)" in q:return [(len(neon),)]
            calls.append(args[-2:])
            limit,offset=args[-2:]
            return neon[offset:offset+limit]
        with patch.object(mc,"_count_matches",return_value=3), patch.object(mc,"_page",side_effect=lambda q,o,l:mongo[o:o+l]):
            first=mc.hybrid_search(sql,"all","Example",0,{},suggest=False)
            second=mc.hybrid_search(sql,"all","Example",1,{},suggest=False)
        self.assertEqual(first[:3],(13,2,0))
        self.assertEqual(first[3],mongo+neon[:5])
        self.assertEqual(second[3],neon[5:])
        self.assertEqual(calls,[[5,0],[8,5]])

    def test_filters_and_strict(self):
        query=mc.mongo_filter("vip","RRR",{"quality":"720p"},strict=True)
        self.assertIn({"access":"vip"},query["$and"])
        self.assertIn({"kind":{"$in":["video","document"]}},query["$and"])
        self.assertIn("[:alnum:]",str(query))
        self.assertIn("720p",str(query))

    def test_checkpoint_only_after_mongo_success(self):
        tree=ast.parse(Path("history_index.py").read_text())
        worker=next(n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name=="history_worker")
        nodes=[n for n in worker.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in ("save_rows","save_mtproto_batch")]
        calls=[]
        def sql(q,args):
            calls.append(q)
            return [(1,)]
        def save(rows,channel):
            calls.append("MONGO")
            return [123]
        env=dict(sql=sql,save_catalogue=save,channel="-1001",job="test",counts={"saved":0,"duplicates":0},asyncio=asyncio)
        exec(compile(ast.Module(body=nodes,type_ignores=[]),"history_index.py","exec"),env)
        asyncio.run(env["save_mtproto_batch"]([row("new")],10))
        self.assertEqual(calls[1],"MONGO")
        self.assertTrue(calls[2].startswith("UPDATE index_checkpoint"))
        self.assertFalse(any("INSERT INTO catalogue" in q for q in calls))
        calls.clear()
        def fail(*args):
            raise mc.MongoUnavailable("test")
        env["save_catalogue"]=fail
        with self.assertRaises(mc.MongoUnavailable):
            asyncio.run(env["save_mtproto_batch"]([row("new")],11))
        self.assertEqual(len(calls),1)
        self.assertTrue(calls[0].startswith("SELECT id"))

    def test_checkpoint_routing(self):
        tree=ast.parse(Path("bot.py").read_text())
        node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=="index_sql")
        calls=[]
        env=dict(MONGO_INDEX_ENABLED=True,sql=lambda q,a:calls.append(q))
        exec(compile(ast.Module(body=[node],type_ignores=[]),"bot.py","exec"),env)
        env["index_sql"]("SELECT * FROM index_checkpoint")
        env["index_sql"]("SELECT * FROM catalogue")
        self.assertEqual(calls,["SELECT * FROM mongo_index_checkpoint","SELECT * FROM catalogue"])

if __name__=="__main__":
    unittest.main()
