"""JK fresh Mongo-only bot. Legacy Neon service is not imported or contacted."""
import asyncio
import logging
import os
import secrets
import re
import mongo_features as mf
import mongo_stream
import mongo_reels
import mongo_owner
import mongo_group
import mongo_cleanup as mc
import mongo_posts as mp
import koyeb_deploy
from collections import deque
import time
from urllib.parse import urlparse, urlencode
from html import escape
from datetime import datetime
from zoneinfo import ZoneInfo
from search_filters import FILTERS, filter_label
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, LabeledPrice, BotCommand, BotCommandScopeChat, BotCommandScopeAllPrivateChats, BotCommandScopeAllGroupChats
from telegram.error import BadRequest, Forbidden, RetryAfter
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, MessageHandler, PreCheckoutQueryHandler, ChatMemberHandler, ChatJoinRequestHandler, filters
from fresh_store import Store, spelling_candidates
from index_wizard import classify_message, parse_reference, message_id, first_after_skip
from history_index import history_worker, thumbnail_file_id

LOG=logging.getLogger("jk")
RECENT_ERRORS=deque(maxlen=50)
class SafeErrorBuffer(logging.Handler):
    def emit(self,record):
        kind=getattr(record,"jk_error_kind",None) or (type(record.exc_info[1]).__name__ if record.exc_info and record.exc_info[1] else "Warning/Error")
        stage=getattr(record,"jk_error_stage",record.funcName)
        RECENT_ERRORS.append(f"{datetime.now(ZoneInfo('Asia/Kolkata')):%H:%M:%S} IST | {record.levelname} | {stage} | {kind}")
logging.getLogger().addHandler(SafeErrorBuffer(level=logging.WARNING))
from mongo_commands import MEMBER_COMMANDS, ADMIN_COMMANDS, GROUP_COMMANDS, ADMIN_COMMAND_TEXT, memory_snapshot

ADMIN=int(os.environ["ADMIN_ID"])
STORE=None
APK_URL="https://github.com/sunil143786/vip-movie-bot/releases/download/jk-cinema-android-v1.0/JK-Cinema.apk"
STREAM=None
INDEX_LOCK=asyncio.Lock()
SEARCH_SLOTS=asyncio.Semaphore(3)
BATCH_SLOTS=asyncio.Semaphore(2)

async def work(fn,*args):
    return await asyncio.to_thread(fn,*args)

def admin(u):
    return bool(u.effective_user and u.effective_user.id==ADMIN and u.effective_chat.type=="private")

def website_url():
    base=os.getenv("WEBHOOK_URL","").strip().rstrip("/") or os.getenv("KOYEB_PUBLIC_DOMAIN","").strip().rstrip("/")
    return base if base.startswith("https://") else "https://"+base

def transport():
    return "mtproto" if os.getenv("API_ID","").isdigit() and int(os.getenv("API_ID","0"))>0 and os.getenv("API_HASH") else "botapi"

async def authorized(bot,reference):
    chat=await bot.get_chat(reference)
    if chat.type!="channel" or getattr(chat,"has_protected_content",False):
        raise ValueError("Only authorized, unprotected channels can be indexed.")
    member=await bot.get_chat_member(chat.id,bot.id)
    if member.status not in ("administrator","creator"):
        raise ValueError("Make this bot an administrator in the original channel first.")
    return chat

async def start(u,c):
    if u.effective_chat.type!="private":
        await u.effective_message.reply_text("✅ Type a movie or series title directly.",reply_markup=markup([[btn("🎬 MOVIE APP LINK",url=f"https://t.me/{c.bot.username}?start=movieapp",style="success")]]))
        return
    c.user_data.pop("post_input",None)
    uid=u.effective_user.id
    new,referred=await work(mf.register_referral,STORE,uid,c.args[0] if c.args else "")
    if new:c.application.create_task(mf.event_log(c.bot,mf.member_log_text(u.effective_user,c.bot.username,"new",referred=referred)))
    await qualify(c,uid)
    if c.args and c.args[0]=="premium":
        await pay_menu(u,c);return
    if c.args and c.args[0].startswith("post_"):
        query=await work(mp.lookup,STORE,c.args[0][5:])
        if not query:await u.message.reply_text("Post unavailable.");return
        if await mf.access_reason(STORE,c.bot,uid) in ("banned","maintenance"):return
        await search_results(u.message,c,query);return
    if c.args and c.args[0]=="movieapp":
        await movie_app_page(u,c);return
    if c.args and c.args[0].startswith("verify_"):
        verified=await work(mf.complete_verification,STORE,uid,c.args[0][7:])
        if verified is None:await u.message.reply_text("Verification link expired. Use /verify again.")
        else:
            target,expiry=verified
            keys=[[btn("📂 GET FILE" if target.startswith("f_") else "♻️ GET ALL",url=f"https://t.me/{c.bot.username}?start={target}",style="success")]] if target else []
            await u.message.reply_text("✅ VERIFICATION SUCCESSFUL\n\n🔓 Your free access is active.\n⏳ Valid until: "+datetime.fromtimestamp(expiry,ZoneInfo("Asia/Kolkata")).strftime("%d %b %Y, %I:%M %p IST"),reply_markup=markup(keys+[back_panel()]))
            c.application.create_task(mf.event_log(c.bot,mf.member_log_text(u.effective_user,c.bot.username,"verify",expiry=expiry)))
        return
    if c.args and c.args[0].startswith("batch_"):
        token=c.args[0][6:]
        data=c.bot_data.get("pages",{}).get(token)
        if not data or data[0]<=time.monotonic():
            await u.message.reply_text("This result page expired. Search again.")
            return
        reason=await mf.access_reason(STORE,c.bot,uid)
        if reason:
            await gate(u,c,reason,c.args[0]);return
        if BATCH_SLOTS.locked():
            await u.message.reply_text("Please try again shortly.")
            return
        async with BATCH_SLOTS:
            if c.user_data.get("batch_busy"):
                await u.message.reply_text("A batch is already being delivered.")
                return
            c.user_data["batch_busy"]=True
            try:
                skipped=0
                for ident in data[7][:8]:
                    doc=await work(STORE.get_file,ident)
                    if not doc or await mf.access_reason(STORE,c.bot,uid,doc):
                        skipped+=1
                        continue
                    await deliver_file(c,uid,doc)
                    await asyncio.sleep(.4)
                if skipped:await u.message.reply_text(f"{skipped} unavailable or VIP-only files skipped.")
            finally:c.user_data.pop("batch_busy",None)
        return
    if c.args and c.args[0].startswith("f_"):
        value=c.args[0][2:]
        if value.isascii() and value.isdigit() and len(value)==18:
            doc=await work(STORE.get_file,int(value))
            if not doc:
                await u.message.reply_text("File not found in the new catalogue. Search again.")
                return
            reason=await mf.access_reason(STORE,c.bot,uid,doc)
            if reason:
                await gate(u,c,reason,c.args[0]);return
            await work(mf.claim_join,STORE,uid,c.args[0])
            await deliver_file(c,uid,doc)
            return
    await show_home(u,c)

async def qualify(c,uid):
    try:
        ref=await work(mf.qualify_referral,STORE,uid)
        if ref:await c.bot.send_message(ref,"🎁 Referral reward: 1 VIP day added!")
    except Exception:LOG.warning("Referral reward check unavailable")

async def remove_join_notice(u,c):
    if u.effective_chat.type in ("group","supergroup") and not await work(mc.excluded,STORE,u.effective_chat.id):
        try:await u.effective_message.delete()
        except (BadRequest,Forbidden):pass

def search_allowed(c,uid):
    from collections import OrderedDict
    entries=c.bot_data.setdefault("search_spam",OrderedDict())
    now=time.monotonic()
    times=[t for t in entries.pop(uid,[]) if now-t<10]
    allowed=len(times)<8
    if allowed:times.append(now)
    entries[uid]=times
    while len(entries)>3000:entries.popitem(last=False)
    return allowed

async def file_caption(doc):
    policy=await work(mf.settings,STORE)
    template=policy.get("file_caption","{name}")
    return template.replace("{name}",doc["name"]).replace("{size}",size_label(doc.get("file_size",0)))[:1000]

async def deliver_file(c,uid,doc):
    policy=await work(mf.settings,STORE)
    keys=await stream_buttons(uid,doc)
    rows=[list(row) for row in keys.inline_keyboard] if keys else []
    rows.append([btn("⭐ SAVE TO WATCHLIST",f"extra:save:{doc['_id']}")])
    app_row=[btn("📲 Movie App",url=f"https://t.me/{c.bot.username}?start=movieapp")]
    if not policy.get("protect_files",False):
        link=f"https://t.me/{c.bot.username}?start=f_{doc['_id']}"
        app_row.append(btn("🔗 Share File",url="https://t.me/share/url?"+urlencode({"url":link})))
    rows.append(app_row)
    method=c.bot.send_video if doc["kind"]=="video" else c.bot.send_document
    key="video" if doc["kind"]=="video" else "document"
    caption=(await file_caption(doc))[:950]+"\n\n⏳ This message auto-deletes after 10 minutes." if mf.cleanup_policy(policy)[0] else await file_caption(doc)
    sent=await method(chat_id=uid,**{key:doc["file_id"]},caption=caption,reply_markup=markup(rows),protect_content=bool(policy.get("protect_files",False)))
    try:await work(mf.list_add,STORE,uid,"history",doc["_id"])
    except Exception:LOG.warning("File history could not be saved")

async def stream_buttons(uid,doc):
    if not STREAM or not mongo_stream.mtproto_configured():return None
    try:token=await STREAM.issue(uid,doc)
    except Exception:return None
    if not token:return None
    return markup([[btn("▶️ STREAM",url=website_url()+"/watch/"+token,style="success"),btn("⬇️ DOWNLOAD",url=website_url()+"/download/"+token)]])

async def gate(u,c,reason,target=""):
    if reason=="verify":
        await verification(u,c,target);return
    if reason=="vip":
        await panel(u,c,"💎 This file requires VIP.",[[btn("💎 GET VIP","plans",style="success")],back_panel()]);return
    if reason in ("join","join_config"):
        policy=await work(mf.settings,STORE)
        if target:
            data=c.bot_data.get("pages",{}).get(target[6:]) if target.startswith("batch_") else None
            await work(mf.pending_join,STORE,u.effective_user.id,target,tuple(data[7]) if data else ())
        keys=[]
        for cid in mf.fsub_channels(policy):
            link=mf.fsub_link(policy,cid)
            title="CHANNEL"
            try:
                chat=await c.bot.get_chat(cid)
                title=str(chat.title or "CHANNEL")[:35]
                link=link or ("https://t.me/"+chat.username if chat.username else chat.invite_link)
            except Exception:pass
            if link and mf.valid_fsub_link(link):keys.append([btn("👥 JOIN "+title,url=link,style="success")])
        if target:keys.append([btn("✅ CHECK MEMBERSHIP",url=f"https://t.me/{c.bot.username}?start={target}")])
        await panel(u,c,"🔐 Join or send a join request to all required channels.\n📂 Your requested file will resume automatically; no approval needed." if reason=="join" else "Membership check is unavailable. Please try again or contact support.",keys+[back_panel()]);return
    await u.effective_message.reply_text("Service temporarily unavailable." if reason=="maintenance" else "Access is restricted.")

async def fsub_join_request(u,c):
    event=u.chat_join_request
    if event and not event.from_user.is_bot:
        if await work(mf.track_fsub_request,STORE,event.chat.id,event.from_user.id,int(event.date.timestamp())):
            await resume_join_safely(c,event.from_user.id)

async def delreq_command(u,c):
    if not admin(u):return
    m=u.effective_message
    if c.bot_data.get("delreq_running"):
        await m.reply_text("⏳ Pending request reset already running.");return
    c.bot_data["delreq_running"]=True
    cutoff=time.time()
    async def run():
        try:
            r=await mf.reset_fsub_requests(STORE,c.bot,cutoff)
            msg=(f"✅ JOIN REQUEST RESET\n\nDeclined pending requests: {r['reset']}\nAlready resolved: {r['resolved']}\nFailed (kept for retry): {r['failed']}\nChannels without access: {r.get('unavailable_channels',0)}\n\nExisting channel members were not removed.")
            if r["rate_limited"]:msg+="\nTelegram rate limit reached. Wait before running again."
            msg+="\nOnly requests recorded by this bot can be reset."
            await m.reply_text(msg)
        except Exception:
            LOG.warning("Pending join request reset interrupted")
            await m.reply_text("⚠️ Reset interrupted. Run again to retry remaining tracked requests.")
        finally:c.bot_data.pop("delreq_running",None)
    try:
        await m.reply_text("⏳ Resetting recorded pending Force Sub requests. Existing members will stay joined.")
        c.application.create_task(run())
    except BaseException:
        c.bot_data.pop("delreq_running",None)
        raise

async def resume_join_safely(c,uid):
    try:await resume_join(c,uid)
    except Exception:LOG.warning("Automatic Force Sub recovery delayed")

async def resume_join(c,uid):
    pending=await work(STORE.state.find_one,{"_id":"join:"+str(uid),"expire_at":{"$gt":datetime.now(ZoneInfo("UTC"))}})
    if not pending:return
    target=pending["target"]
    doc=await work(STORE.get_file,int(target[2:])) if re.fullmatch(r"f_[0-9]{18}",target) else None
    reason=await mf.access_reason(STORE,c.bot,uid,doc)
    if reason in ("join","join_config","maintenance","banned"):return
    if target.startswith("batch_") and not reason and BATCH_SLOTS.locked():return
    claimed=await work(mf.claim_join,STORE,uid,target)
    if not claimed:return
    if doc and not reason:
        try:await deliver_file(c,uid,doc);return
        except Exception:LOG.warning("Automatic join delivery failed")
    if target.startswith("batch_") and not reason and claimed.get("ids"):
        async with BATCH_SLOTS:
            for ident in claimed["ids"][:8]:
                item=await work(STORE.get_file,ident)
                if not item or await mf.access_reason(STORE,c.bot,uid,item):continue
                try:await deliver_file(c,uid,item)
                except Exception:LOG.warning("Automatic join batch delivery failed");break
                await asyncio.sleep(.4)
        return
    if reason=="verify":
        try:
            link,hours=await mf.verify_link(STORE,c.bot,uid,target)
            if link:
                await c.bot.send_message(uid,verification_text(hours,joined=True),reply_markup=markup(verification_controls(link)),disable_web_page_preview=True)
                return
        except Exception:LOG.warning("Automatic verification prompt unavailable")
    if reason=="vip":
        await c.bot.send_message(uid,"✅ Join request received!\n💎 This file requires VIP.",reply_markup=markup([[btn("💎 GET VIP","plans",style="success")]]))
        return
    await c.bot.send_message(uid,"✅ Join request received / membership checked. Continue to your file.",reply_markup=markup([[btn("📂 CONTINUE",url=f"https://t.me/{c.bot.username}?start={target}")]]))

async def joined_channel(u,c):
    event=u.chat_member
    if not event:return
    member=event.new_chat_member
    uid=member.user.id
    if member.user.is_bot:return
    policy=await work(mf.settings,STORE)
    if event.chat.id not in mf.fsub_channels(policy):return
    # A member change resolves older recorded requests, including departures.
    try:await work(mf.clear_joined_request,STORE,event.chat.id,uid,int(event.date.timestamp()))
    except Exception:LOG.warning("Join request record cleanup delayed")
    if member.status not in ("member","administrator","creator") and not (member.status=="restricted" and member.is_member):return
    await resume_join_safely(c,uid)

