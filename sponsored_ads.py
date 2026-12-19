"""Opt-in, admin-reviewed paid sponsor placements for lawful promotions."""
import logging
import re
import time
from urllib.parse import urlsplit

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, LabeledPrice

PLANS = {1: 50, 3: 130, 7: 250}  # Telegram Stars, not INR
PREFIX = "sponsor:"
PAGE_SIZE = 8
USAGE = (
    "📢 BOOK A SPONSORED AD\n\n"
    "⭐ 1 day — 50 Stars\n⭐ 3 days — 130 Stars\n⭐ 7 days — 250 Stars\n\n"
    "1. Send /adrequest DAYS | TITLE | HTTPS_URL\n"
    "Example: /adrequest 3 | My Art Channel | https://example.com\n"
    "2. Admin reviews the exact title and link.\n"
    "3. After approval, pay in Telegram Stars from /myads.\n"
    "4. Your labelled ad appears in the private welcome rotation and Sponsored list until expiry.\n\n"
    "One-time payment. No guaranteed views or sales. Only lawful, authorized promotions. "
    "No spam, misleading links or unauthorized media sharing. Payment support: /paysupport."
)


def setup(sql):
    sql("""CREATE TABLE IF NOT EXISTS sponsor_ads (
        id BIGSERIAL PRIMARY KEY,
        uid BIGINT NOT NULL,
        title TEXT NOT NULL,
        url TEXT NOT NULL,
        days INTEGER NOT NULL CHECK(days IN (1,3,7)),
        price INTEGER NOT NULL CHECK(price>0),
        state TEXT NOT NULL DEFAULT 'pending'
            CHECK(state IN ('pending','approved','checkout','active','rejected','cancelled','stopped')),
        created BIGINT NOT NULL,
        expires BIGINT,
        charge TEXT UNIQUE,
        checkout_id TEXT UNIQUE
    )""")
    sql("""CREATE UNIQUE INDEX IF NOT EXISTS sponsor_one_open_order
        ON sponsor_ads(uid) WHERE state IN ('pending','approved','checkout')""")
    sql("CREATE INDEX IF NOT EXISTS sponsor_active_expiry ON sponsor_ads(state,expires)")


def parse_request(text):
    fields = [part.strip() for part in text.split("|")]
    if len(fields) != 3 or fields[0] not in ("1", "3", "7"):
        raise ValueError("Choose 1, 3 or 7 days.")
    days = int(fields[0])
    title, url = fields[1:]
    if not 3 <= len(title) <= 60 or any(not ch.isprintable() for ch in title):
        raise ValueError("Use a single-line title of 3–60 characters.")
    if not 12 <= len(url) <= 400 or any(ch.isspace() or not ch.isascii() or not ch.isprintable() for ch in url):
        raise ValueError("Use a public HTTPS link, up to 400 characters.")
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        valid = (
            parts.scheme == "https" and parts.username is None and parts.password is None
            and parts.port in (None, 443) and "\\" not in url
            and re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host)
            and not host.endswith((".local", ".localhost", ".internal", ".test", ".invalid"))
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("Use a public HTTPS domain without credentials or nonstandard ports.")
    return days, title, url


def order_id(value):
    if not re.fullmatch(r"[1-9][0-9]{0,17}", value):
        raise ValueError("Invalid ad ID.")
    return int(value)


def is_private(u):
    return bool(u.effective_user and u.effective_chat and u.effective_chat.type == "private"
                and u.effective_chat.id == u.effective_user.id)


def state_label(state, expiry):
    if state == "active" and (expiry or 0) <= int(time.time()):
        return "expired"
    return state


def menu():
    return [InlineKeyboardButton("📢 Advertise", callback_data="sponsor:book"),
            InlineKeyboardButton("📣 Sponsored", callback_data="sponsor:list:0")]


async def notify(bot, uid, msg, **kwargs):
    try:
        await bot.send_message(uid, msg, **kwargs)
    except Exception:
        logging.warning("Sponsor transactional notification unavailable")


