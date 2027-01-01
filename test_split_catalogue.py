import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace
from fresh_store import SplitCatalogue, Store
from mongo_catalog import file_id
import sys

class Cursor:
    def __init__(self, rows):
        self.rows = list(rows)
    def sort(self, keys):
        for key, direction in reversed(keys):
            self.rows.sort(key=lambda r: (r.get(key) is not None, r.get(key) or 0), reverse=direction<0)
        return self
    def limit(self, n):
        self.rows=self.rows[:n]
        return self
    def max_time_ms(self, n):return self
    def close(self):pass
    def __iter__(self):return iter(self.rows)

class SplitTests(unittest.TestCase):
    def setUp(self):
        self.old=Mock(name="old")
        self.new=Mock(name="new")
        self.old.name=self.new.name="files_123"
        self.files=SplitCatalogue(self.old,self.new)
    def test_global_page_and_counts(self):
        self.old.find.return_value=Cursor([{"_id":9,"indexed_at":10,"name":"old A"},{"_id":7,"indexed_at":8,"name":"old B"}])
        self.new.find.return_value=Cursor([{"_id":8,"indexed_at":9,"name":"new A"},{"_id":6,"indexed_at":7,"name":"new B"}])
        rows=list(self.files.find({},{"name":1}).sort([("indexed_at",-1),("_id",-1)]).skip(1).limit(2))
        self.assertEqual(rows,[{"_id":8,"name":"new A"},{"_id":7,"name":"old B"}])
        self.old.count_documents.return_value=2
        self.new.count_documents.return_value=3
        self.assertEqual(self.files.count_documents({}),5)
    def test_latest_db2_batch_first_and_legacy_fallback(self):
        from fresh_store import RECENT_SORT
        self.old.find.return_value=Cursor([
            {"_id":900,"name":"legacy live","indexed_at":10,"live_uploaded_at":99},
            {"_id":800,"name":"legacy batch","indexed_at":9}])
        self.new.find.return_value=Cursor([
            {"_id":3,"name":"newest batch","indexed_at":30},
            {"_id":4,"name":"earlier live","indexed_at":20,"live_uploaded_at":20}])
        rows=list(self.files.find({},{"name":1}).sort(RECENT_SORT).skip(1).limit(2))
        self.assertEqual([r["name"] for r in rows],["earlier live","legacy live"])
        self.assertNotIn("indexed_at",rows[0])
    def test_bot_search_latest_filters_and_count(self):
        store=Store.__new__(Store)
        store.files=self.files
        self.old.count_documents.return_value=1
        self.new.count_documents.return_value=1
        self.old.find.return_value=Cursor([{"_id":900,"name":"Old S99E99","indexed_at":10}])
        self.new.find.return_value=Cursor([{"_id":3,"name":"New file","indexed_at":30}])
        rows,total=store.search("Movie",0,{"language":"hindi"})
        self.assertEqual(total,2)
        self.assertEqual([r["name"] for r in rows],["New file","Old S99E99"])
        self.assertEqual(self.old.find.call_args.args[0],self.new.find.call_args.args[0])
        self.assertIn("hindi",str(self.new.find.call_args.args[0]))
        self.old.aggregate.assert_not_called()
    def test_db_status_independent_and_read_only(self):
        store=Store.__new__(Store)
        store.files=self.files
        self.old.estimated_document_count.return_value=660000
        self.new.estimated_document_count.return_value=1800
        self.old.database.command.side_effect=lambda cmd: {"storageSize":100,"indexSize":50}
        self.new.database.command.side_effect=RuntimeError("not available")
        old,new=store.database_status()
        self.assertEqual(old["files"],660000)
        self.assertEqual(old["storage_bytes"],150)
        self.assertTrue(old["active"])
        self.assertFalse(new["active"])
        self.assertIsNone(new["files"])
        self.old.bulk_write.assert_not_called()
        self.new.bulk_write.assert_not_called()
    def test_old_read_and_new_only_writes(self):
        self.new.find_one.return_value=None
        self.old.find_one.return_value={"_id":1}
        self.assertEqual(self.files.find_one({"_id":1}),{"_id":1})
        self.files.create_index("unique_file_id",unique=True)
        self.files.update_one({"_id":1},{"$inc":{"web_views":1}})
        self.files.bulk_write([])
        self.old.create_index.assert_not_called()
        self.old.update_one.assert_not_called()
        self.old.bulk_write.assert_not_called()
        self.new.create_index.assert_called_once()
        self.new.update_one.assert_called_once()
        self.new.bulk_write.assert_called_once()
    def test_duplicate_and_legacy_failure(self):
        first={"_id":file_id("a"),"unique_file_id":"a"}
        second={"_id":file_id("b"),"unique_file_id":"b"}
        self.old.find.return_value=Cursor([first])
        self.assertEqual(self.files.exclude_old([first,second]),[second])
        self.old.find.side_effect=RuntimeError("unavailable")
        with self.assertRaises(RuntimeError):self.files.exclude_old([second])
        self.new.bulk_write.assert_not_called()
    def test_collision(self):
        row={"_id":file_id("a"),"unique_file_id":"a"}
        self.old.find.return_value=Cursor([{"_id":row["_id"],"unique_file_id":"other"}])
        with self.assertRaises(RuntimeError):self.files.exclude_old([row])
    def test_global_episode_page(self):
        self.old.aggregate.return_value=Cursor([{"_id":10,"name":"old episode 3","_episode":3},{"_id":8,"name":"old episode 1","_episode":1}])
        self.new.aggregate.return_value=Cursor([{"_id":9,"name":"new episode 2","_episode":2}])
        rows=self.files.aggregate([{"$sort":{"_episode":-1,"_id":-1}},{"$skip":1},{"$limit":2},{"$project":{"name":1}}])
        self.assertEqual(rows,[{"_id":9,"name":"new episode 2"},{"_id":8,"name":"old episode 1"}])
    def test_store_routes_unique_rows_to_second_db(self):
        class UpdateOne:
            def __init__(self, selector, update, upsert):self.selector=selector
        store=Store.__new__(Store)
        store.files=self.files
        self.old.find.return_value=Cursor([{"_id":file_id("a"),"unique_file_id":"a"}])
        self.new.bulk_write.return_value=SimpleNamespace(acknowledged=True,upserted_ids={0:file_id("b")})
        def row(uid):return ("Original sample","","id","video","free",uid,100,None)
        with patch.dict(sys.modules,{"pymongo":SimpleNamespace(UpdateOne=UpdateOne)}):
            self.assertEqual(store.write([row("a"),row("b")]),[file_id("b")])
        self.old.bulk_write.assert_not_called()
        ops=self.new.bulk_write.call_args.args[0]
        self.assertEqual([x.selector["unique_file_id"] for x in ops],["b"])

