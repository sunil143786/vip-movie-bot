"""Manual custom-service bookings; no AI API calls or customer credentials."""
import logging
import re
import time
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, LabeledPrice

PREFIX = "studio:"
SERVICES = {"bot": "Bot Setup", "logo": "AI Logo Design", "voice": "Natural AI Voice"}
EXAMPLES = {
    "bot": "A moderation bot for my book club with welcome and anti-spam",
    "logo": "JK Art Studio, black and gold circular logo",
    "voice": "Hindi, warm narrator: Namaste dosto, welcome to my channel",
}
OPEN_STATES = ("pending", "quoted", "checkout", "paid", "delivering", "refund_pending")


def setup(sql):
    sql("""CREATE TABLE IF NOT EXISTS studio_orders (
        id BIGSERIAL PRIMARY KEY,
        uid BIGINT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('bot','logo','voice')),
        brief TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN
            ('pending','quoted','checkout','paid','delivering','delivered','rejected','cancelled','refund_pending','refunded')),
        price INTEGER CHECK(price>0),
        estimate TEXT,
        created BIGINT NOT NULL,
        checkout_id TEXT UNIQUE,
        charge TEXT UNIQUE,
        delivered_at BIGINT,
        delivery_message_id BIGINT
    )""")
    sql("""CREATE UNIQUE INDEX IF NOT EXISTS studio_one_open_per_kind ON studio_orders(uid,kind)
        WHERE state IN ('pending','quoted','checkout','paid','delivering','refund_pending')""")
    sql("CREATE INDEX IF NOT EXISTS studio_orders_state ON studio_orders(state,id)")


def private(u):
    return bool(u.effective_user and u.effective_chat and u.effective_chat.type == "private"
                and u.effective_chat.id == u.effective_user.id)


def order_id(value):
    if not re.fullmatch(r"[1-9][0-9]{0,17}", value):
        raise ValueError("Use a real order ID.")
    return int(value)


def parse_brief(value):
    kind, separator, brief = value.partition("|")
    kind, brief = kind.strip().lower(), brief.strip()
    if not separator or kind not in SERVICES or not 8 <= len(brief) <= 800:
        raise ValueError("Use /serviceorder bot/logo/voice | YOUR REQUIREMENTS (8–800 characters).")
    if any(not ch.isprintable() for ch in brief):
        raise ValueError("Send the requirements as plain text.")
    # Catch obvious bot tokens and API keys; users are explicitly warned too.
    if re.search(r"\b\d{6,12}:[A-Za-z0-9_-]{25,}\b|\bsk-[A-Za-z0-9_-]{16,}|\bpostgres(?:ql)?://", brief):
        raise ValueError("Remove all tokens, passwords, database URLs and API keys from the request.")
    return kind, brief


def parse_quote(args):
    if len(args) < 3:
        raise ValueError("Use /servicequote ID STARS ESTIMATE\nExample: /servicequote 12 150 2 days")
    i = order_id(args[0])
    if not re.fullmatch(r"[1-9][0-9]{0,4}",args[1]):
        raise ValueError("Specify a positive price, 1–99999 Stars.")
    estimate = " ".join(args[2:]).strip()
    if not 2 <= len(estimate) <= 140 or any(not x.isprintable() for x in estimate):
        raise ValueError("Include an estimated delivery time and quote details (2–140 characters).")
    return i,int(args[1]),estimate


def menu_button():
    return InlineKeyboardButton("🤖 AI & Developer Studio",callback_data=PREFIX+"menu")


async def notify(bot,uid,msg):
    try:
        await bot.send_message(uid,msg)
    except Exception:
        logging.warning("Studio transactional notification unavailable")


async def menu(m):
    await m.reply_text(
        "🤖 JK • AI & DEVELOPER STUDIO\n\n"
        "Choose a custom service. Your request is reviewed by an admin, who sets the price and estimated delivery time.\n"
        "Pay only if you accept the quote. Work is delivered manually in this chat.\n\n"
        "🔒 Never share bot tokens, OTPs, passwords, API keys or database credentials. "
        "Only lawful bot projects, original logo designs and voices you have permission to use.\n"
        "Payment help: /paysupport",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🛠 Bot Setup",callback_data=PREFIX+"kind:bot")],
            [InlineKeyboardButton("🎨 AI Logo Maker",callback_data=PREFIX+"kind:logo")],
            [InlineKeyboardButton("🎙️ Natural AI Voice",callback_data=PREFIX+"kind:voice")],
            [InlineKeyboardButton("📋 My Orders",callback_data=PREFIX+"mine")],
            [InlineKeyboardButton("🔙 Home",callback_data="home")],
        ]))


