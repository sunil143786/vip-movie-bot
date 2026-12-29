import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock
import mongo_group
import mongo_owner

class RestoreTests(unittest.TestCase):
    def test_group_is_opt_in(self):
        store=NS(state=Mock())
        store.state.find_one.return_value=None
        self.assertFalse(mongo_group.config(store,99)["enabled"])
    def test_badword_normalization(self):
        self.assertTrue(mongo_group.has_bad_word("  BAD  word ",["bad word"]))
        self.assertFalse(mongo_group.has_bad_word("badword",["bad"]))
    def test_repeat_spam(self):
        c=NS(bot_data={})
        self.assertFalse(mongo_group.spam(c,1,2,"Hello",1))
        self.assertFalse(mongo_group.spam(c,1,2,"HELLO",2))
        self.assertTrue(mongo_group.spam(c,1,2,"hello",3))
        self.assertFalse(mongo_group.spam(c,1,3,"hello",3))
    def test_owner_passcode_hash_and_rotation(self):
        store=NS(state=Mock())
        with self.assertRaises(ValueError):mongo_owner.set_code(store,"123")
        store.state.replace_one.assert_not_called()
        mongo_owner.set_code(store,"12345678")
        first=store.state.replace_one.call_args.args[1]
        self.assertEqual(first["hash"],mongo_owner.hash_code("12345678",first["salt"]))
        self.assertNotIn("12345678",first.values())
        mongo_owner.set_code(store,"12345678")
        self.assertNotEqual(first["version"],store.state.replace_one.call_args.args[1]["version"])

if __name__=="__main__":unittest.main()
