import os
import unittest
from unittest.mock import Mock,AsyncMock,patch
from types import SimpleNamespace as NS
import mongo_features as mf
from mongo_stream import byte_range,media_headers,eligible
from fresh_web import card
from mongo_catalog import file_id

class FeaturesTests(unittest.IsolatedAsyncioTestCase):
    async def test_koyeb_fsub_gate_and_owner_exemption(self):
        s=NS(state=Mock(),users=Mock(),active_vip=Mock(return_value=False))
        s.state.find_one.return_value={"fsub":[-1002,-1001]}
        s.users.find_one.return_value=None
        bot=NS(get_chat_member=AsyncMock(return_value=NS(status="left")))
        with patch.dict(os.environ,{"ADMIN_ID":"999","AUTH_CHANNEL":"-1001","AUTH_CHANNEL_ID":"","AUTH_CHANNEL_LINK":"https://t.me/+demoInvite"}):
            self.assertEqual(mf.fsub_channels({"fsub":[-1002,-1001]}),[-1001,-1002])
            self.assertEqual(mf.fsub_link({},-1001),"https://t.me/+demoInvite")
            self.assertEqual(await mf.access_reason(s,bot,123),"join")
            bot.get_chat_member.assert_awaited_with(-1001,123)
            bot.get_chat_member.return_value=NS(status="member")
            self.assertIsNone(await mf.access_reason(s,bot,123))
            bot.get_chat_member.assert_awaited_with(-1002,123)
            bot.get_chat_member.reset_mock()
            self.assertIsNone(await mf.access_reason(s,bot,999))
            bot.get_chat_member.assert_not_awaited()
            self.assertTrue(mf.track_fsub_request(s,-1001,123,100))
            bot.get_chat_member.side_effect=RuntimeError("Unavailable")
            self.assertEqual(await mf.access_reason(s,bot,123),"join_config")

    async def test_pending_request_satisfies_only_its_own_channel_and_user(self):
        store=NS(state=Mock(),users=Mock(),active_vip=Mock(return_value=False))
        store.users.find_one.return_value=None
        recorded={"fsubreq:-1001:123":{"_id":"fsubreq:-1001:123"}}
        policy={"fsub":[-1001,-1002],"verify_enabled":False}
        store.state.find_one.side_effect=lambda q,*a,**kw:policy if q["_id"]=="settings" else recorded.get(q["_id"])
        bot=NS(get_chat_member=AsyncMock(return_value=NS(status="left")),approve_chat_join_request=AsyncMock())
        with patch.dict(os.environ,{"ADMIN_ID":"999","AUTH_CHANNEL":"","AUTH_CHANNEL_ID":"","AUTH_CHANNEL_LINK":""}):
            self.assertEqual(await mf.access_reason(store,bot,123),"join")
            recorded["fsubreq:-1002:123"]={"_id":"fsubreq:-1002:123"}
            self.assertIsNone(await mf.access_reason(store,bot,123))
            self.assertEqual(await mf.access_reason(store,bot,124),"join")
            self.assertEqual(await mf.access_reason(store,bot,123,{"access":"vip"}),"vip")
            policy["verify_enabled"]=True
            self.assertEqual(await mf.access_reason(store,bot,123),"verify")
            policy["verify_enabled"]=False
            bot.get_chat_member.return_value=NS(status="kicked")
            self.assertEqual(await mf.access_reason(store,bot,123),"join")
            bot.get_chat_member.return_value=NS(status="left")
            recorded.pop("fsubreq:-1001:123")
            self.assertEqual(await mf.access_reason(store,bot,123),"join")
            bot.approve_chat_join_request.assert_not_awaited()

    async def test_env_delreq_uses_same_channels(self):
        s=NS(state=Mock())
        s.state.find_one.return_value={}
        s.state.find.return_value=Mock(sort=lambda *a:NS(limit=lambda *a:[]))
        bot=NS(id=99,get_chat_member=AsyncMock(return_value=NS(status="administrator",can_invite_users=True)))
        with patch.dict(os.environ,{"AUTH_CHANNEL":"-1001","AUTH_CHANNEL_LINK":"https://t.me/+example"}),patch.dict(__import__("sys").modules,{"telegram.error":NS(BadRequest=type("BadRequest",(Exception,),{}),RetryAfter=type("RetryAfter",(Exception,),{}))}):
            result=await mf.reset_fsub_requests(s,bot,100)
        bot.get_chat_member.assert_awaited_once_with(-1001,99)
        self.assertEqual(result["unavailable_channels"],0)
        self.assertEqual(s.state.find.call_args.args[0]["channel"],{"$in":[-1001]})

    async def test_bad_environment_id_fails_closed_and_off_is_respected(self):
        s=NS(state=Mock(),users=Mock(),active_vip=Mock(return_value=False))
        s.state.find_one.return_value={}
        s.users.find_one.return_value=None
        bot=NS(get_chat_member=AsyncMock())
        with patch.dict(os.environ,{"ADMIN_ID":"999","AUTH_CHANNEL":"https://t.me/example","AUTH_CHANNEL_LINK":""}):
            self.assertEqual(await mf.access_reason(s,bot,123),"join_config")
            s.state.find_one.return_value={"fsub_enabled":False}
            self.assertIsNone(await mf.access_reason(s,bot,123))
        bot.get_chat_member.assert_not_awaited()

    async def test_fsub_resolve_link(self):
        bot=NS(id=1,get_chat=AsyncMock(return_value=NS(type="channel",username="example",invite_link=None)),get_chat_member=AsyncMock(return_value=NS(status="administrator",can_invite_users=True)))
        self.assertEqual(await mf.resolve_fsub(bot,-1001),"https://t.me/example")
        self.assertEqual(await mf.resolve_fsub(bot,-1001,"https://t.me/+invite"),"https://t.me/+invite")
        with self.assertRaises(ValueError):await mf.resolve_fsub(bot,-1001,"https://t.me/wrong")
        with self.assertRaises(ValueError):await mf.resolve_fsub(bot,-1001,"https://other.example")
        bot.get_chat_member.return_value=NS(status="member")
        with self.assertRaises(ValueError):await mf.resolve_fsub(bot,-1001)

    def test_track_only_configured_fsub_channels(self):
        s=NS(state=Mock())
        s.state.find_one.return_value={"fsub":[-1001]}
        self.assertFalse(mf.track_fsub_request(s,-1002,7,100))
        s.state.update_one.assert_not_called()
        self.assertTrue(mf.track_fsub_request(s,-1001,7,100))
        selector,change=s.state.update_one.call_args.args
        self.assertEqual(selector,{"_id":"fsubreq:-1001:7"})
        self.assertEqual(change["$set"]["uid"],7)
        self.assertNotIn("invite_link",change["$set"])
        mf.clear_joined_request(s,-1001,7,101)
        s.state.delete_one.assert_called_once_with({"_id":"fsubreq:-1001:7","request_at":{"$lte":101}})

    async def test_delreq_declines_pending_only_and_keeps_failures(self):
        import sys
        class BadRequest(Exception):pass
        class RetryAfter(Exception):pass
        class Cursor(list):
            def sort(self,*a):return self
            def limit(self,*a):return self
        s=NS(state=Mock())
        s.state.find_one.side_effect=lambda q,*a,**kw:{"fsub":[-1001,-1002]} if q["_id"]=="settings" else {"_id":q["_id"]}
        rows=[{"_id":f"fsubreq:-1001:{uid}","channel":-1001,"uid":uid,"revision":str(uid)} for uid in (1,2,3)]
        s.state.find.side_effect=[Cursor(rows),Cursor()]
        bot=NS(id=99,get_chat_member=AsyncMock(side_effect=[NS(status="administrator",can_invite_users=True),NS(status="administrator",can_invite_users=False)]),decline_chat_join_request=AsyncMock(side_effect=[True,BadRequest("HIDE_REQUESTER_MISSING"),RuntimeError("Network")]),ban_chat_member=AsyncMock())
        with patch.dict(sys.modules,{"telegram.error":NS(BadRequest=BadRequest,RetryAfter=RetryAfter)}),patch.object(mf.asyncio,"sleep",AsyncMock()):
            r=await mf.reset_fsub_requests(s,bot,123)
        self.assertEqual((r["reset"],r["resolved"],r["failed"],r["unavailable_channels"]),(1,1,1,1))
        self.assertEqual(s.state.delete_one.call_count,2)
        self.assertEqual(s.state.find.call_args_list[0].args[0]["channel"],{"$in":[-1001]})
        self.assertEqual(s.state.find.call_args_list[0].args[0]["recorded_at"],{"$lte":123})
        bot.ban_chat_member.assert_not_called()
        self.assertEqual(bot.decline_chat_join_request.await_count,3)

    async def test_delreq_stops_on_telegram_rate_limit(self):
        import sys
        class BadRequest(Exception):pass
        class RetryAfter(Exception):pass
        class Cursor(list):
            def sort(self,*a):return self
            def limit(self,*a):return self
        s=NS(state=Mock())
        s.state.find_one.return_value={"fsub":[-1001]}
        s.state.find.return_value=Cursor([{"_id":"fsubreq:-1001:1","channel":-1001,"uid":1,"revision":"a"}])
        bot=NS(id=99,get_chat_member=AsyncMock(return_value=NS(status="administrator",can_invite_users=True)),decline_chat_join_request=AsyncMock(side_effect=RetryAfter()))
        with patch.dict(sys.modules,{"telegram.error":NS(BadRequest=BadRequest,RetryAfter=RetryAfter)}),patch.object(mf.asyncio,"sleep",AsyncMock()):
            r=await mf.reset_fsub_requests(s,bot,123)
        self.assertTrue(r["rate_limited"])
        s.state.delete_one.assert_not_called()

    def test_automatic_verification_restore_once(self):
        s=NS(state=Mock())
        s.state.update_one.return_value.modified_count=1
        with patch.dict(os.environ,{"SOFTURL_API":""}):
            self.assertFalse(mf.restore_verification_defaults(s))
            s.state.update_one.assert_not_called()
        with patch.dict(os.environ,{"SOFTURL_API":"test-configured"}):
            self.assertTrue(mf.restore_verification_defaults(s))
            query,update=s.state.update_one.call_args.args
            self.assertEqual(query,{"_id":"settings","verification_restore_v1":{"$ne":True}})
            self.assertEqual(update[0]["$set"],{"verify_enabled":True,"verify_hours":{"$ifNull":["$verify_hours",12]},"web_free_mode":False,"verification_restore_v1":True})
            s.state.update_one.return_value.modified_count=0
            self.assertFalse(mf.restore_verification_defaults(s))
    def test_price_explicit(self):
        s=NS(state=Mock())
        s.state.find_one.return_value={}
        with patch.dict(os.environ,{"VIP_STARS_PRICE":""}):self.assertEqual(mf.stars_price(s),30)
        s.state.find_one.return_value={"stars_month":75}
        self.assertEqual(mf.stars_price(s),75)
    def test_six_plans_and_quote(self):
        s=NS(state=Mock());s.state.find_one.return_value={}
        self.assertEqual([r[3] for r in mf.plans(s,"web")],[9,29,59,79,149,299])
        self.assertEqual([r[2] for r in mf.plans(s,"stars")],[7,30,60,90,180,365])
        payload,amount,days=mf.create_order(s,12,"year")
        self.assertEqual((amount,days),(300,365))
        token,label,days,price=mf.create_web_quote(s,"me","quarter")
        self.assertEqual((days,price),(90,79))
        quote=s.state.insert_one.call_args.args[0]
        self.assertEqual(quote["user"],"me")
        self.assertEqual(quote["plan"],"quarter")
        s.state.find_one.return_value=quote
        self.assertEqual(mf.web_quote(s,"me",token),quote)
        self.assertEqual(s.state.find_one.call_args.args[0]["user"],"me")
    def test_price_update_separate_currencies(self):
        s=NS(state=Mock());s.state.find_one.return_value={}
        mf.change_prices(s,"web",["month","45","31"])
        self.assertEqual(s.state.update_one.call_args.args[1]["$set"],{"web_price_month":45,"web_days_month":31})
    def test_independent_rupee_and_stars_prices(self):
        s=NS(state=Mock());s.state.find_one.return_value={"inr_price_week":21,"web_price_week":9,"stars_price_week":12}
        self.assertEqual(mf.plan(s,"web","week")[3],9)
        self.assertEqual(mf.plan(s,"inr","week")[3],21)
        self.assertEqual(mf.plan(s,"stars","week")[3],12)
        mf.change_prices(s,"inr",["week","25"])
        self.assertEqual(s.state.update_one.call_args.args[1]["$set"],{"inr_price_week":25})
    def test_receipt_approval_scopes(self):
        s=NS(state=Mock())
        with patch.object(mf,"grant_transaction",return_value=True) as grant:
            self.assertTrue(mf.approve_utr(s,"utr:test",True))
            grant.assert_called_once_with(s,"utr:test",{"web_user":{"$exists":True}})
        mf.reject_utr(s,"utr:test",False)
        self.assertEqual(s.state.update_one.call_args.args[0]["web_user"],{"$exists":False})
    def test_order_checks_currency_and_user(self):
        s=NS(state=Mock())
        self.assertFalse(mf.valid_order(s,1,"jk_"+"a"*22,75,"INR"))
        s.state.find_one.assert_not_called()
        s.state.find_one.return_value={"status":"pending"}
        self.assertTrue(mf.valid_order(s,1,"jk_"+"a"*22,75,"XTR"))
        query=s.state.find_one.call_args.args[0]
        self.assertEqual(query["uid"],1)
        self.assertEqual(query["price"],75)
    def test_bad_receipt(self):
        s=NS(state=Mock())
        self.assertIsNone(mf.submit_utr(s,"not a UTR",1))
        s.state.insert_one.assert_not_called()
    async def test_vip_bypass_and_free_gate(self):
        s=NS(state=Mock(),users=Mock(),active_vip=Mock())
        s.state.find_one.return_value={"verify_enabled":True}
        s.users.find_one.return_value=None
        s.active_vip.return_value=True
        with patch.dict(os.environ,{"ADMIN_ID":"999"}):
            self.assertIsNone(await mf.access_reason(s,NS(),123,{"access":"vip"}))
            s.active_vip.return_value=False
            self.assertEqual(await mf.access_reason(s,NS(),123,{"access":"vip"}),"vip")
            self.assertEqual(await mf.access_reason(s,NS(),123,{"access":"free"}),"verify")
    async def test_ban_wins(self):
        s=NS(state=Mock(),users=Mock(),active_vip=Mock(return_value=True))
        s.state.find_one.return_value={}
        s.users.find_one.return_value={"banned":True}
        with patch.dict(os.environ,{"ADMIN_ID":"999"}):
            self.assertEqual(await mf.access_reason(s,NS(),123,{"access":"vip"}),"banned")
    def test_range_and_headers(self):
        self.assertEqual(byte_range("bytes=10-19",100),(10,19,True))
        self.assertEqual(byte_range("bytes=-20",100),(80,99,True))
        with self.assertRaises(ValueError):byte_range("bytes=0-1,3-4",100)
        self.assertEqual(media_headers("file.mp4","video",100,10,19,True)["Content-Range"],"bytes 10-19/100")
        self.assertFalse(eligible("unknown.pdf","document",100))
    def test_browser_card(self):
        ident=file_id("sample")
        value=card({"_id":ident,"name":"Demo.mp4","kind":"video","file_size":300,"access":"free"},"example_bot",True)
        self.assertIn(f"/cinema/watch/{ident}",value)
        self.assertNotIn("file_id",value)


    def test_web_access_modes_do_not_override_maintenance_or_ban(self):
        account={"vip_expiry":0,"verified_until":0}
        premium_doc={"access":"vip"}
        policy={"verify_enabled":True}
        self.assertEqual(mf.web_access_reason(policy,account,premium_doc,100),"vip")
        self.assertEqual(mf.web_access_reason(policy,account,{"access":"free"},100),"verify")
        self.assertIsNone(mf.web_access_reason(policy,{**account,"vip_expiry":101},premium_doc,100))
        self.assertIsNone(mf.web_access_reason({**policy,"web_free_mode":True},account,premium_doc,100))
        self.assertEqual(mf.web_access_reason({**policy,"web_free_mode":True,"maintenance":True},account,premium_doc,100),"maintenance")
        self.assertEqual(mf.web_access_reason({**policy,"web_free_mode":True},{**account,"banned":True},premium_doc,100),"banned")
    async def test_stream_switch_revokes_existing_token(self):
        from mongo_stream import StreamService,digest
        from aiohttp import web
        doc={"_id":123,"name":"test.mp4","kind":"video","file_size":5000,"file_id":"abc"}
        store=NS(state=Mock(),get_file=Mock(return_value=doc))
        service=StreamService(None,store,999)
        store.state.find_one.return_value={"stream_enabled":False,"stream_epoch":2}
        self.assertIsNone(await service.issue(123,doc))
        store.state.insert_one.assert_not_called()
        store.state.find_one.return_value={"stream_enabled":True,"stream_epoch":3}
        token=await service.issue(123,doc)
        self.assertEqual(store.state.insert_one.call_args.args[0]["stream_epoch"],3)
        store.state.find_one.side_effect=[{"uid":123,"file":123,"file_digest":digest("abc"),"stream_epoch":3},{"stream_enabled":True,"stream_epoch":4}]
        with self.assertRaises(web.HTTPForbidden):await service.authorize(token)
        store.get_file.assert_not_called()
        mf.stream_switch(store,"protect_files",True)
        self.assertEqual(store.state.update_one.call_args.args[1]["$inc"],{"stream_epoch":1})
    def test_website_trial_one_time_filter_and_separate_storage(self):
        accounts=Mock()
        store=NS(db={"web_accounts_123":accounts},files=NS(name="files_123"),members=Mock())
        accounts.update_one.return_value.modified_count=1
        self.assertTrue(mf.web_trial(store,"demo"))
        self.assertEqual(accounts.update_one.call_args.args[0],{"_id":"demo","trial_used":{"$ne":True},"banned":{"$ne":True}})
        self.assertEqual(accounts.update_one.call_args.args[1][0]["$set"]["vip_expiry"]["$add"][1],300)
        accounts.update_one.return_value.modified_count=0
        self.assertFalse(mf.web_trial(store,"demo"))
        store.members.update_one.assert_not_called()
    def test_join_claim_safely_bound_to_user_and_target(self):
        store=NS(state=Mock())
        mf.pending_join(store,123,"not-a-target")
        store.state.replace_one.assert_not_called()
        target="f_"+"9"*18
        mf.pending_join(store,123,target)
        self.assertEqual(store.state.replace_one.call_args.args[1]["target"],target)
        mf.claim_join(store,123,target)
        filt=store.state.find_one_and_delete.call_args.args[0]
        self.assertEqual((filt["_id"],filt["target"]),("join:123",target))
        self.assertIn("$gt",filt["expire_at"])
    def test_settings_and_reminder_claim_and_coming_validation(self):
        store=NS(state=Mock(),members=Mock())
        self.assertEqual(mf.cleanup_policy({}),(True,10))
        self.assertEqual(mf.cleanup_policy({"private_cleanup":True,"cleanup_minutes":30}),(True,30))
        with self.assertRaises(ValueError):mf.coming_add(store,"invalid","Title")
        with self.assertRaises(ValueError):mf.coming_remove(store,"settings")
        store.members.update_one.return_value.modified_count=1
        self.assertTrue(mf.claim_reminder(store,123,1000))
        self.assertEqual(store.members.update_one.call_args.args[0],{"_id":123,"expiry":1000,"reminded_expiry":{"$ne":1000}})
        store.members.update_one.return_value.modified_count=0
        self.assertFalse(mf.claim_reminder(store,123,1000))
    async def test_fsub_off_preserves_list_without_calling_telegram(self):
        s=NS(state=Mock(),users=Mock(),active_vip=Mock(return_value=False))
        s.state.find_one.return_value={"fsub":[-1001234],"fsub_enabled":False}
        s.users.find_one.return_value=None
        bot=NS(get_chat_member=AsyncMock())
        with patch.dict(os.environ,{"ADMIN_ID":"999"}):
            self.assertIsNone(await mf.access_reason(s,bot,123))
        bot.get_chat_member.assert_not_awaited()

    def test_next_episode_uses_title_season_and_actual_next_number(self):
        from fresh_web import next_episode_file,next_episode_button
        from test_legacy_restore import Cursor
        store=NS(files=Mock())
        current={"_id":1,"name":"074 - Sample Series | Episode 74 | Season 5.mp4"}
        right={"_id":2,"name":"075 - Sample Series | Episode 75 | Season 5.mp4"}
        wrong={"_id":3,"name":"075 - Sample Series | Episode 75 | Season 6.mp4"}
        skipped={"_id":4,"name":"076 - Sample Series | Episode 76 | Season 5.mp4"}
        store.files.find.return_value=Cursor([wrong,skipped,right])
        self.assertEqual(next_episode_file(store,current),right)
        self.assertIn("S05 E75",next_episode_button(right))
        self.assertIn("/cinema/watch/2",next_episode_button(right,True))
        store.files.find.return_value=Cursor([wrong,skipped])
        self.assertIsNone(next_episode_file(store,current))

    def test_quality_and_episode_identity(self):
        from fresh_web import media_variant_key,media_labels,related_media
        a={"_id":1,"name":"Demo 2024 Hindi 720p.mkv"}
        b={"_id":2,"name":"Demo 2024 Hindi 1080p.mkv"}
        c={"_id":3,"name":"Demo 2023 Hindi 720p.mkv"}
        self.assertEqual(media_variant_key(a["name"]),media_variant_key(b["name"]))
        self.assertNotEqual(media_variant_key(a["name"]),media_variant_key(c["name"]))
        self.assertEqual(media_labels(b["name"]),("1080p",["Hindi"]))
        from test_legacy_restore import Cursor
        store=NS(files=Mock())
        store.files.find.return_value=Cursor([a,b,c])
        variants,episodes=related_media(store,a)
        self.assertEqual(variants,[b])
        self.assertEqual(episodes,[])
        a={"_id":1,"name":"Demo S01E01 720p.mkv"}
        b={"_id":2,"name":"Demo S01E02 1080p.mkv"}
        c={"_id":3,"name":"Demo S02E02 720p.mkv"}
        store.files.find.return_value=Cursor([a,b,c])
        self.assertEqual(related_media(store,a),([],[b]))
        self.assertIsNone(media_variant_key("Demo S01E01-E02 720p"))

if __name__=="__main__":unittest.main()