async def join_recovery_worker(app):
    from types import SimpleNamespace
    c=SimpleNamespace(bot=app.bot,bot_data=app.bot_data)
    while True:
        await asyncio.sleep(30)
        try:
            for row in await work(mf.pending_join_rows,STORE):
                await work(mf.mark_join_checked,STORE,row)
                uid=int(row["_id"].split(":",1)[1])
                await resume_join_safely(c,uid)
        except asyncio.CancelledError:raise
        except Exception:LOG.warning("Force Sub recovery check delayed")

def verification_text(hours,joined=False):
    prefix="✅ Join request received!\n\n" if joined else ""
    return prefix+f"🔐 JK CINEMA • VERIFICATION\n\nFree access: {hours} hours. Complete the link and return to the bot. Never install unknown apps or share OTPs."

def verification_controls(link):
    return [[btn("♻️ VERIFY NOW",url=link,style="success")],[btn("❓ HOW TO VERIFY","extra:verifyhelp")],[btn("💎 GET VIP","plans"),btn("🎁 FREE TRIAL","extra:trial")],back_panel()]

async def verification(u,c,target=""):
    try:link,hours=await mf.verify_link(STORE,c.bot,u.effective_user.id,target)
    except Exception:
        await panel(u,c,"🔐 Verification link unavailable. Try /verify again or contact support.",[[btn("❓ HOW TO VERIFY","extra:verifyhelp")],[btn("💎 GET VIP","plans")],back_panel()]);return
    if not link:
        keys=[[btn("📂 CONTINUE",url=f"https://t.me/{c.bot.username}?start={target}",style="success")]] if target else []
        await panel(u,c,"✅ Verification is not required or is already valid.",keys+[back_panel()]);return
    await panel(u,c,verification_text(hours),verification_controls(link))

async def verification_help(u,c):
    if u.effective_chat.type!="private":return
    from pathlib import Path
    m=u.effective_message
    caption="🎬 JK • HOW TO VERIFY\nWatch the guide, then use the original Verify Now button. Return to your bot/account after verification. Never click ads, install unknown apps or share passwords or OTPs."
    try:
        with Path(__file__).with_name("verification_guide.mp4").open("rb") as video:
            await m.reply_video(video=video,caption=caption,supports_streaming=True)
    except Exception:
        await m.reply_text(caption+"\nVideo unavailable. Contact support.")

async def pay_menu(u,c):
    c.user_data.pop("receipt_until",None)
    _,enabled=await work(mf.bot_qr,STORE)
    rows=[[btn("📲 BHARATPE QR • MANUAL APPROVAL","pay:rupees",style="success")]] if enabled else [[btn("🧾 BHARATPE RECEIPT / UTR","pay:receipt")]]
    rows.extend([[btn("⭐ TELEGRAM STARS","pay:plans")],
                 [btn("🎟️ Redeem Code","extra:coupon"),btn("👑 My VIP","vipstatus",style="success")],
                 [btn("🎁 Free Trial","extra:trial",style="success")]])
    if enabled:rows.append([btn("🧾 Previous BharatPe receipt / UTR","pay:receipt")])
    rows.append([btn("💬 Payment Help","pay:help"),btn("‹ Back","home")])
    note="📲 BharatPe: manual admin approval.\n" if enabled else "🧾 BharatPe: previous receipt review only.\n"
    await panel(u,c,"👑 𝐕𝐈𝐏 • 𝐏𝐀𝐘𝐌𝐄𝐍𝐓 𝐂𝐋𝐔𝐁\n━━━━━━━━━━━━━━━━\n💎 Verification-free access\n⚡ Premium tools\n\n💳 𝐂𝐇𝐎𝐎𝐒𝐄 𝐏𝐀𝐘𝐌𝐄𝐍𝐓 𝐌𝐄𝐓𝐇𝐎𝐃\n"+note+"⭐ Telegram Stars: automatic activation after confirmed payment.\n\nSelect a method to see available options.",rows)

def plan_rows(plans,kind):
    buttons=[]
    for key,label,days,price in plans:
        symbol="⭐ " if kind=="stars" else "₹"
        caption=f"💎 {days}D · {symbol}{price}"
        style="success" if key=="month" else "primary"
        buttons.append(btn(caption,({"stars":"pay:stars:","botqr":"pay:qr:","inr":"pay:receipt:"}[kind])+key,style=style))
    return [buttons[i:i+2] for i in range(0,len(buttons),2)]

async def rupee_menu(u,c):
    _,enabled=await work(mf.bot_qr,STORE)
    if not enabled:
        await panel(u,c,"BharatPe QR checkout is OFF. For previous payments, submit your receipt. New bot VIP purchases use Telegram Stars.",[[btn("⭐ Telegram Stars","pay:plans")],[btn("🧾 Previous receipt / UTR","pay:receipt")],back_panel("plans")]);return
    c.user_data.pop("receipt_until",None)
    rows=plan_rows(await work(mf.plans,STORE,"inr"),"botqr")
    await panel(u,c,"👑 𝐁𝐇𝐀𝐑𝐀𝐓𝐏𝐄 • 𝐕𝐈𝐏\n━━━━━━━━━━━━━━━━\nChoose a duration to view its QR and exact rupee amount.\n🕒 VIP activates after manual admin approval, not on UTR submission.",rows+[[btn("⭐ Telegram Stars","pay:plans"),btn("💬 Payment Help","pay:help")],[btn("‹ Back to Payment Methods","plans",style="success")]])

async def bot_qr_checkout(u,c,selected):
    if u.effective_chat.type!="private":return
    uid=u.effective_user.id;m=u.effective_message
    if await mf.access_reason(STORE,c.bot,uid) in ("banned","maintenance"):
        await m.reply_text("Checkout unavailable.");return
    existing=await work(mf.bot_quote,STORE,uid)
    if existing and existing["plan"]!=selected:
        await m.reply_text("You have a pending QR quote. If already paid, send the UTR. If not paid, cancel the quote before selecting another plan.",reply_markup=markup([[btn("Cancel unpaid quote","pay:qrcancel"),btn("Payment Help","pay:help")]]));return
    if existing:
        fid,enabled=await work(mf.bot_qr,STORE)
        if not enabled:await m.reply_text("QR checkout is OFF. If already paid, send your UTR.");return
        quote=existing
    else:
        result=await work(mf.create_bot_quote,STORE,uid,selected)
        if not result:await m.reply_text("QR or selected plan unavailable. Use /plans or Payment Help.");return
        fid,quote=result
    c.user_data.pop("receipt_until",None)
    try:
        await m.reply_photo(photo=fid,caption=f"👑 𝐕𝐈𝐏 • 𝐐𝐑 𝐏𝐀𝐘𝐌𝐄𝐍𝐓\n━━━━━━━━━━━━━━━━\n💎 Plan: {quote['days']} days\n💰 Amount: ₹{quote['price']}\n\n1. Check the merchant recipient and pay the exact amount.\n2. Send the actual 12-digit UTR/RRN here (no command needed).\n3. Wait for the admin to verify received funds and approve.\nNever share OTP or UPI PIN.",reply_markup=markup([[btn("💬 Payment Help","pay:help")],[btn("‹ Change Plan","pay:rupees"),btn("Cancel unpaid quote","pay:qrcancel")]]))
    except Exception:
        LOG.warning("Bot payment QR delivery failed")
        await m.reply_text("QR could not be displayed. Do not pay. Contact payment support.")

async def stars_menu(u,c):
    c.user_data.pop("receipt_until",None)
    rows=plan_rows(await work(mf.plans,STORE,"stars"),"stars")
    text="⭐ 𝐓𝐄𝐋𝐄𝐆𝐑𝐀𝐌 𝐒𝐓𝐀𝐑𝐒 • 𝐕𝐈𝐏\n━━━━━━━━━━━━━━━━\nChoose your VIP plan. D = days.\nAutomatic activation after confirmed payment.\nOne-time payment • No automatic renewal."
    if not rows:text+="\n\nPlans currently unavailable. Contact payment support."
    await panel(u,c,text,rows+[[btn("💬 Payment Help","pay:help")],[btn("‹ Back to Payment Methods","plans")]])

async def receipt_menu(u,c,selected=None):
    c.user_data.pop("receipt_until",None)
    if selected:
        row=await work(mf.plan,STORE,"inr",selected)
        if not row:await panel(u,c,"Plan unavailable. Contact support.",[back_panel("pay:receipt")]);return
        key,_,days,price=row
        c.user_data["receipt_until"]=time.monotonic()+600
        c.user_data["receipt_quote"]={"plan":key,"price":price,"days":days}
        await panel(u,c,f"🧾 𝐉𝐊 • 𝐏𝐀𝐘𝐌𝐄𝐍𝐓 𝐑𝐄𝐕𝐈𝐄𝐖\n━━━━━━━━━━━━━━━━\n💎 Previously paid plan: {days} days • ₹{price}\n\nSend the actual 12-digit UTR/RRN from your previous payment. If the original amount differs, contact support. Owner verifies actual received funds before activation. Do not make a new transfer here.",[[btn("💬 Payment Help","pay:help")],back_panel("pay:receipt")])
    else:
        rows=plan_rows(await work(mf.plans,STORE,"inr"),"inr")
        await panel(u,c,"👑 𝐁𝐇𝐀𝐑𝐀𝐓𝐏𝐄 • 𝐕𝐈𝐏\n━━━━━━━━━━━━━━━━\nPrevious payment review only. Select the bot VIP plan you already paid for and submit the actual 12-digit UTR here. No website login required. Do not make a new transfer. New bot VIP purchases use Telegram Stars.",rows+[[btn("📋 MY RECEIPTS","pay:history"),btn("💬 Payment Help","pay:help")],back_panel("plans")])

async def submit_receipt(u,c,value):
    uid=u.effective_user.id;m=u.effective_message
    if not re.fullmatch(r"[0-9]{12}",value):
        await m.reply_text("Send the actual 12-digit UTR/RRN (numbers only).");return
    quote=c.user_data.get("receipt_quote") if c.user_data.get("receipt_until",0)>time.monotonic() else None
    if not quote:quote=await work(mf.bot_quote,STORE,uid)
    if not quote:await receipt_menu(u,c);return
    key=await work(mf.submit_utr,STORE,value,uid,None,quote)
    if not key:
        await m.reply_text("This UTR was already submitted or is invalid. Check Payment Status or contact support.",reply_markup=markup([[btn("📋 MY RECEIPTS","pay:history")]]));return
    c.user_data.pop("receipt_until",None)
    if quote.get("source")=="bot_qr":await work(mf.clear_bot_quote,STORE,uid,quote["quote_id"])
    await mf.notify_receipt(c.bot,ADMIN,key,quote,value,uid)
    await m.reply_text("✅ Receipt submitted • Pending verification. VIP activates only after the owner confirms payment.",reply_markup=markup([[btn("📋 PAYMENT STATUS","pay:history"),btn("💬 PAYMENT HELP","pay:help")],back_panel("plans")]))

async def payment_help(u,c):
    c.user_data.pop("receipt_until",None)
    await panel(u,c,"💳 𝐉𝐊 • 𝐏𝐀𝐘𝐌𝐄𝐍𝐓 𝐇𝐄𝐋𝐏\n━━━━━━━━━━━━━━━━\n⭐ Choose Stars and complete the invoice for new bot VIP.\n🧾 Already paid earlier? Submit the real receipt for manual review.\n👑 Check My VIP for activation or expiry.\nIf payment is deducted but activation fails, contact the owner with the receipt. Never share your PIN or OTP.",[[btn("⭐ TELEGRAM STARS","pay:plans",style="success"),btn("👑 MY VIP","vipstatus")],[btn("🧾 PREVIOUS RECEIPT","pay:receipt"),btn("📋 STATUS","pay:history")],[btn("💬 CONTACT OWNER","support",style="success")],back_panel("plans")])

async def payments_callback(u,c,d):
    uid=u.effective_user.id
    approval=d.startswith(("pay:approve:","pay:reject:","pay:webapprove:","pay:webreject:"))
    chat=u.effective_chat
    approver=mf.can_approve_payment(uid,chat.type,chat.id,ADMIN)
    if approval and not approver:return
    if chat.type!="private" and not (approval and approver):return
    if d=="pay:plans":await stars_menu(u,c)
    elif d=="pay:rupees":await rupee_menu(u,c)
    elif d.startswith("pay:qr:"):await bot_qr_checkout(u,c,d.split(":")[-1])
    elif d=="pay:qrcancel":
        quote=await work(mf.bot_quote,STORE,uid)
        if quote:await work(mf.clear_bot_quote,STORE,uid,quote["quote_id"])
        await rupee_menu(u,c)
    elif d=="pay:receipt":await receipt_menu(u,c)
    elif d=="pay:receipt30":await receipt_menu(u,c,"month")
    elif d.startswith("pay:receipt:"):await receipt_menu(u,c,d.split(":")[-1])
    elif d=="pay:help":await payment_help(u,c)
    elif d=="pay:history":
        c.user_data.pop("receipt_until",None)
        rows=await work(mf.receipt_status,STORE,uid)
        text="📋 PAYMENT STATUS\n\n"+("\n".join(f"₹{r['price']} • {r['days']} days • {r['status'].upper()}" for r in rows) or "No previous receipts submitted.")
        await panel(u,c,text,[[btn("👑 MY VIP","vipstatus"),btn("💬 SUPPORT","pay:help")],back_panel("plans")])
    elif d=="pay:botpreview" and admin(u):await bot_payment_qr(u,c)
    elif d=="pay:webpreview" and admin(u):await payment_qr(u,c)
    elif d=="pay:pending" and admin(u):await pending_receipts(u,c)
    elif d=="pay:webpending" and admin(u):await pending_receipts(u,c,True)
    elif d=="pay:admin" and admin(u):
        await payment_admin(u,c)
    elif d=="pay:stars" or d.startswith("pay:stars:"):
        c.user_data.pop("receipt_until",None)
        if await mf.access_reason(STORE,c.bot,uid) in ("banned","maintenance"):
            await u.effective_message.reply_text("Checkout is unavailable.");return
        order=await work(mf.create_order,STORE,uid,d.split(":")[-1] if d.count(":")==2 else "month")
        if not order:await u.effective_message.reply_text("Plan unavailable. Contact Payment Help.");return
        payload,price,days=order
        await c.bot.send_invoice(chat_id=uid,title=f"JK VIP • {days} days",description="One-time VIP purchase. No automatic renewal.",payload=payload,currency="XTR",prices=[LabeledPrice(f"{days}-day VIP",price)],provider_token="",start_parameter="vip")
    elif approval and approver:
        action,key=d.split(":",2)[1:]
        if not re.fullmatch(r"utr:[a-f0-9]{24}",key):return
        website=action.startswith("web")
        approve=action.endswith("approve")
        row=await work(STORE.state.find_one,{"_id":key})
        # Old approval messages had no scope. Do not approve a website receipt
        # from a bot-receipt button; use /webpayments to refresh old buttons.
        ok=await work(mf.approve_utr if approve else mf.reject_utr,STORE,key,website)
        label="Website VIP" if website else "Bot VIP"
        if ok and u.callback_query:
            try:await u.callback_query.edit_message_reply_markup(reply_markup=None)
            except Exception:pass
        await u.effective_message.reply_text("✅ "+label+" payment "+("approved" if approve else "rejected") if ok else "Request already processed or missing. Use the correct payment list.")
        if ok and row and "uid" in row:
            try:await c.bot.send_message(row["uid"],"💎 VIP ACTIVATED SUCCESSFULLY\n\n✅ Your VIP payment was approved.\nOpen My VIP to check your expiry." if approve else "Payment receipt rejected. Contact support.")
            except Exception:pass