class MigrationTests(unittest.TestCase):
    def test_metadata_only_resumable(self):
        from fresh_store import migrate_metadata
        class UpdateOne:
            def __init__(self, selector, update, upsert):
                self.selector,self.update,self.upsert=selector,update,upsert
        class MigrationCursor(Cursor):
            def batch_size(self, n):return self
        marker=Mock()
        marker.find_one.return_value=None
        source=Mock()
        source.find.return_value=MigrationCursor([{"_id":"alice","expiry":10}])
        target=Mock()
        target.bulk_write.return_value=SimpleNamespace(acknowledged=True)
        # MagicMock supports subscription for DB objects.
        from unittest.mock import MagicMock
        old=MagicMock()
        new=MagicMock()
        old.list_collection_names.return_value=["files_123","web_accounts_123","catalogue_123","files_999","migration_123"]
        old.__getitem__.side_effect=lambda k: {"web_accounts_123":source}[k]
        new.__getitem__.side_effect=lambda k: {"web_accounts_123":target,"migration_123":marker}[k]
        with patch.dict(sys.modules,{"pymongo":SimpleNamespace(UpdateOne=UpdateOne)}):
            migrate_metadata(old,new,"123","source")
            op=target.bulk_write.call_args.args[0][0]
            self.assertEqual(op.selector,{"_id":"alice"})
            self.assertEqual(op.update,{"$setOnInsert":{"_id":"alice","expiry":10}})
            marker.update_one.assert_called_once()
            source.update_one.assert_not_called()
            old.list_collection_names.reset_mock()
            marker.find_one.return_value={"source":"source"}
            migrate_metadata(old,new,"123","source")
            old.list_collection_names.assert_not_called()
    def test_migration_failure_does_not_mark_done(self):
        from fresh_store import migrate_metadata
        from unittest.mock import MagicMock
        old=MagicMock()
        new=MagicMock()
        marker=Mock()
        marker.find_one.return_value=None
        new.__getitem__.return_value=marker
        old.list_collection_names.side_effect=RuntimeError("read unavailable")
        with patch.dict(sys.modules,{"pymongo":SimpleNamespace(UpdateOne=Mock)}):
            with self.assertRaises(RuntimeError):
                migrate_metadata(old,new,"123","source")
        marker.update_one.assert_not_called()

    def test_secondary_routes_accounts_sessions_and_checkpoint(self):
        from unittest.mock import MagicMock
        import os
        old=MagicMock()
        new=MagicMock()
        old_files=Mock()
        old_files.name="files_123"
        old.__getitem__.return_value=old_files
        new.__getitem__.side_effect=lambda key: "DB2:"+key
        original=SimpleNamespace(database=SimpleNamespace(client={"jk_movies_new":old}))
        client=Mock()
        client.return_value={"jk_movies_new":new}
        env={"BOT_TOKEN":"123:placeholder","MONGODB_URI":"mongodb+srv://old.example.com","DATABASE_URI2":"mongodb+srv://new.example.com"}
        with patch.dict(os.environ,env,clear=True),patch.dict(sys.modules,{"pymongo":SimpleNamespace(MongoClient=client)}),patch("fresh_store.original_collection",return_value=original),patch("fresh_store.migrate_metadata") as migrate:
            store=Store()
        self.assertIs(store.db,new)
        self.assertIs(store.legacy_db,old)
        self.assertIs(store.files.old,old_files)
        self.assertEqual(store.files.new,"DB2:files_123")
        self.assertEqual(store.members,"DB2:members_123")
        self.assertEqual(store.state,"DB2:state_123")
        self.assertEqual(store.db["web_sessions_123"],"DB2:web_sessions_123")
        migrate.assert_called_once()