async def home_sponsor(db):
    # Failure here must not prevent the normal welcome menu from opening.
    try:
        rows = await db("SELECT id,title FROM sponsor_ads WHERE state='active' AND expires>%s ORDER BY random() LIMIT 1", (int(time.time()),))
        if rows:
            return InlineKeyboardButton("📣 Sponsored: " + rows[0][1][:42], callback_data=PREFIX+"view:"+str(rows[0][0]))
    except Exception:
        logging.warning("Sponsor home placement unavailable")
    return None


async def booking(m):
    await m.reply_text(USAGE, reply_markup=InlineKeyboardMarkup([
        [InlineKeyboardButton("📋 My ad orders", callback_data="sponsor:mine")],
        [InlineKeyboardButton("🔙 Home", callback_data="home")]
    ]))


async def listing(m, db, page=0):
    now = int(time.time())
    rows = await db("SELECT id,title FROM sponsor_ads WHERE state='active' AND expires>%s ORDER BY id DESC LIMIT %s OFFSET %s",
                    (now, PAGE_SIZE+1, page*PAGE_SIZE))
    keys = [[InlineKeyboardButton(title[:60], callback_data=PREFIX+"view:"+str(i))] for i,title in rows[:PAGE_SIZE]]
    nav = []
    if page:
        nav.append(InlineKeyboardButton("‹ Previous", callback_data=PREFIX+"list:"+str(page-1)))
    if len(rows) > PAGE_SIZE:
        nav.append(InlineKeyboardButton("Next ›", callback_data=PREFIX+"list:"+str(page+1)))
    if nav:
        keys.append(nav)
    keys.append(menu()[:1])
    keys.append([InlineKeyboardButton("🔙 Home", callback_data="home")])
    await m.reply_text("📣 SPONSORED • Paid placements\n\n" + ("Choose an advertisement to view its details." if rows else "No active advertisements on this page."),
                       reply_markup=InlineKeyboardMarkup(keys))


async def mine(m, db, uid):
    rows = await db("SELECT id,title,state,expires,price,days FROM sponsor_ads WHERE uid=%s ORDER BY id DESC LIMIT 12",(uid,))
    lines = ["📋 MY AD ORDERS"]
    keys = []
    for i,title,state,expiry,price,days in rows:
        lines.append(f"#{i} • {title}\n{state_label(state,expiry).upper()} • {days} day(s) • {price} Stars")
        if state == "approved":
            keys.append([InlineKeyboardButton(f"⭐ Pay #{i} • {price} Stars", callback_data=PREFIX+"pay:"+str(i))])
        if state in ("pending","approved"):
            keys.append([InlineKeyboardButton(f"Cancel unpaid #{i}", callback_data=PREFIX+"cancel:"+str(i))])
    if not rows:
        lines.append("No ad orders yet.")
    lines.append("Checkout interrupted? Use /paysupport before paying again.")
    keys.append([InlineKeyboardButton("📢 Book an ad",callback_data="sponsor:book")])
    await m.reply_text("\n\n".join(lines), reply_markup=InlineKeyboardMarkup(keys))


async def admin_list(m, db, value=""):
    if value:
        i = order_id(value)
        rows = await db("SELECT id,uid,title,url,state,days,price,expires FROM sponsor_ads WHERE id=%s",(i,))
    else:
        rows = await db("""SELECT id,uid,title,url,state,days,price,expires FROM sponsor_ads
            ORDER BY CASE WHEN state='pending' THEN 0 WHEN state IN ('approved','checkout') THEN 1
            WHEN state='active' AND expires>%s THEN 2 ELSE 3 END,id DESC LIMIT 5""",(int(time.time()),))
    if not rows:
        await m.reply_text("No matching ad orders.")
        return
    for i,uid,title,url,state,days,price,expiry in rows:
        keys = []
        if state == "pending":
            keys.append([InlineKeyboardButton("✅ Approve",callback_data=PREFIX+"approve:"+str(i)),
                         InlineKeyboardButton("❌ Reject",callback_data=PREFIX+"reject:"+str(i))])
        elif state == "active" and state_label(state,expiry) == "active":
            keys.append([InlineKeyboardButton("🛑 Stop ad (review payment support)",callback_data=PREFIX+"stop:"+str(i))])
        elif state == "approved":
            keys.append([InlineKeyboardButton("❌ Reject unpaid",callback_data=PREFIX+"reject:"+str(i))])
        await m.reply_text(f"📢 AD #{i}\nMember: {uid}\nTitle: {title}\nLink: {url}\n"
                           f"Plan: {days} day(s) • {price} Stars\nStatus: {state_label(state,expiry).upper()}\n"
                           "Review the exact destination and promotion rights before approval. "
                           "Use /ads ID for a specific request (example: /ads 12).",
                           disable_web_page_preview=True, reply_markup=InlineKeyboardMarkup(keys) if keys else None)