async def payment_admin(u,c):
    if not admin(u):return
    amount=await work(mf.stars_price,STORE)
    fid,enabled=await work(mf.website_qr,STORE)
    botfid,bot_enabled=await work(mf.bot_qr,STORE)
    await panel(u,c,f"⚙️ PAYMENT ADMIN\n\nMonthly Stars price: {amount or 'Not configured'}\nBot QR: {'Configured' if botfid else 'Missing'} • {'ON' if bot_enabled else 'OFF'}\nWebsite QR: {'Configured' if fid else 'Missing'}\nWebsite checkout: {'ON' if enabled else 'OFF'}\n\n/setstars PLAN AMOUNT — Bot Stars prices\n/setwebprice PLAN AMOUNT — Website prices\n/setprice PLAN AMOUNT — Bot rupee prices\n/botpaymentqr — Preview bot QR\n/botcheckout — Bot checkout status and policy warning\n/payments — Bot receipts\n/webpayments — Website receipts\n/paymentqr — Preview website QR\nSend the QR photo with caption /setpaymentqr\n/webcheckout on|off — Website checkout only",[[btn("📋 BOT RECEIPTS","pay:pending",style="success"),btn("📋 WEBSITE RECEIPTS","pay:webpending")],[btn("📲 BOT QR PREVIEW","pay:botpreview"),btn("📲 WEBSITE QR","pay:webpreview")],back_panel("adm:refresh")])

async def payment_qr(u,c):
    if not admin(u):return
    fid,enabled=await work(mf.website_qr,STORE)
    if not fid:
        await u.effective_message.reply_text("Website QR not configured. Send its photo privately with caption /setpaymentqr, preview with /paymentqr, then /webcheckout on.");return
    try:await u.effective_message.reply_photo(fid,caption="Website BharatPe QR • Admin preview only.\nCheckout: "+("ON" if enabled else "OFF")+"\nConfirm the displayed recipient before enabling.",protect_content=True)
    except Exception:await u.effective_message.reply_text("QR unavailable. Send the current QR photo with caption /setpaymentqr.")

async def bot_payment_qr(u,c):
    if not admin(u):return
    fid,enabled=await work(mf.bot_qr,STORE)
    if not fid:
        await u.effective_message.reply_text("Bot QR missing. Send your real merchant QR photo with caption /setbotpaymentqr. Owner preview only.");return
    try:await u.effective_message.reply_photo(fid,caption="Bot BharatPe QR • Admin preview only.\nCheckout: "+("ON" if enabled else "OFF")+"\nConfirm the displayed merchant recipient.",protect_content=True)
    except Exception:await u.effective_message.reply_text("QR unavailable. Send the QR with caption /setbotpaymentqr.")

async def set_bot_payment_qr(u,c):
    if not admin(u):return
    m=u.effective_message
    if not m.photo:return
    file=m.photo[-1]
    if not file.file_size or file.file_size>512*1024:
        await m.reply_text("Upload a QR image smaller than 512 KiB.");return
    await work(mf.set_pref,STORE,{"bot_qr_file_id":file.file_id,"bot_qr_enabled":False})
    await m.reply_text("Bot QR saved. Checkout stays OFF. Preview with /botpaymentqr. See /botcheckout for policy warning.")

async def add_music(u,c):
    if not admin(u):return
    m=u.effective_message;audio=m.audio
    if not audio or getattr(m,"has_protected_content",False):return
    name=audio.file_name or (audio.title or "Track")+".mp3"
    if not mongo_stream.media_type(name,"audio") or not isinstance(audio.file_size,int) or not 0<audio.file_size<=100*1024**2:
        await m.reply_text("Use an authorized audio file (MP3, M4A, OGG, WAV, FLAC), up to 100 MiB.");return
    from mongo_catalog import file_id
    collection=STORE.db["music_"+STORE.files.name.removeprefix("files_")]
    await asyncio.to_thread(collection.update_one,{"_id":file_id(audio.file_unique_id)},{"$set":{"name":name[:200],"title":(audio.title or name)[:180],"artist":(audio.performer or "")[:100],"file_id":audio.file_id,"file_size":audio.file_size,"created":int(time.time())}},upsert=True)
    await m.reply_text("✅ Authorized audio added to the website Music section.")

async def set_payment_qr(u,c):
    if not admin(u):return
    m=u.effective_message
    if not m.photo:return
    file=m.photo[-1]
    if not file.file_size or file.file_size>512*1024:
        await m.reply_text("Upload a QR image smaller than 512 KiB.");return
    await work(mf.set_pref,STORE,{"web_qr_file_id":file.file_id,"web_qr_enabled":False})
    await m.reply_text("Website QR saved. Checkout disabled until you preview with /paymentqr and explicitly enable /webcheckout on.")

async def pending_receipts(u,c,website=False):
    if not admin(u) or u.effective_chat.type!="private":return
    rows=await work(lambda:list(STORE.state.find({"_id":{"$regex":"^utr:"},"status":"pending",**mf.receipt_scope(website)}).sort("created",-1).limit(15)))
    for row in rows:
        await u.effective_message.reply_text(f"🧾 ₹{row['price']} • {row['days']} days • {row.get('uid',row.get('web_user'))}\nUTR: {row['utr']}\nVerify actual received funds first.",reply_markup=markup([[btn("✅ APPROVE",("pay:webapprove:" if website else "pay:approve:")+row["_id"],style="success"),btn("❌ REJECT",("pay:webreject:" if website else "pay:reject:")+row["_id"],style="danger")]]))
    if not rows:await u.effective_message.reply_text("No pending receipts.")

async def precheckout(u,c):
    q=u.pre_checkout_query
    try:ok=await work(mf.claim_checkout,STORE,q.from_user.id,q.invoice_payload,q.total_amount,q.currency,q.id)
    except Exception:ok=False
    await q.answer(ok=ok,error_message=None if ok else "Invalid or expired order; open VIP Plans again.")

async def successful_payment(u,c):
    p=u.effective_message.successful_payment
    uid=u.effective_user.id
    try:ok=await work(mf.settle_stars,STORE,p,uid)
    except Exception:
        LOG.error("Payment settlement failed (no payment secrets logged)")
        await u.effective_message.reply_text("Payment received but activation is pending. Contact /support with your receipt.")
        return
    await u.effective_message.reply_text("💎 VIP ACTIVATED SUCCESSFULLY\n\n✅ Your VIP membership is active.\nOpen My VIP to check your expiry." if ok else "Payment already processed or order unavailable. Check /vipstatus, or contact support with receipt.",reply_markup=markup([[btn("👑 MY VIP","vipstatus",style="success"),btn("💬 PAYMENT HELP","pay:help")]]))
    if ok:c.application.create_task(mf.event_log(c.bot,f"💎 PREMIUM ACTIVATED • #Premium #StarsPayment\nBot account: {uid}\nAmount: {p.total_amount} Stars\n"+mf.log_stamp()))

async def extra_menu(u,c,d):
    if u.effective_chat.type!="private":return
    uid=u.effective_user.id
    if d=="extra:trial":
        ok=await work(mf.trial,STORE,uid)
        await panel(u,c,"🎁 5-minute VIP trial activated!" if ok else "Your one-time trial has already been used.",[back_panel("plans")])
    elif d=="extra:refer":
        row=await work(STORE.users.find_one,{"_id":uid}) or {}
        link=f"https://t.me/{c.bot.username}?start=ref_{uid}"
        await panel(u,c,f"🤝 REFER & EARN\n\nInvite 3 new members who return after 10 minutes to earn 1 VIP day.\nQualified: {row.get('referral_count',0)}\n\n{link}",[back_panel("advanced")])
    elif d=="extra:coupon":
        await panel(u,c,"🎟 Redeem a code with /redeem CODE",[back_panel("advanced")])
    elif d=="extra:request":
        await panel(u,c,"📮 Movie request: /request TITLE\nYour requests: /requests",[back_panel("advanced")])
    elif d=="extra:verify":
        await verification(u,c)
    elif d=="extra:verifyhelp":
        await verification_help(u,c)
    elif d=="extra:request":
        await panel(u,c,"📮 MOVIE REQUEST\n\nSend /request TITLE to request an authorized catalogue title.",[back_panel("advanced")])
    elif d=="extra:coupon":
        await panel(u,c,"🎟 REDEEM COUPON\n\nSend /redeem CODE to activate your valid code.",[back_panel("advanced")])
    elif d in ("extra:watchlist","extra:filehistory"):
        field="watchlist" if d.endswith("watchlist") else "history"
        rows=await work(mf.list_files,STORE,uid,field)
        keys=[]
        for row in rows[:12]:
            line=[btn(row["name"][:50],url=f"https://t.me/{c.bot.username}?start=f_{row['_id']}")]
            if field=="watchlist":line.append(btn("✕",f"extra:unsave:{row['_id']}"))
            keys.append(line)
        await panel(u,c,("⭐ WATCHLIST" if field=="watchlist" else "📂 RECENT FILES")+"\n\n"+("Select a file." if rows else "Nothing saved yet."),keys+[back_panel("advanced")])
    elif d.startswith(("extra:save:","extra:unsave:")):
        value=d.rsplit(":",1)[-1]
        if not re.fullmatch(r"[0-9]{18}",value):return
        ident=int(value)
        if d.startswith("extra:save:"):
            if not await work(STORE.get_file,ident):return
            await work(mf.list_add,STORE,uid,"watchlist",ident)
            await u.effective_message.reply_text("✅ Saved to your /watchlist.")
        else:
            await work(mf.list_remove,STORE,uid,"watchlist",ident)
            await extra_menu(u,c,"extra:watchlist")
    elif d=="extra:coming":
        rows=await work(mf.coming_rows,STORE)
        text="🗓 COMING SOON\n\n"+("\n".join(f"{r['date']} • {r['title']}"+(f" ({r['_id']})" if admin(u) else "") for r in rows) or "No upcoming titles announced.")
        await panel(u,c,text,[back_panel("advanced")])
    elif d=="extra:surprise":
        rows=await work(lambda:list(STORE.files.aggregate([{"$sample":{"size":1}},{"$project":{"name":1,"access":1}}],maxTimeMS=3000)))
        keys=[[btn(rows[0]["name"][:60],url=f"https://t.me/{c.bot.username}?start=f_{rows[0]['_id']}")]] if rows else []
        await panel(u,c,"🎁 SURPRISE PICK\n\n"+("Try this catalogue title." if rows else "No files indexed yet."),keys+[back_panel("advanced")])
    elif d=="extra:recent":
        rows=await work(lambda:list(STORE.files.find({},{"name":1,"access":1}).sort("indexed_at",-1).limit(8)))
        text="🆕 RECENTLY ADDED\n\n"
        keys=[]
        for row in rows:
            keys.append([btn(row["name"][:60],url=f"https://t.me/{c.bot.username}?start=f_{row['_id']}")])
        await panel(u,c,text+("Choose a file." if rows else "No files indexed yet."),keys+[back_panel("advanced")])
    elif d=="extra:history":
        rows=await work(lambda:list(STORE.state.find({"_id":{"$regex":"^request:"},"uid":uid},{"title":1,"status":1}).sort("created",-1).limit(15)))
        await panel(u,c,"📮 MY REQUESTS\n\n"+("\n".join(f"{r['title']} • {r['status']}" for r in rows) or "No requests yet."),[back_panel("advanced")])

