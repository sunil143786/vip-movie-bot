import unittest
from unittest.mock import AsyncMock, Mock
import mongo_vip as vip

class VipSyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_empty(self):
        db=AsyncMock(return_value=[])
        writer=Mock()
        self.assertEqual(await vip.sync_once(db, writer),0)
        writer.assert_not_called()
        db.assert_awaited_once()

    async def test_ack_after_mongo(self):
        events=[]
        rows=[(11,1900000000,False,2),(12,0,True,5)]
        async def db(query, params):
            if query==vip.PENDING_SQL:
                return rows
            events.append(('ack',params))
        def writer(received):
            events.append(('mongo',received))
        self.assertEqual(await vip.sync_once(db,writer),2)
        self.assertEqual(events,[('mongo',rows),('ack',([11,12],[2,5]))])

    async def test_failed_write_no_ack(self):
        db=AsyncMock(return_value=[(11,100,False,1)])
        with self.assertRaises(RuntimeError):
            await vip.sync_once(db,Mock(side_effect=RuntimeError()))
        db.assert_awaited_once()

    async def test_failed_ack_retries(self):
        rows=[(11,100,False,1)]
        db=AsyncMock(side_effect=[rows,RuntimeError(),rows,[]])
        writer=Mock()
        with self.assertRaises(RuntimeError):
            await vip.sync_once(db,writer)
        self.assertEqual(await vip.sync_once(db,writer),1)
        self.assertEqual(writer.call_count,2)

    def test_monotonic_revision(self):
        fields=vip.update_document(0,True,4)[0]['$set']
        for field,new in [('expiry',0),('revoked',True),('revision',4)]:
            self.assertEqual(fields[field],{'$cond':[{'$lt':[{'$ifNull':['$revision',0]},4]},new,'$'+field]})

    def test_all_mutations_captured(self):
        self.assertIn('AFTER INSERT OR UPDATE OR DELETE ON members',vip.SETUP_SQL)
        self.assertIn('SELECT id, COALESCE(expiry,0), FALSE FROM members',vip.SETUP_SQL)
        self.assertIn('ON CONFLICT(uid) DO NOTHING',vip.SETUP_SQL)
        self.assertIn('a.rev<=o.revision',vip.ACK_SQL)
        self.assertNotIn('DELETE FROM members',vip.SETUP_SQL)

if __name__=='__main__':
    unittest.main()