async def admin_action(m, bot, db, action, i):
    if action == "approve":
        rows = await db("UPDATE sponsor_ads SET state='approved' WHERE id=%s AND state='pending' RETURNING uid",(i,))
        msg = f"✅ Ad #{i} approved. To pay in Telegram Stars, open /myads."
    elif action == "reject":
        rows = await db("UPDATE sponsor_ads SET state='rejected' WHERE id=%s AND state IN ('pending','approved') RETURNING uid",(i,))
        msg = f"Ad #{i} was rejected before payment. Contact /support if needed."
    elif action == "stop":
        rows = await db("UPDATE sponsor_ads SET state='stopped' WHERE id=%s AND state='active' AND expires>%s RETURNING uid",(i,int(time.time())))
        msg = f"Ad #{i} was stopped by an administrator. Contact /paysupport about the unused paid time."
    else:
        return
    if not rows:
        await m.reply_text("Order unavailable or already handled. Check /ads.")
        return
    await m.reply_text(f"✅ Ad #{i}: {action} completed." + (" Review refund eligibility via payment support." if action=="stop" else ""))
    await notify(bot,rows[0][0],msg)


async def command(u,c,db,is_admin,owner):
    if not is_private(u):
        return
    m,uid = u.effective_message,u.effective_user.id
    cmd = m.text.split()[0].split("@")[0].lower()
    args = " ".join(c.args or [])
    try:
        if cmd == "/advertise":
            await booking(m)
        elif cmd == "/sponsors":
            await listing(m,db)
        elif cmd == "/myads":
            await mine(m,db,uid)
        elif cmd == "/adrequest":
            if not args:
                await booking(m)
                return
            days,title,url = parse_request(args)
            rows = await db("INSERT INTO sponsor_ads(uid,title,url,days,price,created) VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id",
                            (uid,title,url,days,PLANS[days],int(time.time())))
            if not rows:
                await m.reply_text("You already have an open ad order. Use /myads.")
                return
            i = rows[0][0]
            await m.reply_text(f"✅ Ad request #{i} submitted. No payment yet. Admin reviews it first. Check /myads.")
            await notify(c.bot,owner,f"📢 New sponsor request #{i}. Review using /ads {i}.")
        elif cmd in ("/ads","/adapprove","/adreject","/adstop"):
            if not is_admin(uid):
                await m.reply_text("Admin only.")
                return
            if cmd == "/ads":
                await admin_list(m,db,args)
            else:
                if not args:
                    await m.reply_text(f"Usage: {cmd} AD_ID\nExample: {cmd} 12\nUse the real ID from /ads.")
                    return
                await admin_action(m,c.bot,db,cmd[3:],order_id(args))
    except ValueError as exc:
        await m.reply_text(str(exc)+"\nExample: /adrequest 3 | My Art Channel | https://example.com\nAdmin: /ads 12")