async def feature_command(u,c):
    if u.effective_chat.type!="private":return
    uid=u.effective_user.id
    command=u.effective_message.text.split()[0].split("@")[0].lstrip("/")
    args=list(c.args or [])
    m=u.effective_message
    if command in ("watchlist","history","continue","coming","surprise"):
        await extra_menu(u,c,{"watchlist":"extra:watchlist","history":"extra:filehistory","continue":"extra:filehistory","coming":"extra:coming","surprise":"extra:surprise"}[command]);return
    if command=="alerts":
        if args not in ([],["on"],["off"]):await m.reply_text("Use /alerts on|off");return
        if args:await work(STORE.users.update_one,{"_id":uid},{"$set":{"vip_alerts":args==["on"]}},)
        row=await work(STORE.users.find_one,{"_id":uid}) or {}
        await m.reply_text("VIP expiry alerts: "+("ON" if row.get("vip_alerts",True) else "OFF"));return
    if command in ("feedback","tickets"):
        if not args:
            if command=="tickets":
                rows=await work(lambda:list(STORE.state.find({"_id":{"$regex":"^ticket:"},"uid":uid},{"text":1,"status":1}).sort("created",-1).limit(5)))
                await m.reply_text("💬 YOUR SUPPORT TICKETS\n"+("\n".join(f"{r['_id']} • {r['status']}" for r in rows) or "None yet.")+"\n/tickets MESSAGE — open a ticket")
            else:await m.reply_text("Use /feedback MESSAGE")
            return
        try:key=await work(mf.member_feedback,STORE,uid," ".join(args),"feedback" if command=="feedback" else "ticket")
        except ValueError as exc:await m.reply_text(str(exc));return
        if not key:await m.reply_text("Please wait one minute before sending another message.");return
        await m.reply_text("✅ Saved. Reference: "+key)
        c.application.create_task(mf.event_log(c.bot,"💬 JK SUPPORT • #"+("Feedback" if command=="feedback" else "Ticket")+"\n"+key+"\nUser: "+str(uid)+"\n"+" ".join(args)[:500]))
        return
    if command=="verify":await verification(u,c);return
    if command=="vipstatus":await menu_action(u,c,"vipstatus");return
    if command=="refer":await extra_menu(u,c,"extra:refer");return
    if command=="trial":await extra_menu(u,c,"extra:trial");return
    if command in ("requests","myrequests"):await extra_menu(u,c,"extra:history");return
    if command=="redeem":
        ok=bool(args) and await work(mf.coupon_redeem,STORE,uid,args[0].upper())
        await m.reply_text("✅ Code redeemed." if ok else "Invalid or used code. /redeem CODE");return
    if command=="request":
        title=" ".join(args).strip()
        if not 2<=len(title)<=180:await m.reply_text("Use /request TITLE");return
        last=await work(STORE.state.find_one,{"_id":{"$regex":"^request:"},"uid":uid,"created":{"$gt":int(time.time())-60}})
        if last:await m.reply_text("Please wait before submitting another request.");return
        key=await work(mf.new_request,STORE,uid,title)
        try:await c.bot.send_message(ADMIN,f"📮 Movie request {key}\nUser: {uid}\n{title}")
        except Exception:pass
        await m.reply_text("✅ Request saved. /requests to check status.");return
    if command=="utr":
        if not args:await receipt_menu(u,c);return
        if len(args)!=1:await m.reply_text("For an existing receipt: /utr 12-DIGIT-UTR");return
        await submit_receipt(u,c,args[0]);return
    if command in ("paysupport","paymenthelp"):await payment_help(u,c);return
    if command=="starplans":await stars_menu(u,c);return
    if command=="oldpayment":await receipt_menu(u,c);return
    if command=="paymentstatus":await payments_callback(u,c,"pay:history");return
    if command=="paymentqr":await payment_qr(u,c);return
    if command=="botpaymentqr":await bot_payment_qr(u,c);return
    if command in ("payments","webpayments"):await pending_receipts(u,c,command=="webpayments");return
    if not admin(u):return
    try:
        if command in ("ownerpasscode","setownerpasscode","setownercode","webownercode"):
            code=args[0] if args else f"{secrets.randbelow(10**8):08d}"
            await work(mongo_owner.set_code,STORE,code)
            if args:
                try:await m.delete()
                except Exception:pass
            await c.bot.send_message(uid,"🔐 New website owner passcode: "+code+"\nKeep it private. Previous owner sessions are closed.",reply_markup=markup([[btn("👑 OWNER LOGIN",url=website_url()+"/cinema/owner",style="success")]]))
            return
        elif command in ("setwelcome","setcaption","resetwelcome","resetcaption"):
            value=" ".join(args).strip()
            field="welcome_text" if command.endswith("welcome") else "file_caption"
            if command.startswith("reset"):
                await work(STORE.state.update_one,{"_id":"settings"},{"$unset":{field:""}})
            else:
                if not value or len(value)>1000:raise ValueError("Provide text (1–1000 characters)")
                await work(mf.set_pref,STORE,{field:value})
        elif command in ("deleteon","deleteoff","setdelete"):
            if command=="setdelete":
                minutes=int(args[0])
                if not 1<=minutes<=1440:raise ValueError("Minutes: 1–1440")
                await work(mf.set_pref,STORE,{"cleanup_minutes":minutes})
            else:
                await work(mf.set_pref,STORE,{"private_cleanup":command=="deleteon"})
                if command=="deleteoff":await work(STORE.deletes.delete_many,{"kind":"private"})
            enabled,minutes=mf.cleanup_policy(await work(mf.settings,STORE))
            await m.reply_text(f"General chat auto-delete: {'ON' if enabled else 'OFF'} • {minutes} min. Group search remains 10 min.");return
        elif command in ("streamon","streamoff","streamstatus","protecton","protectoff"):
            if command!="streamstatus":
                await work(mf.stream_switch,STORE,"protect_files" if command.startswith("protect") else "stream_enabled",command.endswith("on"))
            policy=await work(mf.settings,STORE)
            stream_on,_=mf.stream_policy(policy)
            await m.reply_text(f"Browser streaming: {'ON' if stream_on else 'OFF'}\nFile protection: {'ON' if policy.get('protect_files') else 'OFF'}\nMedia server configured: {'YES' if STREAM and mongo_stream.mtproto_configured() else 'NO'}")
            return
        elif command in ("pmsearchon","pmsearchoff","fsubon","fsuboff"):
            await work(mf.set_pref,STORE,{"private_search" if command.startswith("pmsearch") else "fsub_enabled":command.endswith("on")})
        elif command=="fsublist":
            policy=await work(mf.settings,STORE)
            env,link,issue=mf.fsub_environment()
            lines=["Force subscription: "+("ON" if policy.get("fsub_enabled",True) else "OFF")]
            if issue:lines.append("⚠️ "+issue)
            for cid in mf.fsub_channels(policy):
                prefix=f"{cid} • "+("Koyeb variables" if cid==env else "Manual")
                try:
                    member=await c.bot.get_chat_member(cid,c.bot.id)
                    status=member.status
                    allowed=status=="creator" or (status=="administrator" and member.can_invite_users)
                    if status not in ("creator","administrator"):prefix+=" • Bot is not admin"
                    else:prefix+=" • Admin OK"
                    prefix+=" • Join requests "+("OK" if allowed else "permission missing")
                    if mf.fsub_link(policy,cid):prefix+=" • Link saved"
                    else:
                        chat=await c.bot.get_chat(cid)
                        prefix+=" • "+("Link available" if chat.username or chat.invite_link else "Invite link missing")
                except Exception:prefix+=" • Telegram access unavailable"
                lines.append(prefix)
            if not mf.fsub_channels(policy):lines.append("No required channels.")
            await m.reply_text("\n".join(lines));return
        elif command in ("verifystages","verifyresetme"):
            if command=="verifystages" and args not in ([],["1"]):raise ValueError("Verification is fixed to one step.")
            if command=="verifyresetme":
                await work(STORE.users.update_one,{"_id":uid},{"$unset":{"verified_until":"","verification":""}})
            await m.reply_text("Verification is one step. VIP unchanged.");return
        elif command=="comingadd":
            key=await work(mf.coming_add,STORE,args[0]," ".join(args[1:]))
            await m.reply_text("✅ Upcoming title added: "+key);return
        elif command=="comingremove":
            if not await work(mf.coming_remove,STORE,args[0]):raise ValueError("Upcoming title not found")
        elif command=="ticketsadmin":
            if len(args)==2 and args[0]=="close" and re.fullmatch(r"ticket:[0-9a-f]{16}",args[1]):
                await work(STORE.state.update_one,{"_id":args[1]},{"$set":{"status":"closed"}})
            rows=await work(lambda:list(STORE.state.find({"_id":{"$regex":"^ticket:"},"status":"open"}).sort("created",-1).limit(5)))
            await m.reply_text("Open tickets\n"+("\n\n".join(f"{r['_id']} • {r['uid']}\n{r['text'][:300]}" for r in rows) or "None.")+"\n/ticketsadmin close ID");return
        elif command=="webfree":
            if args not in ([],["on"],["off"]):raise ValueError("Use /webfree on|off")
            if args:await work(mf.set_pref,STORE,{"web_free_mode":args==["on"]})
            policy=await work(mf.settings,STORE)
            await m.reply_text("Website free access: "+("ON" if policy.get("web_free_mode") else "OFF")+". Bot VIP unchanged.");return
        elif command=="dashboard":
            await m.reply_text("👑 Website owner dashboard",reply_markup=markup([[btn("OPEN OWNER LOGIN",url=website_url()+"/cinema/owner",style="success")]]));return
        elif command in ("verifyon","verifyoff"):
            if command=="verifyon" and not os.getenv("SOFTURL_API","").strip():raise ValueError("Set SOFTURL_API first.")
            hours=int(args[0]) if args else (await work(mf.verification_policy,STORE))[1]
            if not 1<=hours<=168:raise ValueError("Hours: 1–168")
            await work(mf.set_pref,STORE,{"verify_enabled":command=="verifyon","verify_hours":hours})
        elif command=="verifystatus":
            enabled,hours=await work(mf.verification_policy,STORE)
            await m.reply_text(f"Verification: {'ON' if enabled else 'OFF'} • {hours} hours");return
        elif command=="botcheckout":
            fid,enabled=await work(mf.bot_qr,STORE)
            if not args or args==["on"]:
                await m.reply_text("Bot QR checkout: "+("ON" if enabled else "OFF")+"\nTelegram requires Stars for digital goods and may restrict bots using third-party payments. See https://core.telegram.org/bots/payments-stars. Stars checkout is recommended.\n/botcheckout off — disable.\n/botcheckout on confirm — explicit owner acknowledgement of the platform risk.")
                return
            if args==["off"]:
                await work(mf.set_pref,STORE,{"bot_qr_enabled":False})
            elif args==["on","confirm"]:
                if not fid:raise ValueError("Configure and preview bot QR first with /botpaymentqr")
                file=await c.bot.get_file(fid)
                if not file.file_size or file.file_size>512*1024:raise ValueError("QR unavailable or larger than 512 KiB.")
                await work(mf.set_pref,STORE,{"bot_qr_enabled":True})
            else:raise ValueError("Use /botcheckout for help")
        elif command=="webcheckout":
            if len(args)!=1 or args[0].lower() not in ("on","off"):raise ValueError("Use /webcheckout on|off")
            fid,_=await work(mf.website_qr,STORE)
            if args[0].lower()=="on":
                if not fid:raise ValueError("Configure and preview a website QR first.")
                file=await c.bot.get_file(fid)
                if not file.file_size or file.file_size>512*1024:raise ValueError("QR unavailable or larger than 512 KiB.")
            await work(mf.set_pref,STORE,{"web_qr_enabled":args[0].lower()=="on"})
        elif command in ("setstars","setprice","setplans","setwebprice","setwebplans","webprice"):
            kind="stars" if command=="setstars" else "web" if "web" in command else "inr"
            if args:await work(mf.change_prices,STORE,kind,args if len(args)!=1 or kind!="stars" else ["month",args[0]])
            rows=await work(mf.plans,STORE,kind)
            unit="⭐ " if kind=="stars" else "₹"
            await m.reply_text("VIP prices • "+("Telegram Stars" if kind=="stars" else "Website VIP" if kind=="web" else "Previous bot receipt plans")+"\n"+"\n".join(f"{key}: {days} days • {unit}{price}" for key,_,days,price in rows)+"\nUse /"+command+" PLAN PRICE or six prices in order.");return
        elif command in ("ban","unban"):
            target=int(args[0])
            if target==ADMIN:raise ValueError("Cannot ban owner")
            await asyncio.to_thread(STORE.users.update_one,{"_id":target},{"$set":{"banned":command=="ban"}},upsert=True)
        elif command in ("maintenanceon","maintenanceoff"):
            await work(mf.set_pref,STORE,{"maintenance":command=="maintenanceon"})
        elif command in ("fsubadd","fsubremove"):
            cid=int(args[0]);policy=await work(mf.settings,STORE);ids=list(policy.get("fsub",[]))
            env,_,_=mf.fsub_environment()
            if cid==env:raise ValueError("This channel uses Koyeb AUTH_CHANNEL variables. Edit those variables and redeploy.")
            links=dict(policy.get("fsub_links") or {})
            if command=="fsubadd":
                if cid not in ids:ids.append(cid)
                if len(ids)>5:raise ValueError("Maximum 5 manual channels")
                links[str(cid)]=await mf.resolve_fsub(c.bot,cid,args[1] if len(args)>1 else links.get(str(cid)))
            else:
                ids=[i for i in ids if i!=cid];links.pop(str(cid),None)
            await work(mf.set_pref,STORE,{"fsub":ids,"fsub_links":links})
        elif command=="coupon":
            if not await work(mf.coupon_create,STORE,args[0].upper(),int(args[1])):raise ValueError("Invalid or duplicate code")
        elif command=="requestdone":
            key=args[0]
            if not re.fullmatch(r"request:[a-f0-9]{16}",key):raise ValueError("Invalid request ID")
            row=await work(STORE.state.find_one,{"_id":key})
            if not row:raise ValueError("Request not found")
            await work(STORE.state.update_one,{"_id":key},{"$set":{"status":"completed"}})
            try:await c.bot.send_message(row["uid"],"✅ Request completed: "+row["title"])
            except Exception:pass
        elif command in ("webvip","webremovevip","webmembers"):
            accounts=STORE.db["web_accounts_"+STORE.files.name.removeprefix("files_")]
            if command=="webmembers":
                rows=await work(lambda:list(accounts.find({},{"_id":1,"vip_expiry":1}).limit(30)))
                await m.reply_text("Website members (first 30):\n"+("\n".join(r["_id"]+(" • VIP" if r.get("vip_expiry",0)>int(time.time()) else " • Free") for r in rows) or "None"));return
            name=args[0].lower()
            if command=="webvip":
                days=int(args[1])
                if not 1<=days<=3650:raise ValueError("Days 1–3650")
                update=[{"$set":{"vip_expiry":{"$add":[{"$max":[{"$ifNull":["$vip_expiry",0]},int(time.time())]},days*86400]}}}]
            else:update={"$set":{"vip_expiry":0}}
            result=await work(accounts.update_one,{"_id":name},update)
            if not result.matched_count:raise ValueError("Website member not found")
        else:return
        await m.reply_text("✅ Saved in MongoDB.")
    except (ValueError,IndexError) as exc:await m.reply_text("Invalid arguments. "+str(exc)[:100])

def btn(text,action=None,url=None,style="primary"):
    return InlineKeyboardButton(text,callback_data=action,url=url,style=style)

def markup(rows):
    return InlineKeyboardMarkup(rows)

def home_menu(c):
    return markup([
        [btn("👥 ADD GROUP",url=f"https://t.me/{c.bot.username}?startgroup=start",style="success"),btn("💎 GET VIP","plans",style="success")],
        [btn("⚙️ FEATURES","features"),btn("⚡ ADVANCED","advanced")],
        [btn("🎬 JK CINEMA",url=website_url()+"/cinema",style="success"),btn("🎞️ REELS","reelmenu")],
        [btn("ℹ️ ABOUT","about"),btn("💬 SUPPORT","support",style="success")],
    ])

def back_panel(target="home"):
    return [btn("🔙 BACK",target,style="success")]

async def panel(u,c,text,rows,html=False):
    kwargs={"reply_markup":markup(rows),"parse_mode":"HTML" if html else None,"disable_web_page_preview":True}
    m=u.effective_message
    if u.callback_query:
        try:
            await m.edit_text(text,**kwargs)
            return
        except BadRequest as exc:
            if "message is not modified" in str(exc).lower():return
            if getattr(m,"photo",None) and len(text)<=950:
                try:
                    await m.edit_caption(caption=text,reply_markup=markup(rows),parse_mode=kwargs["parse_mode"]);return
                except BadRequest:pass
    await m.reply_text(text,**kwargs)

@mc.keep_welcome
async def show_home(u,c):
    c.user_data.pop("receipt_until",None)
    hour=datetime.now(ZoneInfo("Asia/Kolkata")).hour
    greeting="GOOD MORNING ☀️" if hour<12 else "GOOD AFTERNOON 🌤️" if hour<17 else "GOOD EVENING 🌆" if hour<21 else "GOOD NIGHT 🌙"
    name=escape((u.effective_user.first_name or "Member")[:80])
    vip=await work(mf.active,STORE,u.effective_user.id)
    text=("<blockquote>🚩 <b>जय श्री राम</b> 🚩</blockquote>\n\n"
          f'<b><a href="tg://user?id={u.effective_user.id}">{name}</a>{" 💎" if vip else ""}, <i>{greeting}</i></b>\n\n'
          f'<b>💥 ᴍʏ ɴᴀᴍᴇ ɪs #{escape(c.bot.username)}</b>\n'
          '<b>📚 ɪ ᴘʀᴏᴠɪᴅᴇ ᴍᴏᴠɪᴇs + sᴇʀɪᴇs</b>\n'
          '<b>🌿 sᴇɴᴅ ᴍᴏᴠɪᴇ ɴᴀᴍᴇ &amp; sᴇᴇ ᴍᴀɢɪᴄ</b>\n'
          '<b>🇮🇳 ᴄʀᴇᴀᴛᴇᴅ ʙʏ ᴍʀ ᴊᴋ ❤️🤍</b>')
    settings=await work(mf.settings,STORE)
    if settings.get("welcome_text"):text+="\n\n"+escape(str(settings["welcome_text"])[:220])
    photo=os.getenv("WELCOME_PHOTO_ID","").strip()
    if photo and not u.callback_query:
        try:
            await u.effective_message.reply_photo(photo,caption=text,parse_mode="HTML",has_spoiler=True,reply_markup=home_menu(c))
            return
        except Exception:LOG.warning("Welcome photo unavailable; using text")
    await panel(u,c,text,home_menu(c).inline_keyboard,True)

