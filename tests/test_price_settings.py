import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch
from test_compat import bot
import price_settings as prices

EXAMPLE = ["21","41","81","149","349","599"]

def default_rows():
    return [(key,inr,stars,days) for key,_,days,inr,stars in prices.PLANS]

class PriceSettingsTests(unittest.IsolatedAsyncioTestCase):
    def context(self,cmd="/setplans",args=None,uid=None,chat="private"):
        uid=bot.ADMIN if uid is None else uid
        m=NS(text=cmd,chat=NS(type=chat,id=uid),reply_text=AsyncMock())
        u=NS(effective_user=NS(id=uid),effective_chat=m.chat,effective_message=m)
        c=NS(args=args or [],user_data={},bot_data={},bot=NS(send_invoice=AsyncMock()))
        return u,c,m

    def test_plan_order_and_aliases(self):
        self.assertEqual([r[2] for r in prices.PLANS],[7,30,60,90,180,365])
        self.assertEqual(list(prices.parse_changes(EXAMPLE).values()),[21,41,81,149,349,599])
        self.assertEqual(prices.parse_changes(["1month","41"]),{"month":41})
        self.assertEqual(prices.parse_changes(["3month","149"]),{"quarter":149})
        self.assertEqual(prices.parse_changes(["12month","599"]),{"year":599})

    def test_startup_preserves_existing_prices(self):
        sql=Mock()
        prices.setup(sql)
        self.assertEqual(sql.call_count,7)
        for call in sql.call_args_list[1:]:
            self.assertIn("WHERE plans.stars_price IS NULL",call.args[0])
            self.assertNotIn("SET price=",call.args[0])
            self.assertNotIn("SET days=",call.args[0])
        self.assertEqual(prices.DEFAULT_STARS["month"],(30,30))
        self.assertEqual(prices.DEFAULT_STARS["year"],(300,365))

    async def test_no_args_shows_order_example_and_current_prices(self):
        for command in ("/setprice","/setplans","/setstars"):
            u,c,m=self.context(command)
            with patch.object(bot,"db_query",AsyncMock(return_value=default_rows())) as db:
                await bot.admin(u,c)
                db.assert_awaited_once()
                self.assertTrue(db.await_args.args[0].startswith("SELECT"))
            message=m.reply_text.await_args.args[0]
            self.assertIn("21 41 81 149 349 599",message)
            self.assertIn("2 months",message)
            self.assertIn("6 months",message)
            self.assertIn("Current prices",message)

    async def test_bulk_atomic_separate_currency_and_confirm_list(self):
        for cmd,star,column in (("/setplans",False,"price"),("/setprice",False,"price"),("/setstars",True,"stars_price")):
            u,c,m=self.context(cmd,EXAMPLE)
            rows=[(key,int(v) if not star else inr,int(v) if star else stars,days)
                  for (key,_,days,inr,stars),v in zip(prices.PLANS,EXAMPLE)]
            with patch.object(bot,"db_query",AsyncMock(side_effect=[[],rows])) as db:
                await bot.admin(u,c)
            query,params=db.await_args_list[0].args
            self.assertEqual(query.count("%s"),24)
            self.assertTrue(query.endswith("SET "+column+"=EXCLUDED."+column))
            self.assertEqual(len(params),24)
            self.assertEqual(params[0],"week")
            self.assertEqual(params[-4],"year")
            self.assertIn(("⭐ " if star else "₹")+"599",m.reply_text.await_args.args[0])
            self.assertIn("updated",m.reply_text.await_args.args[0])

    async def test_invalid_bulk_does_not_write_any_price(self):
        for cmd,args in (("/setplans",EXAMPLE[:-1]),("/setplans",["-1"]*6),
                         ("/setstars",["0"]*6),("/setprice",["unknown","10"])):
            u,c,m=self.context(cmd,args)
            with patch.object(bot,"db_query",AsyncMock()) as db:
                await bot.admin(u,c)
                db.assert_not_awaited()
            self.assertIn("Example:",m.reply_text.await_args.args[0])

    async def test_only_owner_private_can_change_prices(self):
        for uid,chat in ((bot.ADMIN+1,"private"),(bot.ADMIN,"supergroup")):
            u,c,m=self.context(args=EXAMPLE,uid=uid,chat=chat)
            with patch.object(bot,"db_query",AsyncMock()) as db:
                await bot.admin(u,c)
                db.assert_not_awaited()

    async def test_plans_menu_and_invoice_use_database_prices(self):
        u,c,m=self.context("/plans",uid=bot.ADMIN+1)
        rows=[(key,inr,123 if key=="2month" else star,days) for key,_,days,inr,star in prices.PLANS]
        with patch.object(bot,"db_query",AsyncMock(return_value=rows)):
            await bot.plans_command(u,c)
        buttons=[b for row in m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard for b in row]
        self.assertTrue(any(b.callback_data=="payplan:2month" and "123" in b.text for b in buttons if hasattr(b,"callback_data")))
        u.callback_query=NS(data="payplan:2month",message=m,answer=AsyncMock())
        with patch.object(bot,"db_query",AsyncMock(return_value=rows)),patch.object(bot,"sql") as sql:
            await bot.buttons(u,c)
        query,params=sql.call_args.args
        self.assertIn("INSERT INTO stars_orders",query)
        self.assertEqual(params[-2:],(123,60))
        self.assertEqual(c.bot.send_invoice.await_args.kwargs["currency"],"XTR")

    async def test_coupon_uses_current_stars_prices(self):
        u,c,m=self.context("/makecoupon",["2month","20","5","24"])
        rows=[(key,inr,100 if key=="2month" else star,days) for key,_,days,inr,star in prices.PLANS]
        with patch.object(bot,"db_query",AsyncMock(side_effect=[rows,[]])) as db:
            await bot.ops_command(u,c)
        query,params=db.await_args.args
        self.assertIn("INSERT INTO vip_discount_codes",query)
        self.assertEqual(params[1:4],(80,100,60))

    async def test_gift_invoice_reads_current_price(self):
        u,c,m=self.context("/plans",uid=bot.ADMIN+1)
        u.callback_query=NS(data="vf:giftplan:123456789:6month",message=m,answer=AsyncMock())
        rows=[(key,inr,220 if key=="6month" else star,days) for key,_,days,inr,star in prices.PLANS]
        with patch.object(bot,"db_query",AsyncMock(side_effect=[rows,[( "en",)],[(123456789,)],[]])) as db:
            await bot.buttons(u,c)
        query,params=db.await_args.args
        self.assertIn("INSERT INTO stars_orders",query)
        self.assertEqual(params[2:4],(220,180))
        self.assertEqual(c.bot.send_invoice.await_args.kwargs["currency"],"XTR")