async def callback(u,c,db,is_admin):
    if not is_private(u):
        return
    m,uid = u.effective_message,u.effective_user.id
    parts = u.callback_query.data.split(":")
    if len(parts) < 2:
        return
    action = parts[1]
    if action == "book":
        await booking(m)
    elif action == "mine":
        await mine(m,db,uid)
    elif action == "admin" and is_admin(uid):
        await admin_list(m,db)
    elif len(parts) == 3:
        if action == "list":
            if re.fullmatch(r"[0-9]{1,5}",parts[2]):
                await listing(m,db,int(parts[2]))
            return
        try:
            i = order_id(parts[2])
        except ValueError:
            return
        if action == "view":
            rows = await db("SELECT title,url FROM sponsor_ads WHERE id=%s AND state='active' AND expires>%s",(i,int(time.time())))
            if not rows:
                await m.reply_text("This sponsored ad has expired or is unavailable.")
                return
            title,url = rows[0]
            await m.reply_text("📣 SPONSORED • Paid advertisement\n\n"+title+"\n\nExternal link • not a bot endorsement.",
                               reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Visit sponsor",url=url)]]))
        elif action == "pay":
            rows = await db("SELECT days,price FROM sponsor_ads WHERE id=%s AND uid=%s AND state='approved'",(i,uid))
            if not rows:
                await m.reply_text("Order unavailable. Check /myads before paying.")
                return
            days,price = rows[0]
            await c.bot.send_invoice(chat_id=uid,title=f"Sponsored ad #{i} • {days} day(s)",
                description=f"{days} days in the private welcome rotation and Sponsored list. One-time purchase. No guaranteed views.",
                payload=PREFIX+str(i), provider_token="",currency="XTR",
                prices=[LabeledPrice("Sponsored placement",price)],start_parameter="sponsor_"+str(i))
        elif action == "cancel":
            rows = await db("UPDATE sponsor_ads SET state='cancelled' WHERE id=%s AND uid=%s AND state IN ('pending','approved') RETURNING id",(i,uid))
            await m.reply_text("Unpaid order cancelled." if rows else "Cannot cancel this order. Use /paysupport if needed.")
        elif action in ("approve","reject","stop") and is_admin(uid):
            await admin_action(m,c.bot,db,action,i)


async def checkout(q,db):
    """Atomically reserve one checkout; duplicate delivery of the same query is safe."""
    ok = False
    try:
        i = order_id(q.invoice_payload[len(PREFIX):])
        if q.currency == "XTR":
            rows = await db("""UPDATE sponsor_ads SET state='checkout',checkout_id=%s
                WHERE id=%s AND uid=%s AND price=%s AND charge IS NULL
                AND (state='approved' OR (state='checkout' AND checkout_id=%s))
                AND NOT EXISTS(SELECT 1 FROM banned_users WHERE uid=%s)
                AND NOT EXISTS(SELECT 1 FROM bot_preferences WHERE id=1 AND maintenance)
                RETURNING id""",(q.id,i,q.from_user.id,q.total_amount,q.id,q.from_user.id))
            ok = bool(rows)
    except Exception:
        logging.warning("Sponsor checkout validation unavailable")
    await q.answer(ok=ok,error_message=None if ok else "Ad order is unavailable or checkout already started. Use /myads or /paysupport.")


async def paid(u,c,db,owner):
    p = u.effective_message.successful_payment
    uid = u.effective_user.id
    try:
        i = order_id(p.invoice_payload[len(PREFIX):])
    except ValueError:
        await u.effective_message.reply_text("Ad payment needs review. Use /paysupport.")
        return
    rows = []
    if p.currency == "XTR":
        rows = await db("""UPDATE sponsor_ads SET state='active',charge=%s,expires=%s+days*86400::bigint
            WHERE id=%s AND uid=%s AND price=%s AND state='checkout' AND charge IS NULL
            RETURNING expires,days""",(p.telegram_payment_charge_id,int(time.time()),i,uid,p.total_amount))
    if rows:
        await u.effective_message.reply_text(f"✅ Ad #{i} payment confirmed. Your {rows[0][1]}-day sponsored placement is active. See /sponsors or /myads.")
        await notify(c.bot,owner,f"⭐ Sponsored ad #{i} paid: {p.total_amount} Stars. Placement activated.")
    else:
        await u.effective_message.reply_text("Ad payment already processed or needs review. Check /myads; contact /paysupport if needed.")