async def movie_app_page(u,c):
    if u.effective_chat.type!="private":return
    n=await work(STORE.files.estimated_document_count)
    settings=await work(mf.settings,STORE)
    access="Free access" if settings.get("web_free_mode") else "Verification when enabled • VIP access"
    await panel(u,c,f"👑 JK CINEMA CLUB 👑\n\n🎬 Movies + Web Series + Music\n📊 Catalogue files: {n:,}\n\n▶ Online Watch • Direct Download\n✨ Quality • Season & Episode\n⭐ Continue Watching\n💎 {access}",[
        [btn("🌐 OPEN WEBSITE",url=website_url()+"/cinema",style="success")],
        [btn("📲 DOWNLOAD ANDROID APP",url=APK_URL,style="success")],
        [btn("🔄 REFRESH","movieapp:refresh"),btn("🔙 BACK","home")]])

async def admin_panel(u,c):
    if not admin(u):return
    settings=await work(mf.settings,STORE)
    users=await work(STORE.users.estimated_document_count)
    vip=await work(STORE.members.count_documents,{"expiry":{"$gt":int(time.time())}})
    files=await work(STORE.files.estimated_document_count)
    def switch(label,key,default=False):
        return btn(label+": "+("ON" if settings.get(key,default) else "OFF"),"adm:toggle:"+key)
    await panel(u,c,f"🛡️ JK • ADMIN PANEL\n\n👥 Users: {users:,}\n💎 VIP: {vip:,}\n🎬 Files: {files:,}\n⚡ Index: {'Running' if c.bot_data.get('index_running') else 'Idle'}\nDatabase: MongoDB",[
        [btn("🗄️ DATABASE MANAGEMENT","adm:db_page:0",style="success")],
        [btn("📥 INDEX","adm:index"),btn("📊 INDEX STATUS","adm:indexstatus")],
        [btn("🗃️ DB1 / DB2 STATUS","adm:dbstatus")],
        [btn("📢 CREATE POST","adm:post")],
        [switch("🔐 Verification","verify_enabled"),switch("👥 Force Sub","fsub_enabled",True)],
        [switch("🔎 Private Search","private_search",True),switch("🛡️ Protect","protect_files")],
        [switch("▶ Streaming","stream_enabled",True),switch("🧹 Auto Delete","private_cleanup",True)],
        [btn("💳 PAYMENTS","pay:admin"),btn("👑 WEBSITE OWNER",url=website_url()+"/cinema/owner")],
        [btn("🛠 ADMIN COMMANDS","ui:admin"),btn("🔄 REFRESH","adm:refresh")],back_panel("features")])