async def kind_help(m,kind):
    if kind not in SERVICES:
        return
    await m.reply_text(f"📩 {SERVICES[kind]} • Manual Service\n\n"
        "Send your requirements using this format:\n"
        f"/serviceorder {kind} | YOUR REQUIREMENTS\n\n"
        f"Example:\n/serviceorder {kind} | {EXAMPLES[kind]}\n\n"
        "Admin will review your order and send a Stars quote. No payment before review. "
        "Do not include private credentials.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Studio",callback_data=PREFIX+"menu")]]))


async def mine(m,db,uid):
    rows=await db("SELECT id,kind,state,price,estimate FROM studio_orders WHERE uid=%s ORDER BY id DESC LIMIT 12",(uid,))
    lines=["📋 MY STUDIO ORDERS"]
    keys=[]
    for i,kind,state,price,estimate in rows:
        lines.append(f"#{i} • {SERVICES[kind]}\n{state.upper()}"+(f" • {price} Stars" if price else "")+(f"\nDelivery estimate: {estimate}" if estimate else ""))
        if state=="quoted":
            keys.append([InlineKeyboardButton(f"⭐ Accept & Pay #{i} • {price} Stars",callback_data=PREFIX+"pay:"+str(i))])
        if state in ("pending","quoted"):
            keys.append([InlineKeyboardButton(f"Cancel unpaid #{i}",callback_data=PREFIX+"cancel:"+str(i))])
    if not rows:
        lines.append("No orders yet.")
    lines.append("Payment or delivery issue? Use /paysupport.")
    keys.append([menu_button()])
    # Keep within Telegram's text limit even with many long estimates.
    await m.reply_text("\n\n".join(lines)[:3900],reply_markup=InlineKeyboardMarkup(keys))


async def list_admin(m,db,value=""):
    if value:
        rows=await db("SELECT id,uid,kind,brief,state,price,estimate FROM studio_orders WHERE id=%s",(order_id(value),))
    else:
        rows=await db("""SELECT id,uid,kind,brief,state,price,estimate FROM studio_orders
            ORDER BY CASE WHEN state IN ('paid','delivering','refund_pending') THEN 0 WHEN state='pending' THEN 1
            WHEN state IN ('quoted','checkout') THEN 2 ELSE 3 END,id DESC LIMIT 5""")
    if not rows:
        await m.reply_text("No matching studio orders.")
    for i,uid,kind,brief,state,price,estimate in rows:
        await m.reply_text(f"🤖 STUDIO ORDER #{i}\nMember ID: {uid}\nService: {SERVICES[kind]}\nState: {state.upper()}\n"
            f"Price: {str(price)+' Stars' if price else 'Not quoted'}\nEstimate: {estimate or 'Not set'}\n\n"
            f"Requirements:\n{brief}\n\n"
            f"Quote: /servicequote {i} 150 2 days (sample price and estimate)\n"
            f"Reject unpaid: /servicereject {i}\n"
            f"Deliver paid: reply to your finished file/text with /servicedeliver {i}\n"
            f"Refund paid: /servicerefund {i} CONFIRM",
            disable_web_page_preview=True)


async def submit(m,c,db,uid,owner,args):
    kind,brief=parse_brief(args)
    rows=await db("INSERT INTO studio_orders(uid,kind,brief,created) VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id",
                  (uid,kind,brief,int(time.time())))
    if not rows:
        await m.reply_text("You already have an open request for this service. Use /myservices.")
        return
    i=rows[0][0]
    await m.reply_text(f"✅ Studio order #{i} submitted. No payment yet. Admin will provide a quote. Follow it in /myservices.")
    await notify(c.bot,owner,f"📩 New {SERVICES[kind]} request #{i}. Review with /serviceorders {i}.")


async def quote(m,c,db,args):
    i,price,estimate=parse_quote(args)
    rows=await db("UPDATE studio_orders SET state='quoted',price=%s,estimate=%s WHERE id=%s AND state='pending' RETURNING uid,kind",
                  (price,estimate,i))
    if not rows:
        await m.reply_text("Only pending orders can be quoted. Check /serviceorders.")
        return
    uid,kind=rows[0]
    await m.reply_text(f"✅ Order #{i} quoted: {price} Stars. Estimate: {estimate}.")
    await notify(c.bot,uid,f"💎 Your {SERVICES[kind]} quote #{i} is ready. Price: {price} Stars. Delivery estimate: {estimate}. Open /myservices to accept or cancel.")


