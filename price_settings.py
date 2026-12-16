"""Six membership durations, separate legacy INR and Telegram Stars prices."""
# (plan key, display label, duration days, legacy INR default, Stars default).
# Existing four plans retain their prices and durations, including saved INR edits.
PLANS = (
    ("week", "7 days", 7, 9, 10),
    ("month", "1 month", 30, 29, 30),
    ("2month", "2 months", 60, 59, 60),
    ("quarter", "3 months", 90, 79, 80),
    ("6month", "6 months", 180, 149, 150),
    ("year", "12 months", 365, 299, 300),
)
BY_NAME = {row[0]: row for row in PLANS}
DEFAULT_STARS = {key: (stars, days) for key, _, days, _, stars in PLANS}
ALIASES = {"7day":"week","7days":"week","1month":"month","3month":"quarter","12month":"year"}

def normalize(value):
    return ALIASES.get(value.lower(),value.lower())

def setup(sql):
    sql("ALTER TABLE plans ADD COLUMN IF NOT EXISTS stars_price INTEGER")
    for key, _, days, inr, stars in PLANS:
        # Do not overwrite existing prices, durations or issued orders on deployment.
        sql("INSERT INTO plans(name,price,days,stars_price) VALUES (%s,%s,%s,%s) "
            "ON CONFLICT(name) DO UPDATE SET stars_price=EXCLUDED.stars_price WHERE plans.stars_price IS NULL",
            (key,inr,days,stars))

async def all_prices(db):
    rows = await db("SELECT name,price,stars_price,days FROM plans ORDER BY days")
    return {name:(inr,stars,days) for name,inr,stars,days in rows if name in BY_NAME}

async def stars_plans(db):
    rows = await all_prices(db)
    return {key:(rows[key][1],rows[key][2]) for key in BY_NAME
            if key in rows and isinstance(rows[key][1],int) and rows[key][1]>0}

def format_prices(rows, stars=False):
    unit = "⭐ " if stars else "₹"
    idx = 1 if stars else 0
    return "\n".join(f"• {label}: {unit}{rows[key][idx]}" for key,label,*_ in PLANS if key in rows)

def parse_changes(args, stars=False):
    if len(args)==6:
        keys=list(BY_NAME)
        values=args
    elif len(args)==2:
        keys=[normalize(args[0])]
        values=args[1:]
        if keys[0] not in BY_NAME:
            raise ValueError("Unknown plan")
    else:
        raise ValueError("Send six prices or one plan and price")
    if not all(v.isascii() and v.isdecimal() and len(v)<=7 for v in values):
        raise ValueError("Use whole numbers")
    amounts=[int(v) for v in values]
    minimum,maximum=(1,10000) if stars else (0,1000000)
    if not all(minimum<=amount<=maximum for amount in amounts):
        raise ValueError("Price out of range")
    return dict(zip(keys,amounts))

async def update_prices(db, changes, stars=False):
    # One statement for all requested rows. Other currency and existing durations
    # are untouched; orders/receipts already saved retain their recorded amounts.
    column = "stars_price" if stars else "price"
    params=[]
    for key,amount in changes.items():
        _,_,days,inr,star=BY_NAME[key]
        params.extend((key,inr if stars else amount,days,amount if stars else star))
    placeholders=",".join(["(%s,%s,%s,%s)"]*len(changes))
    await db("INSERT INTO plans(name,price,days,stars_price) VALUES "+placeholders+
             " ON CONFLICT(name) DO UPDATE SET "+column+"=EXCLUDED."+column,tuple(params))

def help_text(stars=False):
    cmd="/setstars" if stars else "/setplans"
    unit="Stars ⭐" if stars else "पुरानी BharatPe receipt ₹"
    note=("New purchases use Telegram Stars; issued invoices retain their original price." if stars else
          "₹ prices are only for historical BharatPe receipt review. New VIP purchases use /setstars prices.")
    return (
        f"💎 PREMIUM PLAN PRICES • {unit}\n\n"
        f"{cmd} WEEK 1MONTH 2MONTH 3MONTH 6MONTH 12MONTH\n\n"
        f"Example: {cmd} 21 41 81 149 349 599\n"
        "Order: 7 days, 30 days, 60 days, 90 days, 180 days, 365 days.\n\n"
        f"One plan: {'/setstars' if stars else '/setprice'} month 41\n"
        f"{'Whole Stars: 1–10000.' if stars else 'Whole rupees: 0–1000000.'}\n"
        f"{note}"+("" if stars else "\nThe same six amounts also work with /setprice.")
    )

async def admin_prices(m,db,args,stars=False):
    if not args:
        rows=await all_prices(db)
        await m.reply_text(help_text(stars)+"\n\nCurrent prices:\n"+format_prices(rows,stars))
        return
    try:
        changes=parse_changes(args,stars)
    except ValueError:
        await m.reply_text("Invalid price format.\n\n"+help_text(stars))
        return
    await update_prices(db,changes,stars)
    rows=await all_prices(db)
    await m.reply_text("✅ Premium plan prices updated.\n\n"+
                       ("⭐ Telegram Stars (new purchases)" if stars else "₹ Previous BharatPe receipt review")+
                       "\n"+format_prices(rows,stars))
