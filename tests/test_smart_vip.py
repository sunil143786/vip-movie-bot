import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

from test_compat import bot
from smart_cache import SearchCache
import vip_welcome


class CacheTests(unittest.TestCase):
    def test_ttl_lru_and_copy(self):
        now = [0]
        cache = SearchCache(max_entries=2, ttl=30, clock=lambda: now[0])
        gen, result = cache.lookup("a")
        self.assertIsNone(result)
        cache.save("a", gen, ([1],))
        cache.save("b", gen, ([2],))
        cache.lookup("a")[1][0].append(99)
        cache.save("c", gen, ([3],))
        self.assertIsNone(cache.lookup("b")[1])
        self.assertEqual(cache.lookup("a")[1], ([1],))
        now[0] = 30
        self.assertIsNone(cache.lookup("a")[1])

    def test_committed_writes_reject_stale_inflight_query(self):
        cache = SearchCache()
        gen, _ = cache.lookup("title")
        cache.after_write("WITH indexed AS (INSERT INTO catalogue(name) VALUES ('a')) SELECT 1")
        cache.save("title", gen, ("stale",))
        self.assertIsNone(cache.lookup("title")[1])
        for query in ("UPDATE catalogue SET file_size=1", "DELETE FROM catalogue WHERE id=1"):
            gen, _ = cache.lookup("title")
            cache.save("title", gen, ("fresh",))
            cache.after_write(query)
            self.assertIsNone(cache.lookup("title")[1])
        gen, _ = cache.lookup("title")
        cache.save("title", gen, ("fresh",))
        cache.after_write("INSERT INTO catalogue_channel_files VALUES (1,2)")
        self.assertEqual(cache.lookup("title")[1], ("fresh",))

    def test_search_keys_and_live_settings(self):
        result = (1, 1, 0, [(1, "Movie", 42)], "", [])
        with patch.object(bot, "SEARCH_CACHE", SearchCache()), patch.object(bot, "_uncached_search_result", return_value=result) as query, patch.object(bot, "sql", side_effect=[[(True,)], [(False,)]]+ [[(True,)]]*6) as sql:
            self.assertTrue(bot.search_result_data("all","Movie",0,{})[-1])
            self.assertFalse(bot.search_result_data("all","MOVIE",0,{})[-1])
            query.assert_called_once()
            bot.search_result_data("vip","Movie",0,{})
            bot.search_result_data("all","Movie",1,{})
            bot.search_result_data("all","Movie",0,{"quality":"4k"})
            bot.search_result_data("all","Movie",0,{},strict=True)
            bot.search_result_data("all","Movie",0,{},suggest=False)
            self.assertEqual(query.call_count,6)
            self.assertTrue(all("result_links" in call.args[0] for call in sql.call_args_list))
            bot.SEARCH_CACHE.invalidate()
            bot.search_result_data("all","Movie",0,{})
            self.assertEqual(query.call_count,7)

    def test_sql_invalidation_only_on_commit(self):
        pool=MagicMock()
        transaction=pool.connection.return_value
        cursor=transaction.__enter__.return_value.cursor.return_value.__enter__.return_value
        cursor.description=None
        with patch.object(bot,"DB_POOL",pool), patch.object(bot,"SEARCH_CACHE",SearchCache()) as cache:
            gen,_=cache.lookup("a")
            cache.save("a",gen,("one",))
            transaction.__exit__.side_effect=RuntimeError()
            with self.assertRaises(RuntimeError):
                bot.sql("DELETE FROM catalogue WHERE id=1")
            self.assertEqual(cache.lookup("a")[1],("one",))
            transaction.__exit__.side_effect=None
            bot.sql("DELETE FROM catalogue WHERE id=1")
            self.assertIsNone(cache.lookup("a")[1])


class WelcomeTests(unittest.IsolatedAsyncioTestCase):
    async def test_card_actual_expiry_and_personalization(self):
        m=NS(reply_text=AsyncMock())
        await vip_welcome.reply(m,123,1797472800,"payment","Jaynath\nVIP")
        message=m.reply_text.await_args.args[0]
        self.assertIn("Jaynath VIP",message)
        self.assertIn("IST",message)
        self.assertIn("Payment successful",message)
        self.assertEqual(m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data,"vf:vip")
        self.assertIn("कोई भुगतान",vip_welcome.card(123,1797472800,"trial",lang="hi"))

    async def test_grant_notification_failure_nonfatal(self):
        api=NS(send_message=AsyncMock(side_effect=RuntimeError))
        await vip_welcome.notify(api,123,1797472800,"gift")
        self.assertEqual(api.send_message.await_args.args[0],123)
        self.assertIn("VIP #123",api.send_message.await_args.args[1])

    async def test_confirmed_payment_only(self):
        m=NS(successful_payment=NS(currency="XTR",invoice_payload="order",telegram_payment_charge_id="charge",total_amount=10),reply_text=AsyncMock())
        u=NS(effective_message=m,effective_user=NS(id=123,first_name="Jaynath"))
        c=NS(bot=NS(send_message=AsyncMock()))
        with patch.object(bot,"db_query",AsyncMock(return_value=[(123,1797472800,7)])),patch.object(bot,"send_log",AsyncMock()),patch.object(bot.vip_reactions,"for_update"):
            with self.assertRaises(bot.ApplicationHandlerStop):
                await bot.stars_paid(u,c)
        self.assertIn("Jaynath",m.reply_text.await_args.args[0])
        with patch.object(bot,"db_query",AsyncMock(return_value=[])):
            with self.assertRaises(bot.ApplicationHandlerStop):
                await bot.stars_paid(u,c)
        self.assertNotIn("WELCOME",m.reply_text.await_args.args[0])