async def reject(m,c,db,i):
    rows=await db("UPDATE studio_orders SET state='rejected' WHERE id=%s AND state IN ('pending','quoted') RETURNING uid",(i,))
    if not rows:
        await m.reply_text("Only unpaid orders can be rejected. Check /serviceorders.")
        return
    await m.reply_text(f"Order #{i} rejected before payment.")
    await notify(c.bot,rows[0][0],f"Studio order #{i} was declined before payment. You can contact /support.")


async def deliver(m,c,db,i,admin_uid):
    source=m.reply_to_message
    if not source or getattr(getattr(source,"from_user",None),"id",None)!=admin_uid or not any(getattr(source,x,None) for x in ("text","photo","document","audio","voice","video")):
        await m.reply_text(f"Reply to your own finished text, logo, audio, or file with /servicedeliver {i}. Never deliver credentials in chat.")
        return
    rows=await db("UPDATE studio_orders SET state='delivering' WHERE id=%s AND state='paid' RETURNING uid",(i,))
    if not rows:
        await m.reply_text("Only confirmed paid orders can be delivered. Check /serviceorders.")
        return
    uid=rows[0][0]
    try:
        result=await c.bot.copy_message(chat_id=uid,from_chat_id=m.chat_id,message_id=source.message_id)
    except Exception:
        logging.warning("Studio delivery unavailable")
        await db("UPDATE studio_orders SET state='paid' WHERE id=%s AND state='delivering'",(i,))
        await m.reply_text("Delivery could not be confirmed. Check with the member before retrying; the file may already have arrived.")
        return
    # Record successful Telegram delivery before reporting completion.
    await db("UPDATE studio_orders SET state='delivered',delivered_at=%s,delivery_message_id=%s WHERE id=%s AND state='delivering'",
             (int(time.time()),result.message_id,i))
    await m.reply_text(f"✅ Order #{i} delivered.")
    await notify(c.bot,uid,f"✅ Studio order #{i} delivered. Your finished work is kept in this chat so you can save it. For help use /support.")


async def refund(m,c,db,i):
    rows=await db("UPDATE studio_orders SET state='refund_pending' WHERE id=%s AND state IN ('paid','delivered') AND charge IS NOT NULL RETURNING uid,charge",(i,))
    if not rows:
        await m.reply_text("Refund unavailable or already processing. Review the order and Telegram Stars history.")
        return
    uid,charge=rows[0]
    try:
        ok=await c.bot.refund_star_payment(user_id=uid,telegram_payment_charge_id=charge)
    except Exception:
        ok=False
        logging.warning("Studio refund needs reconciliation")
    if not ok:
        await m.reply_text("Refund not confirmed. Order remains REFUND_PENDING; verify Telegram Stars transaction history before taking any further action.")
        return
    await db("UPDATE studio_orders SET state='refunded' WHERE id=%s AND state='refund_pending'",(i,))
    await m.reply_text(f"✅ Telegram confirmed refund for order #{i}.")
    await notify(c.bot,uid,f"✅ Telegram Stars payment for studio order #{i} was refunded.")


async def command(u,c,db,is_admin,owner):
    if not private(u):
        return
    m,uid=u.effective_message,u.effective_user.id
    cmd=m.text.split()[0].split("@")[0].lower()
    args=c.args or []
    try:
        if cmd=="/studio":
            await menu(m)
        elif cmd=="/botsetup":
            await kind_help(m,"bot")
        elif cmd=="/logomaker":
            await kind_help(m,"logo")
        elif cmd=="/aivoice":
            await kind_help(m,"voice")
        elif cmd=="/myservices":
            await mine(m,db,uid)
        elif cmd=="/serviceorder":
            if args:
                await submit(m,c,db,uid,owner," ".join(args))
            else:
                await menu(m)
        elif cmd in ("/serviceorders","/servicequote","/servicereject","/servicedeliver","/servicerefund"):
            if not is_admin(uid):
                await m.reply_text("Admin only.")
                return
            if cmd=="/serviceorders":
                await list_admin(m,db," ".join(args))
            elif cmd=="/servicequote":
                await quote(m,c,db,args)
            elif cmd=="/servicerefund":
                if len(args)!=2 or args[1]!="CONFIRM":
                    await m.reply_text("Refund the full Stars payment only if appropriate. Example: /servicerefund 12 CONFIRM (replace ID).")
                else:
                    await refund(m,c,db,order_id(args[0]))
            elif len(args)!=1:
                await m.reply_text(f"Example: {cmd} 12\nReplace 12 with the real ID from /serviceorders.")
            elif cmd=="/servicereject":
                await reject(m,c,db,order_id(args[0]))
            else:
                await deliver(m,c,db,order_id(args[0]),uid)
    except ValueError as exc:
        await m.reply_text(str(exc))


