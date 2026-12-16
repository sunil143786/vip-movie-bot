"""Regression for Koyeb startup failure with psycopg's parameter placeholders."""
import re
import unittest
from unittest.mock import MagicMock, patch

from test_compat import bot
import vip_features


class StartupSQLTests(unittest.TestCase):
    def cursor(self):
        pool = MagicMock()
        cur = pool.connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
        cur.description = None
        return pool, cur

    def test_no_parameters_are_not_passed_to_driver(self):
        pool, cur = self.cursor()
        sql = "SELECT 'Tamil' LIKE '%Tamil%'"
        with patch.object(bot, "DB_POOL", pool):
            bot.sql(sql)
        cur.execute.assert_called_once_with(sql)

    def test_parameters_are_still_bound(self):
        pool, cur = self.cursor()
        with patch.object(bot, "DB_POOL", pool):
            bot.sql("SELECT %s", ("contains % sign",))
        cur.execute.assert_called_once_with("SELECT %s", ("contains % sign",))

    def test_startup_migrations_driver_parameter_contract(self):
        pool, cur = self.cursor()
        statements = []

        def execute(query, *args):
            # Model psycopg's placeholder scan when a parameter sequence is supplied.
            if args:
                matches = re.findall(r"%(?:.|$)", query)
                self.assertTrue(all(x in ("%s", "%b", "%t", "%%") for x in matches), query)
                count = sum(x != "%%" for x in matches)
                self.assertEqual(count, len(args[0]), query)
                self.assertGreater(count, 0, query)
            else:
                self.assertNotRegex(query, r"%[sbt]")
            statements.append(query)

        cur.execute.side_effect = execute
        with patch.object(bot, "DB_POOL", pool):
            bot.setup()
        self.assertIn(vip_features.SCHEMA[1], statements)
        self.assertIn("strpos(pg_get_constraintdef(oid)", vip_features.SCHEMA[1])
        self.assertTrue(any("vip_discount_codes" in q for q in statements))
        self.assertTrue(any("ops_schedules" in q for q in statements))
        self.assertGreater(len(statements), 60)