async def database_page(u,c,page=0):
    if not admin(u):return
    def snapshot():
        total=STORE.channels.count_documents({"active":True})
        pages=max(1,(total+7)//8)
        pg=max(0,min(page,pages-1))
        channels=list(STORE.channels.find({"active":True}).sort("_id",1).skip(pg*8).limit(8))
        counts=[STORE.files.count_documents({"source_channel":r["_id"]},maxTimeMS=5000) for r in channels]
        return total,pages,pg,channels,counts,STORE.files.estimated_document_count(),mf.settings(STORE)
    total,pages,pg,channels,counts,files,settings=await work(snapshot)
    auto=settings.get("auto_index",True)
    lines=["🗄️ DATABASE MANAGEMENT",f"Active channels: {total} | Catalogue files: {files:,}","MongoDB only • Auto Index: "+("ON" if auto else "OFF"),""]
    for r,n in zip(channels,counts):
        lines.append(f"{r.get('title','Channel')[:60]} | {r['_id']} | {n:,} files")
        if r.get("last_auto_at"):
            stamp=datetime.fromtimestamp(r["last_auto_at"],ZoneInfo("Asia/Kolkata")).strftime("%d %b %H:%M")
            lines.append(f"   ↳ Auto index: {r.get('last_auto_status','Unknown')} • {stamp}")
        else:
            lines.append("   ↳ No new video event recorded yet")
    keys=[[btn("➕ Add Channel","adm:db_add"),btn("➖ Remove Channel","adm:db_remove")],
          [btn("🔄 Auto Index: "+("ON" if auto else "OFF"),"adm:db_toggle")],
          [btn("📥 INDEX OLD FILES","adm:index",style="success")]]
    if pages>1:
        nav=[]
        if pg:nav.append(btn("◀️",f"adm:db_page:{pg-1}"))
        if pg+1<pages:nav.append(btn("▶️",f"adm:db_page:{pg+1}"))
        keys.append(nav)
    keys.append([btn("🔄 Refresh",f"adm:db_page:{pg}"),btn("Back","adm:refresh")])
    await panel(u,c,"\n".join(lines),keys)

async def admin_action(u,c,d):
    if not admin(u):return
    if d=="adm:refresh":await admin_panel(u,c)
    elif d=="adm:index":await index_command(u,c,menu=True)
    elif d=="adm:post":await mp.command(STORE,u,c)
    elif d=="adm:indexstatus":await status(u,c)
    elif d=="adm:dbstatus":
        await panel(u,c,await db_status_text(),[[btn("🔄 REFRESH","adm:dbstatus")],back_panel("adm:refresh")])
    elif d.startswith("adm:db_page:"):
        clear_index_wizard(c)
        page=d.rsplit(":",1)[-1]
        if page.isascii() and page.isdigit() and len(page)<=8:await database_page(u,c,int(page))
    elif d=="adm:db_toggle":
        state=await work(mf.settings,STORE)
        await work(mf.set_pref,STORE,{"auto_index":not state.get("auto_index",True)})
        await database_page(u,c)
    elif d in ("adm:db_add","adm:db_remove"):
        clear_index_wizard(c)
        c.user_data["index_wizard"]={"stage":"dbadd" if d.endswith("add") else "dbremove","expires":time.monotonic()+600}
        await panel(u,c,"Send channel ID (-100...) or forward a channel post. Bot must be admin." if d.endswith("add") else "Send channel ID to disable. Already indexed files will be kept.",[[btn("Cancel","adm:db_page:0")]])
    elif d.startswith("adm:toggle:"):
        key=d.rsplit(":",1)[-1]
        defaults={"verify_enabled":False,"fsub_enabled":True,"private_search":True,"protect_files":False,"stream_enabled":True,"private_cleanup":True}
        if key not in defaults:return
        state=await work(mf.settings,STORE)
        enabled=not state.get(key,defaults[key])
        if key=="verify_enabled" and enabled and not os.getenv("SOFTURL_API","").strip():
            await u.effective_message.reply_text("Configure the verification provider first.");return
        if key in ("stream_enabled","protect_files"):await work(mf.stream_switch,STORE,key,enabled)
        else:await work(mf.set_pref,STORE,{key:enabled})
        if key=="private_cleanup" and not enabled:await work(STORE.deletes.delete_many,{"kind":"private"})
        await admin_panel(u,c)

async def menu_action(u,c,d):
    if u.effective_chat.type!="private":return
    if d=="home":
        await show_home(u,c);return
    if d=="plans":
        await pay_menu(u,c);return
    if d=="vipstatus":
        uid=u.effective_user.id
        row=await work(STORE.members.find_one,{"_id":uid})
        expiry=(row or {}).get("expiry",0)
        vip=expiry>int(time.time())
        details=("✅ VIP ACTIVE\nExpires: "+datetime.fromtimestamp(expiry,ZoneInfo("Asia/Kolkata")).strftime("%d %b %Y, %I:%M %p IST")) if vip else "VIP not active."
        await panel(u,c,"💎 VIP CINEMA CLUB\n\n"+details+"\n\nUse GET VIP to view payment options.",
                    [[btn("💎 GET VIP","plans",style="success"),btn("💬 CONTACT SUPPORT","support")],back_panel()]);return
    if d=="features":
        rows=[]
        if admin(u):rows.extend([[btn("🛡️ ADMIN PANEL","adm:refresh",style="success")],[btn("🛠 BOT ADMIN COMMANDS","ui:admin")]])
        rows.extend([[btn("👤 MEMBER COMMANDS","ui:member")],[btn("👥 GROUP COMMANDS","ui:group")],back_panel()])
        await panel(u,c,"⚙️ JK • COMMAND CENTER\n\nChoose a command category.",rows);return
    if d=="advanced":
        await panel(u,c,"⚡ ADVANCED FEATURES\n\nChoose an option.",[
            [btn("🔎 SEARCH","ui:search"),btn("💎 VIP STATUS","vipstatus",style="success")],
            [btn("📊 STATS","about:stats"),btn("🆔 MY ID","ui:myid")],
            [btn("🆕 RECENTLY ADDED","extra:recent"),btn("📮 REQUEST","extra:request")],
            [btn("🎁 FREE TRIAL","extra:trial"),btn("🔐 VERIFY","extra:verify")],
            [btn("🎟 REDEEM","extra:coupon"),btn("📮 MY REQUESTS","extra:history")],
            [btn("🤝 REFER & EARN","extra:refer",style="success")],
            [btn("⭐ WATCHLIST","extra:watchlist"),btn("📂 HISTORY","extra:filehistory")],
            [btn("🗓 COMING SOON","extra:coming"),btn("🎁 SURPRISE","extra:surprise")],
            [btn("💬 SUPPORT","support",style="success")],back_panel()]);return
    if d=="about":
        await panel(u,c,f"👑 JK CINEMA CLUB • ABOUT\n\n🚩 जय श्री राम 🚩\n\n🤖 BOT: @{c.bot.username}\n👨‍💻 OWNER: MR JK ⚡\n🛠 TEAM: JK Support\n🐍 LIBRARY: Python • PTB • Pyrofork\n🗃 DATABASE: MongoDB\n☁️ HOSTING: Koyeb",
            [[btn("📜 DISCLAIMER","about:disclaimer")],[btn("👨‍💻 OWNER SUPPORT","support",style="success"),btn("📊 STATS","about:stats")],back_panel()]);return
    if d=="about:disclaimer":
        await panel(u,c,"📜 JK CINEMA • DISCLAIMER\n\nOnly access content you are authorized to receive. Respect creators' rights. Never share passwords, OTPs or payment PINs.",
                   [[btn("💬 SUPPORT","support",style="success")],back_panel("about")]);return
    if d=="about:stats":
        if admin(u):
            await panel(u,c,await db_status_text(),[back_panel("about")]);return
        n=await work(STORE.files.count_documents,{})
        await panel(u,c,f"📊 JK CINEMA • STATS\n\nIndexed files: {n:,}",[back_panel("about")]);return
    if d=="support":
        await panel(u,c,"💬 JK SUPPORT\n\nContact the owner for account, VIP or catalogue issues.",
            [[btn("👨‍💻 CONTACT OWNER",url="https://t.me/Mr_JkDev",style="success")],back_panel()]);return
    if d=="reelmenu":
        await mongo_reels.reel_menu(u,c);return
    if d=="ui:member":
        await panel(u,c,"👤 MEMBER COMMANDS\n\n"+"\n".join(f"/{key} — {desc}" for key,desc in MEMBER_COMMANDS),[back_panel("features")]);return
    if d=="ui:group":
        await panel(u,c,"👥 GROUP COMMANDS\n\nSend a movie or series name to search.\n/search TITLE — Search files\n\nGROUP ADMIN\n/groupguard on|off — Moderation\n/groupguard activity on|off\n/groupbad add|remove WORD\n/grouptop • /groupinactive\n/groupmod warn|mute|unmute|ban|unban",[back_panel("features")]);return
    if d=="ui:admin" and admin(u):
        await panel(u,c,ADMIN_COMMAND_TEXT,[[btn("👑 WEBSITE OWNER",url=website_url()+"/cinema/owner",style="success")],back_panel("features")]);return
    if d=="ui:search":
        await panel(u,c,"🔎 Send a movie or series name to search.",[back_panel("advanced")]);return
    if d=="ui:myid":
        await panel(u,c,f"🆔 Your Telegram ID: {u.effective_user.id}",[back_panel("advanced")]);return


def size_label(size):
    if not isinstance(size,(int,float)) or size<=0:return ""
    for label,div in (("GB",1024**3),("MB",1024**2),("KB",1024)):
        if size>=div:return f"[{size/div:.1f} {label}] "
    return f"[{size} B] "

def page_controls(token,offset,total,selections,username=None):
    def filt(k,label):
        field=FILTERS[k][0]
        value=selections.get(field,"all")
        if value!="all":
            label=("S"+value.zfill(2) if k=="sn" else "E"+value.zfill(2) if k=="ep" else filter_label(k,value))
        return btn(label,f"sf:{token}:{k}:0")
    rows=[[filt("lg","🌐 Lang"),filt("ql","✨ Quality"),filt("yr","📅 Year")],
          [filt("sn","🍿 Season"),filt("ep","🎬 Episode")]]
    nav=[]
    if offset:nav.append(btn("« Prev",f"pg:{token}:prev"))
    nav.append(btn(f"↪ {offset//8+1}/{max(1,(total+7)//8)}",f"sj:{token}:{(offset//8)//18}",style="success"))
    if offset+8<total:nav.append(btn("Next »",f"pg:{token}:next"))
    rows.append(nav)
    actions=[]
    if total and username:actions.append(btn("📥 Send all",url=f"https://t.me/{username}?start=batch_{token}"))
    actions.append(btn("📲 Movie App",url=f"https://t.me/{username}?start=movieapp" if username else website_url()+"/cinema",style="success"))
    rows.append(actions)
    return rows

def result_parts(filename):
    """Compact visible filename; keep original file ID, title, and technical tags."""
    raw=str(filename or "Untitled").strip()
    ext=re.search(r"(?i)\.(mkv|mp4|avi|mov|webm|m4v|ts|rar|zip|pdf)$",raw)
    fmt=ext.group(1).upper() if ext else ""
    clean=" ".join((raw[:ext.start()] if ext else raw).replace("_"," ").split()).strip(" ._-") or "Untitled"
    marker=re.search(r"(?i)(?<![a-z0-9])(?:2160p|1080p|960p|720p|540p|480p|360p|240p|1440p|4k|2k|HDRip|WEB[ .-]?DL|BluRay|CAMRip)(?![a-z0-9])",clean)
    title=clean[:marker.start()].strip(" ._-") if marker and marker.start()>0 else clean
    meta=clean[marker.start():].strip(" ._-") if marker and title!=clean else ""
    def shorten(value,n):
        return value if len(value)<=n else value[:n-1].rstrip()+"…"
    return shorten(title or clean,105),shorten(meta,75),fmt

def result_text(query,rows,total,offset,username):
    text=f"<b>🔎 RESULTS FOR: {escape(query)}</b>\n{total:,} files\n\n"
    blocks=[]
    for r in rows:
        title,meta,fmt=result_parts(r["name"])
        size=size_label(r.get("file_size")).strip().strip("[]") or "Size unavailable"
        filename=" ".join(v for v in (title,meta,fmt.lower()) if v)
        icon="💎" if r.get("access")=="vip" else "🎬"
        label=f"{icon} {size} • {filename}"
        blocks.append(f'<a href="https://t.me/{username}?start=f_{r["_id"]}"><b>{escape(label)}</b></a>')
    return text+"\n\n".join(blocks) if blocks else text+"No matching files. Change or reset the filters."

async def search_results(m,c,query,offset=0,edit=False,selections=None):
    query=query.strip()[:150]
    if not query:return
    selections=dict(selections or {})
    original=query
    suggestions=[]
    async with SEARCH_SLOTS:
        rows,total=await work(STORE.search,query,offset,selections)
        if not total and not edit and not offset and all(v=="all" for v in selections.values()):
            corrected,suggestions=await work(spelling_candidates,STORE.files,query,m.chat.type in ("group","supergroup"))
            if corrected and corrected!=query.casefold():
                fixed_rows,fixed_total=await work(STORE.search,corrected,0,selections)
                if fixed_rows:query,rows,total=corrected,fixed_rows,fixed_total
    if not rows and not edit and not suggestions:
        if m.chat.type in ("group","supergroup"):return
        await m.reply_text("❌ No files found. Try another movie or series name.")
        return
    now=time.monotonic()
    pages=c.bot_data.setdefault("pages",{})
    for k,v in list(pages.items()):
        if v[0]<now:pages.pop(k,None)
    while len(pages)>=300:pages.pop(next(iter(pages)))
    token=secrets.token_hex(6)
    if rows or edit:
        text=result_text(query,rows,total,offset,c.bot.username)
        if query!=original:text=f"✨ <b>Smart search:</b> {escape(original)} → {escape(query.title())}\n\n"+text
        controls=page_controls(token,offset,total,selections,c.bot.username)
    else:
        text=f"🔎 <b>No exact result for {escape(query)}</b>\n\n✨ Did you mean? Tap the correct title:"
        controls=[[btn(s.title()[:80],f"ss:{token}:{i}")] for i,s in enumerate(suggestions)]
    kwargs={"reply_markup":markup(controls),"parse_mode":"HTML","disable_web_page_preview":True}
    if edit:
        await m.edit_text(text,**kwargs)
        result=m
    else:
        result=await m.reply_text(text,**kwargs)
    pages[token]=(now+600,query,result.chat_id,offset,selections,result.message_id,total,tuple(r["_id"] for r in rows),tuple(suggestions))
    if not edit and m.chat.type in ("group","supergroup"):
        await mc.group_search(STORE,m,result)

async def filter_page(q,c,token,data,kind,page):
    if kind not in FILTERS:return
    values=FILTERS[kind][2]
    page=max(0,min(page,(len(values)-1)//18))
    current=data[4].get(FILTERS[kind][0],"all")
    choices=[btn(("✅ " if v==current else "")+filter_label(kind,v),f"sv:{token}:{kind}:{v}",style="success" if v==current else "primary") for v in values[page*18:page*18+18]]
    rows=[choices[i:i+3] for i in range(0,len(choices),3)]
    nav=[]
    if page:nav.append(btn("≪ PREV",f"sf:{token}:{kind}:{page-1}"))
    if (page+1)*18<len(values):nav.append(btn("NEXT ≫",f"sf:{token}:{kind}:{page+1}"))
    if nav:rows.append(nav)
    rows.append([btn("🔙 BACK",f"pg:{token}:same",style="success")])
    await q.message.edit_reply_markup(reply_markup=markup(rows))

async def search_callback(q,c,d):
    bits=d.split(":")
    if len(bits)<3:return
    action,token=bits[:2]
    data=c.bot_data.get("pages",{}).get(token)
    if not data or data[0]<=time.monotonic() or data[2]!=q.message.chat_id or data[5]!=q.message.message_id:
        return
    query,offset,selections,total=data[1],data[3],data[4],data[6]
    if action=="ss" and len(bits)==3 and bits[2].isdigit() and len(data)>8:
        index=int(bits[2])
        if index<len(data[8]):await search_results(q.message,c,data[8][index],0,True,selections)
    elif action=="pg" and len(bits)==3 and bits[2] in ("next","prev","same"):
        new=max(0,offset+({"next":8,"prev":-8,"same":0}[bits[2]]))
        if new>=total and new!=0:return
        await search_results(q.message,c,query,new,True,selections)
    elif action=="sf" and len(bits)==4 and bits[3].isdigit():
        await filter_page(q,c,token,data,bits[2],int(bits[3]))
    elif action=="sv" and len(bits)==4 and bits[2] in FILTERS and bits[3] in FILTERS[bits[2]][2]:
        selected={**selections,FILTERS[bits[2]][0]:bits[3]}
        await search_results(q.message,c,query,0,True,selected)
    elif action=="sj" and len(bits)==3 and bits[2].isdigit():
        pages=max(1,(total+7)//8)
        p=min(int(bits[2]),(pages-1)//18)
        choices=[btn(str(i+1),f"sp:{token}:{i}",style="success" if i==offset//8 else "primary") for i in range(p*18,min(p*18+18,pages))]
        rows=[choices[i:i+3] for i in range(0,len(choices),3)]
        nav=[]
        if p:nav.append(btn("≪ PREV",f"sj:{token}:{p-1}"))
        if (p+1)*18<pages:nav.append(btn("NEXT ≫",f"sj:{token}:{p+1}"))
        if nav:rows.append(nav)
        rows.append([btn("« First",f"sp:{token}:0"),btn(f"Last » {pages}",f"sp:{token}:{pages-1}")])
        rows.append([btn("🔙 BACK",f"pg:{token}:same",style="success")])
        await q.message.edit_reply_markup(reply_markup=markup(rows))
    elif action=="sp" and len(bits)==3 and bits[2].isdigit():
        new=int(bits[2])*8
        if new<total or new==0:await search_results(q.message,c,query,new,True,selections)

async def search(u,c):
    m=u.effective_message
    if not u.effective_user:return
    if not search_allowed(c,u.effective_user.id):return
    if m.chat.type=="private":await qualify(c,u.effective_user.id)
    policy=await work(mf.settings,STORE)
    if m.chat.type=="private" and not policy.get("private_search",True) and u.effective_user.id!=ADMIN:
        await m.reply_text("Private search is disabled. Use an authorized group.");return
    if u.effective_user.id!=ADMIN and (policy.get("maintenance") or await work(STORE.users.find_one,{"_id":u.effective_user.id,"banned":True})):return
    if m.chat.type in ("group","supergroup") and await work(STORE.channels.find_one,{"_id":m.chat_id,"active":True}):return
    query=" ".join(c.args or []) if m.text and m.text.startswith("/") else (m.text or "")
    if query.strip():await search_results(m,c,query)

def clear_index_wizard(c):
    for key in ("index_wizard","await_index","confirm_index"):c.user_data.pop(key,None)

async def index_prepare(u,c,ref,first,last,access=None):
    if not admin(u):return
    if not 1<=first<=last:raise ValueError("Invalid range")
    chat=await authorized(c.bot,ref)
    if access is None:
        current=await work(STORE.channels.find_one,{"_id":chat.id})
        access=(current or {}).get("access","free")
    if access not in ("free","vip"):raise ValueError("Invalid access")
    previous=await work(STORE.job)
    warning="\nThis replaces the unfinished checkpoint, not saved files." if previous and previous["next_id"]<=previous["last_id"] else ""
    nonce=secrets.token_hex(8)
    c.user_data["index_wizard"]={"stage":"confirm","expires":time.monotonic()+600}
    c.user_data["confirm_index"]=(nonce,chat.id,chat.title,first,last,access,time.monotonic()+600)
    mode="MTProto • fast batch scan" if transport()=="mtproto" else "Bot API • temporary forwards in your private chat; slower"
    await u.effective_message.reply_text(f"Index this channel in MongoDB?\n\nChannel: {chat.title or chat.id}\nLast message ID: {last}\nSkip: {first-1}\nMessages to check: {last-first+1}\nAccess: {access.upper()}{warning}\nMode: {mode}\n\nConfirm you have permission to distribute these files.",
        reply_markup=markup([[btn("✅ YES","ix:"+nonce,style="success")],[btn("❌ CLOSE","ixclose:"+nonce)]]))

async def index_reference(u,c,ref,last):
    chat=await authorized(c.bot,ref)
    c.user_data["index_wizard"]={"stage":"skip","channel":chat.id,"last":last,"expires":time.monotonic()+600}
    await u.effective_message.reply_text(f"Channel: {chat.title or chat.id}\nLast message ID: {last}\n\nSend skip message number.\nExample: 0 starts from the first message. To skip 100 messages, send 100.")

async def index_command(u,c,menu=False):
    if not admin(u):return
    if c.bot_data.get("index_running"):
        await u.effective_message.reply_text("Index already running. Wait or use /indexpause.");return
    clear_index_wizard(c)
    args=[] if menu else list(c.args or [])
    try:
        if args:
            if len(args) in (1,2) and os.getenv("INDEX_CHANNEL") and not args[0].startswith("-"):
                first,last=(1,message_id(args[0])) if len(args)==1 else tuple(message_id(x) for x in args)
                await index_prepare(u,c,int(os.environ["INDEX_CHANNEL"]),first,last)
            elif len(args) in (2,3,4):
                await index_prepare(u,c,int(args[0]),message_id(args[2]) if len(args)>=3 else 1,message_id(args[1]),args[3].lower() if len(args)==4 else None)
            else:raise ValueError()
            return
        reply=getattr(u.effective_message,"reply_to_message",None)
        if reply and not menu:
            try:ref,last=parse_reference(reply)
            except ValueError:pass
            else:
                await index_reference(u,c,ref,last);return
        c.user_data["index_wizard"]={"stage":"reference","expires":time.monotonic()+600}
        await u.effective_message.reply_text("Forward the last message of your authorized channel, or send its Telegram message link.\nExample: https://t.me/c/1234567890/120 (use your own link).\n\nSend /indexcancel to close.")
    except (ValueError,BadRequest,Forbidden):
        await u.effective_message.reply_text("Invalid channel or range. Add bot as channel admin and forward the last post.\n/index -100CHANNEL LAST_ID [FIRST_ID] [free|vip]")

async def index_input(u,c,state):
    if not admin(u):return
    m=u.effective_message
    if state["expires"]<time.monotonic():
        clear_index_wizard(c);await m.reply_text("Request expired. Start again with /index.");return
    stage=state["stage"]
    try:
        if stage=="dbadd":
            try:cid=int((m.text or "").strip())
            except ValueError:cid,_=parse_reference(m)
            chat=await authorized(c.bot,cid)
            current=await work(STORE.channels.find_one,{"_id":chat.id})
            await work(STORE.add_channel,chat.id,chat.title,(current or {}).get("access","free"))
            clear_index_wizard(c)
            await m.reply_text("✅ Channel added. Auto Index handles new files. Use /index for older posts.",reply_markup=markup([[btn("🗄 DATABASE MANAGEMENT","adm:db_page:0")]]))
        elif stage=="dbremove":
            cid=int((m.text or "").strip())
            async with INDEX_LOCK:
                if c.bot_data.get("index_running"):
                    await m.reply_text("Pause or finish the history index first.");return
                await work(STORE.remove_channel,cid)
            clear_index_wizard(c)
            await m.reply_text("✅ Channel disabled. Saved files kept.",reply_markup=markup([[btn("🗄 DATABASE MANAGEMENT","adm:db_page:0")]]))
        elif c.bot_data.get("index_running"):
            clear_index_wizard(c);await m.reply_text("Index already running.");return
        elif stage=="reference":
            ref,last=parse_reference(m)
            await index_reference(u,c,ref,last)
        elif stage=="skip":
            first=first_after_skip(m.text or "",state["last"])
            await index_prepare(u,c,state["channel"],first,state["last"])
        else:await m.reply_text("Tap YES or CLOSE, or use /indexcancel.")
    except (ValueError,BadRequest,Forbidden):
        await m.reply_text(f"Send a whole number from 0 to {state['last']-1}." if stage=="skip" else "Invalid reference. Use an authorized channel post or ID. Bot must be admin.")

async def group_command(u,c):
    await mongo_group.command(STORE,u,c)

async def incoming(u,c):
    if u.effective_chat.type in ("group","supergroup") and await mongo_group.inspect(STORE,u,c):return
    if admin(u) and c.user_data.get("index_wizard"):
        await index_input(u,c,c.user_data["index_wizard"]);return
    if u.effective_message.text:
        if admin(u) and await mp.input_text(STORE,u,c):return
        text=u.effective_message.text.strip()
        if u.effective_chat.type=="private" and re.fullmatch(r"[0-9]{12}",text):
            if c.user_data.get("receipt_until",0)>time.monotonic() or await work(mf.bot_quote,STORE,u.effective_user.id):
                await submit_receipt(u,c,text);return
        if u.effective_chat.type=="private" and mongo_reels.instagram_url(text):
            if await mf.access_reason(STORE,c.bot,u.effective_user.id) in ("banned","maintenance"):return
            await mongo_reels.start_reel_download(u,c,text);return
        await search(u,c)

async def launch(c,record,message=None):
    job=record["job_key"]
    c.bot_data.update(index_running=True,index_stop=False,index_job=job)
    async def ignored(*args,**kwargs):pass
    c.bot_data["resume_task"]=asyncio.create_task(history_worker(c,record["next_id"],record["last_id"],STORE.history_state,
        record["channel"],os.getenv("LOG_CHANNEL_ID",""),record["access"],ADMIN,ignored,job,message,record["transport"],save_catalogue=STORE.write,record_failure=STORE.record_index_failure,include_source_message_id=True))

async def resume(c,m=None,expected_job=None):
    async with INDEX_LOCK:
        if c.bot_data.get("index_running"):
            if m:await m.reply_text("Index already running.")
            return
        old=await work(STORE.job)
        if not old or old["next_id"]>old["last_id"]:
            if m:await m.reply_text("No unfinished index.")
            return
        if expected_job is not None and (old["job_key"]!=expected_job or not old.get("paused")):return
        if not m and (old.get("paused") or not old.get("resume_enabled")):return
        try:await authorized(c.bot,int(old["channel"]))
        except Exception as exc:
            if not m:await work(STORE.record_index_failure,old["job_key"],"Channel check: "+type(exc).__name__)
            raise
        claimed=await work(STORE.claim_resume,old,secrets.token_hex(8),transport(),m is None)
        if claimed:await launch(c,claimed,m)

async def callback(u,c):
    q=u.callback_query
    try:await q.answer()
    except BadRequest:return
    d=q.data or ""
    legacy_pay={"starplans":"pay:plans","payplan:month":"pay:stars","payhelp":"pay:help","oldpayment":"pay:receipt","bharatpe":"pay:rupees","utrplan:month":"pay:receipt30","bharatplan:month":"pay:rupees"}
    if d.startswith(("postpub:","postconfirm:","postchange:","postcancel:")) and admin(u):await mp.callback(STORE,u,c,d)
    elif d in ("movieapp:open","movieapp:refresh"):await movie_app_page(u,c)
    elif d.startswith("adm:"):await admin_action(u,c,d)
    elif d.startswith(koyeb_deploy.PREFIX):await redeploy_callback(u,c)
    elif d.startswith("payplan:"):await payments_callback(u,c,"pay:stars:"+d.split(":")[-1])
    elif d.startswith("utrplan:"):await payments_callback(u,c,"pay:receipt:"+d.split(":")[-1])
    elif d.startswith("bharatplan:"):await payments_callback(u,c,"pay:qr:"+d.split(":")[-1])
    elif d in legacy_pay:await payments_callback(u,c,legacy_pay[d])
    elif d.startswith("pay:"):await payments_callback(u,c,d)
    elif d.startswith("extra:"):await extra_menu(u,c,d)
    elif d in ("home","plans","vipstatus","about","features","advanced","support","reelmenu","about:stats","about:disclaimer") or d.startswith("ui:"):
        await menu_action(u,c,d)
    elif d.startswith(("pg:","sf:","sv:","sj:","sp:","ss:")):
        await search_callback(q,c,d)
    elif admin(u):
        if d.startswith("ixclose:") or d=="ixcancel":
            record=c.user_data.get("confirm_index")
            if record and d!="ixcancel" and record[0]==d.split(":",1)[1]:
                clear_index_wizard(c)
                await q.edit_message_text("Index request closed.")
        elif d.startswith("ix:"):
            record=c.user_data.get("confirm_index")
            if not record or record[0]!=d[3:] or record[6]<time.monotonic():
                await q.message.reply_text("Index request expired. Use /index again.");return
            async with INDEX_LOCK:
                if c.bot_data.get("index_running"):
                    await q.message.reply_text("Index already running.");return
                _,cid,title,first,last,access,_=record
                await authorized(c.bot,cid)
                job=secrets.token_hex(8)
                await work(STORE.add_channel,cid,title,access)
                await work(STORE.new_job,cid,first,last,job,transport(),access)
                clear_index_wizard(c)
                await launch(c,await work(STORE.job),q.message)
        elif d.startswith("ixctl:"):
            _,action,job=d.split(":",2)
            await index_button(c,q.message,action,job)
    elif u.effective_user and u.effective_user.id==ADMIN and str(u.effective_chat.id)==os.getenv("LOG_CHANNEL_ID","") and d.startswith("ixctl:"):
        _,action,job=d.split(":",2)
        await index_button(c,q.message,action,job)

async def index_button(c,m,action,job):
    if action=="resume":
        await resume(c,m,expected_job=job);return
    if action not in ("pause","cancel"):return
    async with INDEX_LOCK:
        old=await work(STORE.job)
        if not old or old["job_key"]!=job or old["next_id"]>old["last_id"]:return
        if c.bot_data.get("index_running") and c.bot_data.get("index_job")==job:
            c.bot_data["index_stop"]=True
            await work(STORE.set_job_control,job,action=="pause")
            await m.reply_text(("Pausing" if action=="pause" else "Cancelling")+" after current batch. Saved files kept.")
        elif action in ("pause","cancel") and (old.get("paused") or old.get("resume_enabled")):
            await work(STORE.set_job_control,job,action=="pause")
            await m.reply_text("Index paused. Saved files kept." if action=="pause" else "Index cancelled. Saved files kept.")

async def index_control(u,c):
    if not admin(u):return
    cmd=u.message.text.split()[0].split("@")[0]
    if cmd=="/indexresume":
        await resume(c,u.message);return
    if cmd=="/indexcancel" and c.user_data.get("index_wizard"):
        clear_index_wizard(c)
        await u.message.reply_text("Index request closed. Saved files kept.");return
    clear_index_wizard(c)
    async with INDEX_LOCK:
        old=await work(STORE.job)
        if old and old["next_id"]<=old["last_id"]:
            c.bot_data["index_stop"]=True
            await work(STORE.set_job_control,old["job_key"],cmd=="/indexpause")
            await u.message.reply_text(("Index pausing. Use /indexresume." if cmd=="/indexpause" else "Index stopped.")+" Saved files remain in MongoDB.")
        else:await u.message.reply_text("No unfinished index.")

async def load_command(u,c):
    if not admin(u):return
    t0,p0=time.monotonic(),time.process_time()
    await asyncio.sleep(.3)
    cpu=100*(time.process_time()-p0)/max(.001,time.monotonic()-t0)
    rss,used,limit=await work(memory_snapshot)
    def mib(n):return f"{n/1024**2:.1f} MiB" if isinstance(n,int) else "Unavailable"
    avail=getattr(SEARCH_SLOTS,"_value",None)
    streams=getattr(getattr(STREAM,"slots",None),"_value",None)
    search=f"{3-avail}/3 active" if isinstance(avail,int) else "Unavailable"
    transfer=f"{mongo_stream.MAX_STREAMS-streams}/{mongo_stream.MAX_STREAMS}" if isinstance(streams,int) else "Unavailable"
    alert="\n⚠️ RAM above 80% of container capacity" if used and limit and used/limit>=.8 else ""
    await u.effective_message.reply_text(f"⚡ JK • LIVE LOAD\n\nCPU (bot process): {cpu:.1f}% of one core\nBot RAM: {mib(rss)}\nContainer RAM: {mib(used)} / {mib(limit)}\nTelegram update queue: {c.application.update_queue.qsize()}\nSearch: {search}\nBrowser transfers: {transfer}\nIndex running: {'YES' if c.bot_data.get('index_running') else 'NO'}\nDatabase: MongoDB only{alert}\n\nSnapshot only; CPU sampled over 0.3 seconds.")

async def status(u,c):
    if not admin(u):return
    # A callback update has no u.message; panel handles callback edits and
    # normal command replies using effective_message.
    running=bool(c.bot_data.get("index_running"))
    try:
        old=await work(STORE.job)
        state="🟢 Running" if running else ("⏳ Auto-retry pending" if old and old.get("resume_enabled") else "⏸ Paused" if old and old.get("paused") else "Stopped / complete")
    except Exception:
        old=None
        state="🟢 Running (checkpoint unavailable)" if running else "Checkpoint unavailable"
    try:
        n=await work(STORE.files.estimated_document_count)
        count=f"{n:,}"
    except Exception:
        count="Unavailable"
    try:
        v=await work(STORE.members.count_documents,{"expiry":{"$gt":int(time.time())}})
    except Exception:
        v="Unavailable"
    job=old or {}
    issue=job.get("last_error")
    next_id=job.get("next_id","-")
    last_id=job.get("last_id","-")
    text=f"📂 JK • INDEX STATUS\n━━━━━━━━━━━━━━\nDatabase: MongoDB\nFiles saved: {count}\nActive VIP: {v}\nStatus: {state}\nNext message: {next_id} / {last_id}"
    if issue:text+="\nLast index issue: "+str(issue)[:160]
    await panel(u,c,text,[[btn("🔄 REFRESH","adm:indexstatus"),btn("🗃️ DB STATUS","adm:dbstatus")],back_panel("adm:refresh")])

async def redeploy_command(u,c):
    if not koyeb_deploy.owner_private(u,ADMIN,False):
        return
    if c.args:
        await u.effective_message.reply_text("Use /deploy without arguments.")
        return
    if not koyeb_deploy.config():
        await u.effective_message.reply_text(
            "⚠️ Redeploy is not configured. Set KOYEB_API_TOKEN as a private Koyeb secret. "
            "KOYEB_SERVICE_ID is provided by Koyeb. Activate the setting with one dashboard deployment.")
        return
    wait=koyeb_deploy.remaining(c.bot_data)
    if wait:
        await u.effective_message.reply_text(f"⏳ A redeploy was requested recently. Wait {wait}s and check Koyeb.")
        return
    nonce=koyeb_deploy.issue(c.user_data)
    await u.effective_message.reply_text(
        "🚀 REDEPLOY BOT?\n\nThis rebuilds the configured Koyeb service. "
        "The bot may briefly be unavailable. Confirm within 60 seconds.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🚀 Confirm Deploy",callback_data=koyeb_deploy.PREFIX+"go:"+nonce)],
            [InlineKeyboardButton("Cancel",callback_data=koyeb_deploy.PREFIX+"cancel:"+nonce)]
        ]))


async def redeploy_callback(u,c):
    if not koyeb_deploy.owner_private(u,ADMIN,False):
        return
    q=u.callback_query
    decision=koyeb_deploy.consume(c.user_data,q.data)
    if decision is None:
        await q.edit_message_text("Confirmation expired or already used. Use /deploy again.")
        return
    if decision=="cancel":
        await q.edit_message_text("❌ Redeploy cancelled.")
        return
    credentials=koyeb_deploy.config()
    if not credentials:
        await q.edit_message_text("⚠️ Redeploy is not configured.")
        return
    if not koyeb_deploy.reserve(c.bot_data):
        await q.edit_message_text("⏳ A redeploy was requested recently. Check Koyeb and wait.")
        return
    await q.edit_message_text("⏳ Sending redeploy request to Koyeb…")
    await mf.event_log(c.bot,"🚀 REDEPLOY REQUEST • #Deploy\n━━━━━━━━━━━━━━━━\nOwner confirmed /deploy\n"+mf.log_stamp())
    result,status=await koyeb_deploy.trigger(credentials)
    if result=="accepted":
        message="✅ Redeploy request accepted by Koyeb. Build is pending; check the dashboard for completion."
    elif result=="uncertain":
        message="⚠️ Koyeb did not confirm the result. Check the dashboard before trying again."
    else:
        message=f"❌ Koyeb rejected redeploy (HTTP {status}). Check the service and API token permissions."
    try:await q.edit_message_text(message)
    finally:await mf.event_log(c.bot,"🚀 DEPLOY STATUS • #Deploy\n"+message+"\n"+mf.log_stamp())

async def logtest_command(u,c):
    if not admin(u):return
    status=await mf.event_log(c.bot,"✅ LOG CHANNEL TEST • #LogTest\n"+mf.log_stamp(),force=True)
    await u.effective_message.reply_text("✅ Log channel test delivered." if status=="OK" else f"⚠️ Log channel test: {status}. Check LOG_CHANNEL_ID and private channel posting permission.")

async def logs_command(u,c):
    if not admin(u):return
    try:
        old=await work(STORE.job)
        issue=(old or {}).get("last_error")
    except Exception as exc:
        issue="Checkpoint read: "+type(exc).__name__
        code=getattr(exc,"code",None)
        if isinstance(code,int):issue+=f" (code {code})"
    await u.effective_message.reply_text("🛠 BOT ERROR LOGS • current run\n\n"+("\n".join(list(RECENT_ERRORS)[-25:]) or "No warnings or errors recorded.")+"\n\nIndex running: "+str(bool(c.bot_data.get("index_running")))+(f"\nLast index issue: {issue}" if issue else ""))
async def db_status_text():
    rows=await work(STORE.database_status)
    lines=["📊 JK CINEMA • DATABASE STATUS",""]
    for row in rows:
        files=f"{row['files']:,}" if row["files"] is not None else "Unavailable"
        storage=f"{row['storage_bytes']/1024**2:.2f} MiB" if row["storage_bytes"] is not None else "Unavailable"
        lines.extend([f"{'🟢' if row['active'] else '🔴'} {row['label']} • {row['mode']}",
                      f"Connection: {'Active' if row['active'] else 'Unavailable'}",
                      f"Indexed files: {files}",f"Database allocated storage: {storage}",""])
    if all(row["files"] is not None for row in rows):
        lines.append(f"Total indexed files: {sum(row['files'] for row in rows):,}")
    else:
        lines.append("Total unavailable (one or more counts failed).")
    if len(rows)==1:lines.append("DB2 not configured.")
    lines.append("File counts are estimates; storage is database data + indexes.")
    return "\n".join(lines)

async def db_status_command(u,c):
    if not admin(u):return
    await u.effective_message.reply_text(await db_status_text())

async def speed_command(u,c):
    if not admin(u):return
    t=time.monotonic()
    try:await work(STORE.db.command,"ping")
    except Exception as exc:
        kind=type(exc).__name__
        code=getattr(exc,"code",None)
        if isinstance(code,int):kind+=f" (code {code})"
        await u.effective_message.reply_text("MongoDB unavailable: "+kind+". Check Atlas and Koyeb.");return
    await u.effective_message.reply_text(f"✅ MongoDB ping: {(time.monotonic()-t)*1000:.0f} ms (request snapshot, not media transfer speed)")
async def members_command(u,c):
    if not admin(u):return
    users=await work(STORE.users.estimated_document_count)
    active=await work(STORE.members.count_documents,{"expiry":{"$gt":int(time.time())}})
    await u.effective_message.reply_text(f"👥 Registered bot users: {users:,}\n💎 Active VIP: {active:,}")
async def website_command(u,c):
    if u.effective_chat.type!="private":return
    cmd=u.effective_message.text.split()[0].split("@")[0].lower()
    if cmd=="/app":
        await movie_app_page(u,c);return
    rows=[[btn("🌐 PUBLIC WEBSITE",url=website_url()+"/cinema",style="success")],[btn("📲 ANDROID APP",url=APK_URL)]]
    if admin(u):rows.insert(0,[btn("👑 OWNER WEBSITE",url=website_url()+"/cinema/owner",style="success")])
    await panel(u,c,"🎬 JK CINEMA CLUB",rows)

async def auto_index_command(u,c):
    if not admin(u):return
    cmd=u.effective_message.text.split()[0].split("@")[0].lower()
    value=cmd=="/autoindexon"
    await work(mf.set_pref,STORE,{"auto_index":value})
    await u.effective_message.reply_text("✅ Auto-index for new channel posts: "+("ON" if value else "OFF")+". Existing files unchanged.")
async def admin_command(u,c):
    if admin(u):await admin_panel(u,c)
async def register_commands(app):
    scope_sets=[(BotCommandScopeAllPrivateChats(),MEMBER_COMMANDS),(BotCommandScopeAllGroupChats(),GROUP_COMMANDS),(BotCommandScopeChat(ADMIN),MEMBER_COMMANDS+ADMIN_COMMANDS)]
    for scope,commands in scope_sets:
        try:await app.bot.set_my_commands([BotCommand(name,desc) for name,desc in commands[:100]],scope=scope)
        except Exception:LOG.warning("Telegram command menu registration unavailable")

async def help_command(u,c):
    def lines(rows):return "\n".join(f"/{key} — {desc}" for key,desc in rows)
    if u.effective_chat.type!="private":
        await u.effective_message.reply_text("👥 JK • GROUP COMMANDS\n\n"+lines(GROUP_COMMANDS));return
    await u.effective_message.reply_text("⚙️ JK • MEMBER COMMANDS\n\n"+lines(MEMBER_COMMANDS))
    if admin(u):await u.effective_message.reply_text("🛡 JK • ADMIN COMMANDS\n\n"+lines(ADMIN_COMMANDS)+"\n/musicadd — Caption on an authorized audio upload for Music\n/setpaymentqr — Caption on website QR photo")
async def guarded_reel(u,c):
    if u.effective_user and await mf.access_reason(STORE,c.bot,u.effective_user.id) in ("maintenance","banned"):return
    await mongo_reels.reel_command(u,c)

async def direct_menu(u,c):
    command=u.effective_message.text.split()[0].split("@")[0].lstrip("/")
    d={"vip":"plans","plans":"plans","features":"features","advanced":"advanced","about":"about","support":"support"}.get(command)
    if d:await menu_action(u,c,d)

async def myid(u,c):
    await u.effective_message.reply_text(str(u.effective_user.id))

async def channels(u,c):
    if not admin(u):return
    await database_page(u,c)

async def channel_remove(u,c):
    if not admin(u):return
    try:
        if len(c.args)!=1:raise ValueError()
        cid=int(c.args[0])
        if c.bot_data.get("index_running"):
            await u.message.reply_text("Pause or finish the history index first.")
            return
        await work(STORE.remove_channel,cid)
        await u.message.reply_text("Channel disabled. Existing files kept.")
    except (ValueError,IndexError):
        await u.message.reply_text("Use /channelremove -100CHANNEL")

async def vip_admin(u,c):
    if not admin(u):return
    try:
        cmd=u.message.text.split()[0].split("@")[0]
        uid=int(c.args[0])
        if uid<=0 or uid>=2**63:raise ValueError()
        if cmd=="/addvip" and len(c.args)==2:
            await work(STORE.grant,uid,int(c.args[1]))
        elif cmd=="/removevip" and len(c.args)==1:
            await work(STORE.revoke,uid)
        else:raise ValueError()
        await u.message.reply_text("VIP updated in MongoDB.")
        c.application.create_task(mf.event_log(c.bot,f"💎 BOT VIP • #Premium\nAccount: {uid}\nOwner action: {cmd}\n"+mf.log_stamp()))
    except (ValueError,IndexError):
        await u.message.reply_text("Use /addvip USER_ID DAYS or /removevip USER_ID.")

async def auto_file(u,c):
    from telegram.error import NetworkError
    from pymongo.errors import AutoReconnect
    m=u.channel_post
    status,media,kind=classify_message(m)
    # Ignore ordinary text posts, but record rejected media in the owner panel.
    if status in ("missing","nonmedia"):return
    cid=m.chat_id
    for attempt in range(3):
        try:
            channel=await work(STORE.active_channel,cid)
            if not channel:return
            if getattr(m,"has_protected_content",False):
                result="Skipped: protected channel content"
            elif status!="supported":
                result="Skipped: not MP4/MKV video"
            else:
                try:
                    await authorized(c.bot,cid)
                except ValueError as exc:
                    result="Error: "+str(exc)[:100]
                else:
                    cap=(m.caption or "").strip()
                    name=getattr(media,"file_name",None) or cap.split("\n",1)[0]
                    if not name:
                        ext=".mkv" if getattr(media,"mime_type","")=="video/x-matroska" else ".mp4"
                        name=f"Video {m.message_id}{ext}"
                    added=await work(STORE.write,[(name,cap,media.file_id,kind,channel.get("access","free"),media.file_unique_id,media.file_size,thumbnail_file_id(media),m.message_id)],cid,int(m.date.timestamp()))
                    result="Saved" if added else "Already indexed"
        except (NetworkError,AutoReconnect) as exc:
            if attempt<2:
                await asyncio.sleep(1+attempt)
                continue
            result="Error: "+type(exc).__name__
        except Exception as exc:
            result="Error: "+type(exc).__name__
        if result.startswith("Error:"):
            LOG.warning("Auto index failed for channel %s: %s",cid,result)
        LOG.info("Auto index channel %s message %s: %s",cid,m.message_id,result)
        try:await work(STORE.record_auto_index,cid,f"{result} • #{m.message_id}")
        except Exception:LOG.warning("Auto index status update failed for channel %s",cid)
        return

async def vip_reminders(app):
    await asyncio.sleep(60)
    while True:
        try:
            for row in await work(mf.vip_reminder_rows,STORE):
                uid=row["_id"]
                if not await work(mf.claim_reminder,STORE,uid,row["expiry"]):continue
                user=await work(STORE.users.find_one,{"_id":uid},{"vip_alerts":1,"banned":1}) or {}
                if user.get("banned") or not user.get("vip_alerts",True):continue
                try:await app.bot.send_message(uid,"⏳ Your VIP expires within 24 hours. Expiry: "+mf.log_stamp(row["expiry"])+". Use /plans to renew.")
                except Exception:LOG.warning("VIP reminder delivery failed")
                await asyncio.sleep(.2)
        except asyncio.CancelledError:raise
        except Exception:LOG.warning("VIP reminder check delayed")
        await asyncio.sleep(600)
async def startup(app):
    try:
        await work(STORE.setup)
        await work(mf.setup,STORE)
    except Exception:
        raise RuntimeError("MongoDB startup failed; check connection and database permissions") from None
    app.bot_data["cleanup_task"]=asyncio.create_task(mc.cleanup(STORE,app))
    app.bot_data["vip_reminder_task"]=asyncio.create_task(vip_reminders(app))
    app.bot_data["join_recovery_task"]=asyncio.create_task(join_recovery_worker(app))
    from types import SimpleNamespace
    await work(STORE.recover_reported_checkpoint)
    app.bot_data["recover_task"]=asyncio.create_task(mc.recover_index(resume,SimpleNamespace(bot=app.bot,bot_data=app.bot_data),continuous=True))
    await register_commands(app)
    env,link,issue=mf.fsub_environment()
    if issue:LOG.warning("Force Subscribe environment configuration invalid")
    if env is not None:
        try:
            config=await work(mf.settings,STORE)
            resolved=await asyncio.wait_for(mf.resolve_fsub(app.bot,env,link or mf.fsub_link(config,env)),timeout=10)
            if not link:
                await work(mf.set_pref,STORE,{"fsub_links":{**(config.get("fsub_links") or {}),str(env):resolved}})
            LOG.info("Force Subscribe environment channel ready")
        except Exception:LOG.warning("Force Subscribe channel setup unavailable; check admin rights and invite link")
    LOG.info("Mongo-only startup ready")

async def shutdown(app):
    if STREAM:await STREAM.close()
    tasks=[app.bot_data.get(k) for k in ("resume_task","cleanup_task","recover_task","vip_reminder_task","join_recovery_task")]
    for t in tasks:
        if t:t.cancel()
    await asyncio.gather(*(t for t in tasks if t),return_exceptions=True)

async def error(u,c):
    LOG.warning("Bot request failed: %s",type(c.error).__name__)
    m=getattr(u,"effective_message",None)
    if m:
        try:await m.reply_text("Service temporarily unavailable. Please try again shortly.")
        except Exception:pass

async def serve(app,base,secret):
    global STREAM
    STREAM=mongo_stream.StreamService(app.bot,STORE,ADMIN)
    # Preserve Koyeb's existing HTTP health-check routes and secret webhook.
    import hmac
    import re
    import signal
    from aiohttp import web
    from telegram import Update
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,256}",secret):
        raise ValueError("Invalid WEBHOOK_SECRET")
    ready=False
    stop=asyncio.Event()
    async def health(request):
        return web.Response(text="OK" if ready else "Starting",status=200 if ready else 503)
    async def hook(request):
        if not hmac.compare_digest(secret,request.headers.get("X-Telegram-Bot-Api-Secret-Token","")):
            raise web.HTTPForbidden()
        if not ready:raise web.HTTPServiceUnavailable()
        try:
            payload=await request.json()
            if not isinstance(payload,dict) or "update_id" not in payload:raise ValueError()
            update=Update.de_json(payload,app.bot)
        except Exception:raise web.HTTPBadRequest() from None
        try:app.update_queue.put_nowait(update)
        except asyncio.QueueFull:raise web.HTTPServiceUnavailable() from None
        return web.Response(text="OK")
    from pymongo.errors import PyMongoError
    @web.middleware
    async def website_errors(request,handler):
        if not (request.path=="/cinema" or request.path.startswith("/cinema/")):
            return await handler(request)
        try:
            return await handler(request)
        except web.HTTPException:
            raise
        except Exception as exc:
            stage=getattr(handler,"__name__","website")
            kind=type(exc).__name__
            code=getattr(exc,"code",None)
            if isinstance(code,int):kind+=f" (code {code})"
            LOG.warning("Website request failed: %s | %s",stage,kind,
                        extra={"jk_error_kind":kind,"jk_error_stage":"website:"+stage})
            unavailable=isinstance(exc,(PyMongoError,TimeoutError))
            # Do not disclose database messages, credentials, file IDs or tracebacks.
            # Do not retry write requests or weaken the existing account checks.
            title="Temporarily unavailable" if unavailable else "Website error"
            body=f"""<!doctype html><html lang="en"><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>JK Cinema • {title}</title></head><body style="background:#101827;color:#f5f0e6;font:16px system-ui;padding:24px"><h1>{title}</h1><p>Please try again shortly. If you submitted a form, check its status before submitting again.</p><a style="color:#f1c86d" href="/cinema">Return to JK Cinema</a></body></html>"""
            return web.Response(text=body,content_type="text/html",status=503 if unavailable else 500,
                                headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff"})
    server=web.Application(client_max_size=2*1024*1024,middlewares=[website_errors])
    for path in ("/health","/healthz"):
        server.router.add_get(path,health)
    server.router.add_post("/telegram",hook)
    from fresh_web import register_routes,register_public_routes
    register_public_routes(server,base,APK_URL,lambda:ready)
    register_routes(server,STORE,app.bot,base,STREAM)
    if mongo_stream.mtproto_configured():
        server.router.add_get("/watch/{token}",STREAM.watch)
        server.router.add_get("/media/{token}",STREAM.transfer)
        server.router.add_get("/media/{token}/video.{ext:mp4|m4v|webm|mkv|mov}",STREAM.transfer)
        server.router.add_get("/download/{token}",STREAM.transfer)
    runner=web.AppRunner(server,access_log=None,shutdown_timeout=5)
    loop=asyncio.get_running_loop()
    for sig in (signal.SIGTERM,signal.SIGINT):
        loop.add_signal_handler(sig,stop.set)
    initialized=False
    try:
        await app.initialize()
        initialized=True
        await startup(app)
        await app.start()
        await runner.setup()
        await web.TCPSite(runner,"0.0.0.0",int(os.getenv("PORT","8000"))).start()
        for attempt in range(5):
            try:
                await app.bot.set_webhook(url=base+"/telegram",secret_token=secret,drop_pending_updates=False,
                    allowed_updates=["message","callback_query","channel_post","pre_checkout_query","chat_member","chat_join_request"])
                break
            except Exception:
                if attempt==4:raise RuntimeError("Webhook registration failed") from None
                await asyncio.sleep(2**attempt)
        ready=True
        LOG.info("Webhook ready")
        await mf.event_log(app.bot,"✅ BOT STARTUP • #BotStartup\n━━━━━━━━━━━━━━━━\n"+mf.log_stamp()+"\nMongoDB initialized • Webhook ready")
        await stop.wait()
    finally:
        ready=False
        await runner.cleanup()
        if app.running:await app.stop()
        await shutdown(app)
        if initialized:await app.shutdown()

def main():
    global STORE
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    STORE=Store()
    app=Application.builder().bot(mc.make_bot(os.environ["BOT_TOKEN"],STORE)).updater(None).update_queue(asyncio.Queue(maxsize=256)).concurrent_updates(8).build()
    app.add_error_handler(error)
    app.add_handler(MessageHandler(filters.UpdateType.MESSAGE & (filters.ChatType.PRIVATE | filters.ChatType.GROUPS),mc.incoming_handler(STORE)),group=-5)
    for names,handler in [("start",start),(["help","commands","allcommands"],help_command),("myid",myid),(["vip","plans","features","advanced","about","support"],direct_menu),(["channels","database","db"],channels),("channelremove",channel_remove),(["search","movies"],search),("index",index_command),(["indexpause","indexstop","indexcancel","indexresume"],index_control),("load",load_command),(["status","indexstatus","mongostatus","mongovipstatus"],status),(["deploy","redeploy"],redeploy_command),("logs",logs_command),("logtest",logtest_command),(["speed","dbhealth"],speed_command),(["dbstatus","db2status"],db_status_command),(["members","users"],members_command),(["website","cinema","app"],website_command),(["autoindexon","autoindexoff"],auto_index_command),("admin",admin_command),(["addvip","removevip"],vip_admin)]:
        app.add_handler(CommandHandler(names,handler))
    app.add_handler(CallbackQueryHandler(callback))
    app.add_handler(ChatMemberHandler(joined_channel,ChatMemberHandler.CHAT_MEMBER))
    app.add_handler(ChatJoinRequestHandler(fsub_join_request))
    app.add_handler(CommandHandler("delreq",delreq_command))
    app.add_handler(PreCheckoutQueryHandler(precheckout))
    async def post(u,c):
        if admin(u):await mp.command(STORE,u,c)
    app.add_handler(CommandHandler("post",post))
    app.add_handler(CommandHandler("reel",guarded_reel))
    app.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS,remove_join_notice))
    app.add_handler(MessageHandler(filters.SUCCESSFUL_PAYMENT,successful_payment))
    app.add_handler(CommandHandler(["verify","verifyon","verifyoff","verifystatus","vipstatus","trial","refer","setstars","setprice","setplans","setwebprice","setwebplans","webprice","ban","unban","maintenanceon","maintenanceoff","fsubadd","fsubremove","coupon","redeem","request","requests","myrequests","requestdone","utr","payments","webpayments","paysupport","paymenthelp","starplans","oldpayment","paymentstatus","paymentqr","botpaymentqr","botcheckout","webcheckout","webvip","webremovevip","webmembers","ownerpasscode","setownerpasscode","setownercode","webownercode","setwelcome","setcaption","resetwelcome","resetcaption","streamon","streamoff","streamstatus","protecton","protectoff","pmsearchon","pmsearchoff","fsubon","fsuboff","fsublist","verifystages","verifyresetme","watchlist","history","continue","coming","surprise","comingadd","comingremove","feedback","tickets","ticketsadmin","webfree","dashboard","deleteon","deleteoff","setdelete","alerts"],feature_command))
    app.add_handler(CommandHandler(["groupguard","groupbad","grouptop","groupinactive","groupmod"],group_command))
    app.add_handler(MessageHandler(filters.UpdateType.MESSAGE & filters.AUDIO & filters.CaptionRegex(r"^/musicadd(?:@\w+)?$"),add_music))
    app.add_handler(MessageHandler(filters.UpdateType.MESSAGE & filters.PHOTO & filters.CaptionRegex(r"^/setpaymentqr(?:@\w+)?$"),set_payment_qr))
    app.add_handler(MessageHandler(filters.UpdateType.MESSAGE & filters.PHOTO & filters.CaptionRegex(r"^/setbotpaymentqr(?:@\w+)?$"),set_bot_payment_qr))
    app.add_handler(MessageHandler(filters.UpdateType.CHANNEL_POST,auto_file),group=-4)
    app.add_handler(MessageHandler(filters.UpdateType.MESSAGE & (filters.TEXT | filters.VIDEO | filters.Document.ALL | filters.PHOTO | filters.AUDIO | filters.VOICE | filters.ANIMATION) & ~filters.COMMAND,incoming))
    base=os.getenv("WEBHOOK_URL","").strip().rstrip("/") or os.getenv("KOYEB_PUBLIC_DOMAIN","").strip().rstrip("/")
    if base and not base.startswith("https://"):base="https://"+base
    if not base or urlparse(base).scheme!="https":raise ValueError("Configure HTTPS WEBHOOK_URL")
    asyncio.run(serve(app,base,os.environ["WEBHOOK_SECRET"]))

if __name__=="__main__":main()