async def callback(u,c,db,is_admin):
    if not private(u):
        return
    m,uid=u.effective_message,u.effective_user.id
    parts=u.callback_query.data.split(":")
    if len(parts)<2:
        return
    action=parts[1]
    if action=="menu":
        await menu(m)
    elif action=="mine":
        await mine(m,db,uid)
    elif action=="admin" and is_admin(uid):
        await list_admin(m,db)
    elif len(parts)==3:
        if action=="kind":
            await kind_help(m,parts[2])
            return
        try:
            i=order_id(parts[2])
        except ValueError:
            return
        if action=="cancel":
            rows=await db("UPDATE studio_orders SET state='cancelled' WHERE id=%s AND uid=%s AND state IN ('pending','quoted') RETURNING id",(i,uid))
            await m.reply_text("Unpaid order cancelled." if rows else "Order cannot be cancelled here. Use /paysupport if needed.")
        elif action=="pay":
            rows=await db("SELECT kind,price,estimate FROM studio_orders WHERE id=%s AND uid=%s AND state='quoted'",(i,uid))
            if not rows:
                await m.reply_text("Order unavailable. Check /myservices before paying.")
                return
            kind,price,estimate=rows[0]
            await c.bot.send_invoice(chat_id=uid,title=f"{SERVICES[kind]} • Order #{i}",
                description=f"Manual custom service. Estimated delivery: {estimate}. One-time payment. Support: /paysupport.",
                payload=PREFIX+str(i),provider_token="",currency="XTR",
                prices=[LabeledPrice(SERVICES[kind],price)],start_parameter="studio_"+str(i))


async def checkout(q,db):
    ok=False
    try:
        i=order_id(q.invoice_payload[len(PREFIX):])
        if q.currency=="XTR":
            rows=await db("""UPDATE studio_orders SET state='checkout',checkout_id=%s
                WHERE id=%s AND uid=%s AND price=%s AND charge IS NULL
                AND (state='quoted' OR (state='checkout' AND checkout_id=%s))
                AND NOT EXISTS(SELECT 1 FROM banned_users WHERE uid=%s)
                AND NOT EXISTS(SELECT 1 FROM bot_preferences WHERE id=1 AND maintenance)
                RETURNING id""",(q.id,i,q.from_user.id,q.total_amount,q.id,q.from_user.id))
            ok=bool(rows)
    except Exception:
        logging.warning("Studio checkout validation unavailable")
    await q.answer(ok=ok,error_message=None if ok else "Order unavailable or checkout already started. Use /myservices or /paysupport.")


async def paid(u,c,db,owner):
    p=u.effective_message.successful_payment
    uid=u.effective_user.id
    try:
        i=order_id(p.invoice_payload[len(PREFIX):])
    except ValueError:
        await u.effective_message.reply_text("Studio payment needs review. Use /paysupport.")
        return
    rows=[]
    if p.currency=="XTR":
        rows=await db("""UPDATE studio_orders SET state='paid',charge=%s
            WHERE id=%s AND uid=%s AND price=%s AND state='checkout' AND charge IS NULL RETURNING kind,estimate""",
            (p.telegram_payment_charge_id,i,uid,p.total_amount))
    if rows:
        kind,estimate=rows[0]
        await u.effective_message.reply_text(f"✅ Payment confirmed for {SERVICES[kind]} order #{i}. Admin will prepare your work. Estimated delivery: {estimate}. Track via /myservices.")
        await notify(c.bot,owner,f"⭐ Studio order #{i} paid {p.total_amount} Stars. Review using /serviceorders {i}; deliver manually when ready.")
    else:
        await u.effective_message.reply_text("Payment already processed or needs review. Check /myservices and contact /paysupport if needed.")
