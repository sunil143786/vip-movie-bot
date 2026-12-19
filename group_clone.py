"""Limited, isolated group-bot factory on the main HTTPS service.

No main catalogue, member database, owner commands or shared payment credentials
are exposed to clones. Each registered bot is operated using its encrypted token.
"""
import asyncio
import base64
import hashlib
import hmac
import logging
import os
import re
import secrets
import time
from html import escape
from urllib.parse import urlsplit

import httpx
from aiohttp import web
from cryptography.fernet import Fernet
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, LabeledPrice

PREFIX = "gc:"
DAYS = (7, 30, 90, 365)
TOKEN_RE = re.compile(r"[1-9][0-9]{5,18}:[A-Za-z0-9_-]{25,100}")
NONCE_RE = re.compile(r"[A-Za-z0-9_-]{43}")
MAX_CLONES = 5
HEADERS = {"Cache-Control":"no-store","Referrer-Policy":"no-referrer","X-Frame-Options":"DENY",
           "X-Content-Type-Options":"nosniff","Content-Security-Policy":"default-src 'none'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'; style-src 'unsafe-inline'"}


def factory_key():
    if os.getenv("CLONE_MODE","").strip().lower() in ("1","true","yes","on"):
        return None
    try:
        key=os.getenv("CLONE_FACTORY_KEY","").strip().encode()
        Fernet(key)
        return key
    except Exception:
        return None


def configured(base):
    return bool(base and os.getenv("WEBHOOK_SECRET","").strip() and factory_key())


def setup(sql):
    for statement in (
        """CREATE TABLE IF NOT EXISTS group_clone_prices (days INTEGER PRIMARY KEY, price INTEGER NOT NULL CHECK(price>=0))""",
        """CREATE TABLE IF NOT EXISTS group_clone_bots (
            uid BIGINT PRIMARY KEY, slot INTEGER UNIQUE NOT NULL, bot_id BIGINT UNIQUE, username TEXT,
            token_cipher TEXT, nonce_hash TEXT UNIQUE, nonce_expiry BIGINT NOT NULL DEFAULT 0,
            expires BIGINT NOT NULL DEFAULT 0, enabled BOOLEAN NOT NULL DEFAULT TRUE, ready BOOLEAN NOT NULL DEFAULT FALSE)""",
        """CREATE TABLE IF NOT EXISTS group_clone_orders (
            payload TEXT PRIMARY KEY, uid BIGINT NOT NULL, bot_id BIGINT NOT NULL, days INTEGER NOT NULL,
            price INTEGER NOT NULL, checkout_id TEXT UNIQUE, charge TEXT UNIQUE,
            created BIGINT NOT NULL, state TEXT NOT NULL DEFAULT 'quoted'
            CHECK(state IN ('quoted','checkout','paid','cancelled')))""",
        """CREATE UNIQUE INDEX IF NOT EXISTS group_clone_one_checkout ON group_clone_orders(uid) WHERE state='checkout'""",
        """CREATE TABLE IF NOT EXISTS group_clone_groups (
            bot_id BIGINT NOT NULL, chat_id BIGINT NOT NULL, channel BIGINT, join_url TEXT, welcome TEXT,
            PRIMARY KEY(bot_id,chat_id))""",
        """CREATE TABLE IF NOT EXISTS group_clone_filters (
            bot_id BIGINT NOT NULL, chat_id BIGINT NOT NULL, keyword TEXT NOT NULL, response TEXT NOT NULL,
            PRIMARY KEY(bot_id,chat_id,keyword))""",
        """CREATE TABLE IF NOT EXISTS group_clone_seen (
            bot_id BIGINT NOT NULL, update_id BIGINT NOT NULL, seen BIGINT NOT NULL,
            PRIMARY KEY(bot_id,update_id))""",
    ):
        sql(statement)
    for days in DAYS:
        sql("INSERT INTO group_clone_prices(days,price) VALUES(%s,0) ON CONFLICT DO NOTHING",(days,))


def button():
    return InlineKeyboardButton("🤖 Create Clone Bot",callback_data=PREFIX+"menu")


def private(u):
    return bool(u.effective_user and u.effective_chat and u.effective_chat.type=="private" and u.effective_chat.id==u.effective_user.id)


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()


def valid_prices(args):
    if len(args)!=4 or any(not re.fullmatch(r"[0-9]{1,5}",v) for v in args):
        raise ValueError("Use four prices in Stars (0 disables a plan).")
    return [int(v) for v in args]


def join_link(url):
    if len(url)>200 or any(not c.isprintable() or c.isspace() for c in url):
        return False
    try:
        u=urlsplit(url)
        return u.scheme=="https" and u.netloc=="t.me" and not u.query and not u.fragment and bool(re.fullmatch(r"/(?:[A-Za-z][A-Za-z0-9_]{3,31}|\+[A-Za-z0-9_-]{5,}|joinchat/[A-Za-z0-9_-]{5,})",u.path))
    except ValueError:
        return False


class ApiError(Exception):
    pass


class Factory:
    def __init__(self,db,base,key,main_id,main_bot=None):
        self.db=db
        self.base=base
        self.cipher=Fernet(key)
        self.secret=base64.urlsafe_b64decode(key)
        self.main_id=main_id
        self.main_bot=main_bot
        self.http=httpx.AsyncClient(timeout=7,limits=httpx.Limits(max_connections=12),follow_redirects=False,trust_env=False)
        self.enroll_lock=asyncio.Lock()
        self.inflight=asyncio.Semaphore(4)
        self.last_response={}

    async def close(self):
        await self.http.aclose()

    def hook_secret(self,bot_id):
        return hmac.new(self.secret,f"group-clone-hook:{bot_id}".encode(),hashlib.sha256).hexdigest()

    def hook_url(self,bot_id):
        return self.base+"/group-clone/hook/"+str(bot_id)

    async def api(self,token,method,**data):
        # Tokens appear only in Telegram's official Bot API request path. Never
        # print request URLs, raw exceptions, responses or submitted passwords.
        try:
            r=await self.http.post("https://api.telegram.org/bot"+token+"/"+method,json=data)
            value=r.json()
            if not r.is_success or not value.get("ok"):
                raise ApiError()
            return value["result"]
        except Exception:
            raise ApiError("Telegram request failed") from None

    async def issue_link(self,uid):
        nonce=secrets.token_urlsafe(32)
        now=int(time.time())
        async with self.enroll_lock:
            await self.db("DELETE FROM group_clone_bots WHERE bot_id IS NULL AND nonce_expiry<%s",(now,))
            old=await self.db("SELECT bot_id FROM group_clone_bots WHERE uid=%s",(uid,))
            if old:
                if old[0][0] is not None:
                    return None
                await self.db("UPDATE group_clone_bots SET nonce_hash=%s,nonce_expiry=%s WHERE uid=%s AND bot_id IS NULL",(digest(nonce),now+600,uid))
            else:
                rows=await self.db("""INSERT INTO group_clone_bots(uid,slot,nonce_hash,nonce_expiry)
                    SELECT %s,s,%s,%s FROM generate_series(1,%s) s
                    WHERE NOT EXISTS(SELECT 1 FROM group_clone_bots b WHERE b.slot=s)
                    ORDER BY s LIMIT 1 ON CONFLICT DO NOTHING RETURNING uid""",(uid,digest(nonce),now+600,MAX_CLONES))
                if not rows:
                    return None
        return self.base+"/group-clone/connect/"+nonce

    def webpage(self,message,form=False):
        content="<h1>Connect your group bot</h1><p>"+escape(message)+"</p>"
        if form:
            content+=('<form method="post"><p>Use a NEW bot you own. Do not use the main bot or a token already connected elsewhere.</p>'
                      '<label>BotFather token <input name="token" type="password" required autocomplete="off" maxlength="120"></label>'
                      '<p><label><input type="checkbox" name="approve" value="yes" required> I own this bot and authorize encrypted storage of its token and a webhook on this server.</label></p>'
                      '<button type="submit">Connect my bot</button></form>')
        return web.Response(text='<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Connect bot</title><style>body{font:16px system-ui;max-width:34rem;margin:3rem auto;padding:0 1rem;background:#111827;color:#f8fafc}input,button{font:inherit;padding:.6rem;margin-top:.5rem;max-width:100%}button{background:#22c55e;border:0;border-radius:7px}</style>'+content+"</html>",
                            content_type="text/html",headers=HEADERS)

    async def connect(self,request):
        nonce=request.match_info["nonce"]
        if not NONCE_RE.fullmatch(nonce):
            return self.webpage("Invalid or expired link.")
        found=await self.db("SELECT uid FROM group_clone_bots WHERE nonce_hash=%s AND nonce_expiry>%s AND bot_id IS NULL",(digest(nonce),int(time.time())))
        if not found:
            return self.webpage("Link expired or already used. Open /clonebot in the main bot.")
        if request.method=="GET":
            return self.webpage("This one-use setup page expires in 10 minutes.",True)
        if request.content_length is None or request.content_length>4096:
            return self.webpage("Invalid form.")
        form=await request.post()
        token=str(form.get("token","")).strip()
        if form.get("approve")!="yes" or not TOKEN_RE.fullmatch(token):
            return self.webpage("Enter a valid new BotFather token and confirm authorization.",True)
        async with self.enroll_lock:
            try:
                me=await self.api(token,"getMe")
                bot_id=int(me["id"])
                username=str(me["username"])
                if bot_id==self.main_id or bot_id!=int(token.split(":")[0]) or not re.fullmatch(r"[A-Za-z0-9_]{5,32}",username):
                    return self.webpage("Use a different new bot.",True)
                info=await self.api(token,"getWebhookInfo")
                if info.get("url"):
                    return self.webpage("This bot already has a webhook. Use a fresh bot; the existing webhook was not changed.",True)
                conflict=await self.db("SELECT 1 FROM group_clone_bots WHERE bot_id=%s",(bot_id,))
                if conflict:
                    return self.webpage("That bot is already registered.")
                rows=await self.db("""UPDATE group_clone_bots SET bot_id=%s,username=%s,token_cipher=%s,
                    nonce_hash=NULL,nonce_expiry=0 WHERE nonce_hash=%s AND nonce_expiry>%s AND bot_id IS NULL RETURNING uid""",
                    (bot_id,username,self.cipher.encrypt(token.encode()).decode(),digest(nonce),int(time.time())))
                if not rows:
                    return self.webpage("Link was already used.")
                # Record token before installing the webhook so a restart or API
                # failure can be repaired with an explicit private retry.
                ready=await self.activate_webhook(rows[0][0])
                if not ready:
                    return self.webpage("Bot @"+username+" registered, but the connection is not ready. Open /clone and tap Retry Connection. No payment has been taken.")
                if self.main_bot:
                    try:
                        await self.main_bot.send_message(rows[0][0],
                            f"✅ @{username} connected!\n\nYour group clone is ready for plan selection. No payment has been taken.",
                            reply_markup=InlineKeyboardMarkup([
                                [InlineKeyboardButton("Choose Clone Plan",callback_data=PREFIX+"menu")],
                                [InlineKeyboardButton("Open My Bot",url="https://t.me/"+username)],
                            ]))
                    except Exception:
                        logging.warning("Clone confirmation notification unavailable")
                return self.webpage("Success! @"+username+" is connected. Return to the main bot to choose its plan. No payment has been taken.")
            except Exception:
                logging.warning("Clone enrollment needs review")
                return self.webpage("Setup could not be completed. Return to /clonebot; if registered, use Retry Connection. No payment has been taken.")

    async def activate_webhook(self,uid):
        rows=await self.db("SELECT bot_id,token_cipher FROM group_clone_bots WHERE uid=%s AND bot_id IS NOT NULL",(uid,))
        if not rows:
            return False
        bot_id,cipher=rows[0]
        token=self.cipher.decrypt(cipher.encode()).decode()
        info=await self.api(token,"getWebhookInfo")
        if info.get("url") and info["url"].rstrip("/")!=self.hook_url(bot_id):
            return False
        await self.api(token,"setWebhook",url=self.hook_url(bot_id),secret_token=self.hook_secret(bot_id),
                       max_connections=1,allowed_updates=["message"],drop_pending_updates=False)
        await self.db("UPDATE group_clone_bots SET ready=TRUE WHERE uid=%s AND bot_id=%s",(uid,bot_id))
        return True

    async def release(self,uid):
        # Expired or unpaid only. Never silently take away purchased time.
        async with self.enroll_lock:
            rows=await self.db("SELECT bot_id,token_cipher,expires FROM group_clone_bots WHERE uid=%s",(uid,))
            if not rows or rows[0][2]>int(time.time()):
                return False
            bot_id,cipher,_=rows[0]
            if bot_id:
                await self.db("UPDATE group_clone_orders SET state='cancelled' WHERE uid=%s AND state='quoted'",(uid,))
                pending=await self.db("SELECT 1 FROM group_clone_orders WHERE uid=%s AND state='checkout'",(uid,))
                if pending:
                    return False
                try:
                    token=self.cipher.decrypt(cipher.encode()).decode()
                    info=await self.api(token,"getWebhookInfo")
                    if info.get("url","").rstrip("/")==self.hook_url(bot_id):
                        await self.api(token,"deleteWebhook",drop_pending_updates=False)
                except Exception:
                    # Keep the encrypted record for support if removal is uncertain.
                    return False
                await self.db("DELETE FROM group_clone_filters WHERE bot_id=%s",(bot_id,))
                await self.db("DELETE FROM group_clone_groups WHERE bot_id=%s",(bot_id,))
                await self.db("DELETE FROM group_clone_seen WHERE bot_id=%s",(bot_id,))
            await self.db("DELETE FROM group_clone_bots WHERE uid=%s AND expires<=%s",(uid,int(time.time())))
            return True

    async def hook(self,request):
        value=request.match_info["bot_id"]
        if not re.fullmatch(r"[1-9][0-9]{5,18}",value):
            raise web.HTTPForbidden()
        bot_id=int(value)
        supplied=request.headers.get("X-Telegram-Bot-Api-Secret-Token","")
        if not hmac.compare_digest(supplied,self.hook_secret(bot_id)):
            raise web.HTTPForbidden()
        try:
            update=await request.json()
            update_id=update["update_id"]
            message=update.get("message")
            if type(update_id)!=int or not isinstance(message,dict):
                return web.Response(text="OK")
            rows=await self.db("SELECT uid,token_cipher,expires,enabled,username FROM group_clone_bots WHERE bot_id=%s AND ready",(bot_id,))
            if not rows:
                return web.Response(text="OK")
            owner,cipher,expiry,enabled,username=rows[0]
            sender=message.get("from") or {}
            if sender.get("is_bot") or not sender.get("id"):
                return web.Response(text="OK")
            token=self.cipher.decrypt(cipher.encode()).decode()
            async with self.inflight:
                seen=await self.db("INSERT INTO group_clone_seen(bot_id,update_id,seen) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING RETURNING update_id",(bot_id,update_id,int(time.time())))
                if seen:
                    await self.handle(token,bot_id,owner,expiry,enabled,message,username)
            if update_id%500==0:
                await self.db("DELETE FROM group_clone_seen WHERE bot_id=%s AND seen<%s",(bot_id,int(time.time())-172800))
        except Exception:
            logging.warning("Clone webhook update could not be completed")
        return web.Response(text="OK")

    async def handle(self,token,bot_id,owner,expiry,enabled,m,username=""):
        chat=m["chat"];chat_id=int(chat["id"]);uid=int(m["from"]["id"])
        text=str(m.get("text") or "").strip()
        if text.startswith("/") and "@" in text.split()[0] and text.split()[0].split("@",1)[1].casefold()!=username.casefold():
            return
        cmd=text.split()[0].split("@")[0].lower() if text.startswith("/") else ""
        args=text.partition(" ")[2].strip()
        async def say(msg,**kw):
            await self.api(token,"sendMessage",chat_id=chat_id,text=msg,**kw)
        active=enabled and expiry>int(time.time())
        if chat["type"]=="private":
            if uid==owner and cmd in ("/start","/help","/status"):
                await say(("✅ Your clone is active." if active else "Your clone subscription is inactive. Open the main bot /clonebot.")
                          +"\nAdd this bot as admin to your own group. In that group use /clonegroup and /clonehelp.")
            return
        if chat["type"] not in ("group","supergroup") or not active:
            return
        rows=await self.db("SELECT channel,join_url,welcome FROM group_clone_groups WHERE bot_id=%s AND chat_id=%s",(bot_id,chat_id))
        if uid==owner and cmd in ("/clonegroup","/clonehelp","/setforsub","/forsuboff","/addfilter","/delfilter","/filters","/setwelcome","/welcomeoff","/clonegroupoff"):
            # The clone owner must ALSO be an administrator in the actual group.
            member=await self.api(token,"getChatMember",chat_id=chat_id,user_id=uid)
            if member.get("status") not in ("creator","administrator"):
                return
            if cmd=="/clonehelp":
                await say("🤖 GROUP CLONE SETTINGS\n/clonegroup — enable here\n/setforsub @YourChannel or /setforsub -100CHANNEL_ID https://t.me/+InviteCode\n/forsuboff — disable force subscribe\n/addfilter hello | Welcome!\n/delfilter hello\n/filters — list keywords\n/setwelcome Welcome to our group!\n/welcomeoff — disable welcome\n/clonegroupoff — remove group settings. Only the clone owner can change these.")
                return
            if cmd=="/clonegroup":
                bot_member=await self.api(token,"getChatMember",chat_id=chat_id,user_id=bot_id)
                if bot_member.get("status")!="administrator":
                    await say("Make this bot a group admin first.")
                    return
                if not rows:
                    count=await self.db("SELECT count(*) FROM group_clone_groups WHERE bot_id=%s",(bot_id,))
                    if count[0][0]>=3:
                        await say("This clone can manage up to three groups.")
                        return
                await self.db("INSERT INTO group_clone_groups(bot_id,chat_id) VALUES (%s,%s) ON CONFLICT DO NOTHING",(bot_id,chat_id))
                await say("✅ Clone enabled for this group. /clonehelp")
                return
            if not rows:
                await say("Use /clonegroup first.")
                return
            if cmd=="/setforsub":
                parts=args.split()
                if len(parts) not in (1,2) or not re.fullmatch(r"@[A-Za-z][A-Za-z0-9_]{3,31}|-100[0-9]{5,15}",parts[0]):
                    await say("Example: /setforsub @MyChannel or /setforsub -1001234567890 https://t.me/+YOURINVITE")
                    return
                channel=await self.api(token,"getChat",chat_id=parts[0])
                channel_id=channel["id"]
                if channel.get("type")!="channel":
                    await say("Choose a channel you administer.")
                    return
                admin=await self.api(token,"getChatMember",chat_id=channel_id,user_id=uid)
                bm=await self.api(token,"getChatMember",chat_id=channel_id,user_id=bot_id)
                if admin.get("status") not in ("creator","administrator") or bm.get("status")!="administrator":
                    await say("You and the clone bot must both be admins of that channel.")
                    return
                link=("https://t.me/"+channel["username"]) if channel.get("username") else ""
                if len(parts)==2:
                    # For a private channel use its exact Bot API primary link.
                    if parts[1]!=channel.get("invite_link") and parts[1]!=link:
                        await say("Use the channel's verified primary invite link. Public channels need no extra link.")
                        return
                    link=parts[1]
                elif not link and channel.get("invite_link"):
                    link=channel["invite_link"]
                if not join_link(link):
                    await say("Make the bot an admin allowed to manage invite links, then provide the verified channel link.")
                    return
                await self.db("UPDATE group_clone_groups SET channel=%s,join_url=%s WHERE bot_id=%s AND chat_id=%s",(channel_id,link,bot_id,chat_id))
                await say("✅ Force Subscribe set for this group. Applied to saved filter responses.")
            elif cmd=="/forsuboff":
                await self.db("UPDATE group_clone_groups SET channel=NULL,join_url=NULL WHERE bot_id=%s AND chat_id=%s",(bot_id,chat_id))
                await say("Force Subscribe disabled.")
            elif cmd=="/addfilter":
                k,sep,response=args.partition("|");k=k.strip().casefold();response=response.strip()
                if not sep or not 1<=len(k)<=80 or not 1<=len(response)<=1000:
                    await say("Example: /addfilter hello | Welcome to my group!")
                    return
                count=await self.db("SELECT count(*) FROM group_clone_filters WHERE bot_id=%s AND chat_id=%s",(bot_id,chat_id))
                if count[0][0]>=100 and not await self.db("SELECT 1 FROM group_clone_filters WHERE bot_id=%s AND chat_id=%s AND keyword=%s",(bot_id,chat_id,k)):
                    await say("This group has reached its 100-filter limit.")
                    return
                # Only text and links the owner explicitly creates, no catalogue sharing.
                await self.db("INSERT INTO group_clone_filters(bot_id,chat_id,keyword,response) VALUES (%s,%s,%s,%s) ON CONFLICT(bot_id,chat_id,keyword) DO UPDATE SET response=EXCLUDED.response",(bot_id,chat_id,k,response))
                await say("✅ Filter saved.")
            elif cmd=="/delfilter":
                await self.db("DELETE FROM group_clone_filters WHERE bot_id=%s AND chat_id=%s AND keyword=%s",(bot_id,chat_id,args.casefold()))
                await say("Filter deleted.")
            elif cmd=="/filters":
                filters=await self.db("SELECT keyword FROM group_clone_filters WHERE bot_id=%s AND chat_id=%s ORDER BY keyword LIMIT 30",(bot_id,chat_id))
                await say("Saved filters:\n"+("\n".join(x[0] for x in filters) or "None"))
            elif cmd=="/setwelcome" and 1<=len(args)<=500:
                await self.db("UPDATE group_clone_groups SET welcome=%s WHERE bot_id=%s AND chat_id=%s",(args,bot_id,chat_id))
                await say("Welcome saved.")
            elif cmd=="/welcomeoff":
                await self.db("UPDATE group_clone_groups SET welcome=NULL WHERE bot_id=%s AND chat_id=%s",(bot_id,chat_id))
                await say("Welcome disabled.")
            elif cmd=="/clonegroupoff":
                await self.db("DELETE FROM group_clone_filters WHERE bot_id=%s AND chat_id=%s",(bot_id,chat_id))
                await self.db("DELETE FROM group_clone_groups WHERE bot_id=%s AND chat_id=%s",(bot_id,chat_id))
                await say("Clone disabled in this group and its saved filters removed.")
            return
        if not rows:
            return
        channel,link,welcome=rows[0]
        if m.get("new_chat_members") and welcome and any(not x.get("is_bot") for x in m["new_chat_members"]):
            await say(welcome)
            return
        if not text or cmd or len(text)>80:
            return
        result=await self.db("SELECT response FROM group_clone_filters WHERE bot_id=%s AND chat_id=%s AND keyword=%s",(bot_id,chat_id,text.casefold()))
        if not result:
            return
        # Bound response frequency per group, including force-subscribe prompts.
        stamp=time.monotonic()
        key=(bot_id,chat_id)
        if stamp-self.last_response.get(key,-1000)<1.5:
            return
        if len(self.last_response)>1000:
            self.last_response={k:v for k,v in self.last_response.items() if stamp-v<60}
        self.last_response[key]=stamp
        if channel and uid!=owner:
            try:
                membership=await self.api(token,"getChatMember",chat_id=channel,user_id=uid)
                allowed=membership.get("status") in ("creator","administrator","member") or (membership.get("status")=="restricted" and membership.get("is_member"))
            except ApiError:
                allowed=False
            if not allowed:
                await say("🔐 Join the required channel, then send your keyword again.",reply_markup={"inline_keyboard":[[{"text":"Join Channel","url":link}]]},
                          reply_parameters={"message_id":m["message_id"],"allow_sending_without_reply":True})
                return
        await say(result[0][0],reply_parameters={"message_id":m["message_id"],"allow_sending_without_reply":True})

    def attach(self,app):
        app.router.add_get("/group-clone/connect/{nonce}",self.connect)
        app.router.add_post("/group-clone/connect/{nonce}",self.connect)
        app.router.add_post("/group-clone/hook/{bot_id}",self.hook)


async def menu(m,c,db,uid):
    factory=c.bot_data.get("group_clone_factory")
    if not factory:
        await m.reply_text("🤖 Clone Bot Maker\nSetup is not enabled yet. Admin must configure the secure hosting key.")
        return
    rows=await db("SELECT username,expires,enabled,ready FROM group_clone_bots WHERE uid=%s",(uid,))
    prices=await db("SELECT days,price FROM group_clone_prices ORDER BY days")
    keys=[]
    if not rows or rows[0][0] is None:
        keys.append([InlineKeyboardButton("🔐 Connect my new bot",callback_data=PREFIX+"connect")])
        status="Create a new bot in BotFather; connect on the secure page. No separate hosting needed."
    else:
        username,expiry,enabled,ready=rows[0]
        status=f"Bot: @{username}\nStatus: "+("Active" if enabled and expiry>int(time.time()) and ready else "Inactive")
        keys.append([InlineKeyboardButton("Open My Bot",url="https://t.me/"+username)])
        if not ready:
            keys.append([InlineKeyboardButton("Retry Connection",callback_data=PREFIX+"retry")])
        else:
            keys += [[InlineKeyboardButton(f"{days} Days • ⭐ {price}",callback_data=PREFIX+"buy:"+str(days))] for days,price in prices if price>0]
            keys.append([InlineKeyboardButton("Turn "+("OFF" if enabled else "ON"),callback_data=PREFIX+"toggle")])
    keys.append([InlineKeyboardButton("🔙 Home",callback_data="home")])
    price_text="\n".join(f"{days} days • {price} Stars" for days,price in prices if price>0) or "Plans not enabled yet."
    await m.reply_text("🤖 CREATE CLONE BOT\n\n"+status+"\n\n💰 Plans\n"+price_text+"\n\n"
        "Own group settings, saved text filters, welcome and Force Subscribe. "
        "No shared main-bot data or catalogue. Plans are one-time Telegram Stars payments, no automatic renewal. "
        "By selecting a plan you accept the displayed access duration, group limits and one-time price. No guaranteed uptime; /paysupport for payment or refund review. Never send a bot token in chat.",reply_markup=InlineKeyboardMarkup(keys))


async def set_prices(m,db,args):
    if args:
        try:
            values=valid_prices(args)
        except ValueError:
            await m.reply_text("Use /setcloneprice 7 30 60 120\n7, 30, 90, 365-day prices in Stars; 0 disables a plan.")
            return
        await db("UPDATE group_clone_prices SET price=CASE days WHEN 7 THEN %s WHEN 30 THEN %s WHEN 90 THEN %s WHEN 365 THEN %s END",tuple(values))
    rows=await db("SELECT days,price FROM group_clone_prices ORDER BY days")
    await m.reply_text("💰 CLONE BOT PLANS\n"+ "\n".join(f"{d} days — "+(f"{p} Stars" if p else "Disabled") for d,p in rows)+"\n\nExample: /setcloneprice 7 30 60 120\nEnter your own prices. 0 disables a plan.")


async def command(u,c,db,is_admin):
    if not private(u):
        return
    m=u.effective_message;uid=u.effective_user.id
    cmd=m.text.split()[0].split("@")[0].lower()
    if cmd=="/setcloneprice":
        if is_admin(uid):
            await set_prices(m,db,c.args or [])
        else:
            await m.reply_text("Admin only.")
    elif cmd=="/cloneusers":
        if not is_admin(uid):
            await m.reply_text("Admin only.")
            return
        rows=await db("SELECT uid,username,expires,enabled,ready FROM group_clone_bots ORDER BY slot LIMIT 20")
        lines=["🤖 CLONE BOT SLOTS"]
        for member,name,expiry,enabled,ready in rows:
            status="Active" if expiry>int(time.time()) and enabled and ready else "Inactive / setup"
            lines.append(f"{member} • "+("@"+name if name else "Registration pending")+" • "+status)
        lines.append(f"Capacity: {len(rows)}/{MAX_CLONES} slots. /cloneadminrelease USER_ID CONFIRM removes an expired or unpaid clone.")
        await m.reply_text("\n".join(lines))
    elif cmd=="/cloneadminrelease":
        if not is_admin(uid):
            await m.reply_text("Admin only.")
            return
        a=c.args or []
        factory=c.bot_data.get("group_clone_factory")
        if len(a)!=2 or a[1]!="CONFIRM" or not re.fullmatch(r"[1-9][0-9]{0,17}",a[0]):
            await m.reply_text("Example: /cloneadminrelease 123456789 CONFIRM — expired/unpaid clones only.")
        elif factory and await factory.release(int(a[0])):
            await m.reply_text("Clone disconnected.")
        else:
            await m.reply_text("Clone could not be disconnected; check active subscription or unresolved payment.")
    elif cmd=="/delclone":
        a=c.args or []
        rows=await db("SELECT username FROM group_clone_bots WHERE uid=%s",(uid,))
        if not rows or not rows[0][0]:
            await m.reply_text("You do not have a connected clone.")
            return
        username=rows[0][0]
        if not a or a[0].removeprefix("@").casefold()!=username.casefold() or len(a)!=2 or a[1]!="CONFIRM":
            await m.reply_text(f"To disconnect your expired or unpaid clone, send /delclone @{username} CONFIRM. Active paid plans are protected.")
            return
        factory=c.bot_data.get("group_clone_factory")
        if factory and await factory.release(uid):
            await m.reply_text(f"✅ @{username} disconnected.")
        else:
            await m.reply_text("Cannot disconnect: you may have an active plan or unresolved payment. /paysupport")
    elif cmd=="/clonerelease":
        factory=c.bot_data.get("group_clone_factory")
        if c.args!=["CONFIRM"]:
            await m.reply_text("Use /clonerelease CONFIRM only to disconnect your expired or unpaid clone. Active paid clones cannot be released.")
        elif factory and await factory.release(uid):
            await m.reply_text("Clone disconnected; its group settings and encrypted token were removed.")
        else:
            await m.reply_text("Clone could not be disconnected. Active subscriptions and unresolved checkouts require support.")
    else:
        await menu(m,c,db,uid)


async def callback(u,c,db,is_admin):
    if not private(u):
        return
    m=u.effective_message;uid=u.effective_user.id
    action=u.callback_query.data[len(PREFIX):]
    factory=c.bot_data.get("group_clone_factory")
    if action=="prices" and is_admin(uid):
        await set_prices(m,db,[])
    elif action=="menu":
        await menu(m,c,db,uid)
    elif not factory:
        await m.reply_text("Clone setup is not enabled.")
    elif action=="connect":
        link=await factory.issue_link(uid)
        if link:
            await m.reply_text("Open your private 10-minute link. Enter only a new bot token that you own. Do not share this link.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Open Secure Setup",url=link)]]))
        else:
            await m.reply_text("You already have a bot registered, or all clone slots are in use. Contact /support.")
    elif action=="retry":
        try:
            ok=await factory.activate_webhook(uid)
        except Exception:
            ok=False
        await m.reply_text("✅ Connection ready. Open /clonebot." if ok else "Could not connect. Check with /support; do not send your token.")
    elif action=="toggle":
        await db("UPDATE group_clone_bots SET enabled=NOT enabled WHERE uid=%s AND bot_id IS NOT NULL",(uid,))
        await menu(m,c,db,uid)
    elif action.startswith("buy:"):
        value=action[4:]
        if value not in tuple(str(d) for d in DAYS):
            return
        days=int(value)
        rows=await db("SELECT b.bot_id,p.price FROM group_clone_bots b CROSS JOIN group_clone_prices p WHERE b.uid=%s AND b.ready AND p.days=%s AND p.price>0",(uid,days))
        if not rows:
            await m.reply_text("This plan or bot is unavailable.")
            return
        bot_id,price=rows[0]
        payload=PREFIX+secrets.token_urlsafe(24)
        await db("INSERT INTO group_clone_orders(payload,uid,bot_id,days,price,created) VALUES (%s,%s,%s,%s,%s,%s)",(payload,uid,bot_id,days,price,int(time.time())))
        await c.bot.send_invoice(chat_id=uid,title=f"Group Clone • {days} days",
            description=f"One-time access for your registered group clone. {days} days. No main catalogue or automatic renewal. /paysupport",
            payload=payload,currency="XTR",provider_token="",prices=[LabeledPrice("Clone subscription",price)],start_parameter="group_clone")


async def checkout(q,db):
    ok=False
    try:
        if q.currency=="XTR":
            rows=await db("""UPDATE group_clone_orders o SET state='checkout',checkout_id=%s
                WHERE payload=%s AND uid=%s AND price=%s AND charge IS NULL
                AND ((state='quoted' AND created>%s) OR (state='checkout' AND checkout_id=%s))
                AND EXISTS(SELECT 1 FROM group_clone_bots b WHERE b.uid=o.uid AND b.bot_id=o.bot_id AND b.ready)
                AND NOT EXISTS(SELECT 1 FROM banned_users WHERE uid=o.uid)
                AND NOT EXISTS(SELECT 1 FROM bot_preferences WHERE id=1 AND maintenance)
                RETURNING payload""",(q.id,q.invoice_payload,q.from_user.id,q.total_amount,int(time.time())-1800,q.id))
            ok=bool(rows)
    except Exception:
        logging.warning("Clone checkout unavailable")
    await q.answer(ok=ok,error_message=None if ok else "Order unavailable or another checkout is in progress. Use /paysupport.")


async def paid(u,c,db,owner):
    p=u.effective_message.successful_payment
    uid=u.effective_user.id
    rows=[]
    now=int(time.time())
    if p.currency=="XTR":
        rows=await db("""WITH paid AS (UPDATE group_clone_orders SET state='paid',charge=%s
            WHERE payload=%s AND uid=%s AND price=%s AND state='checkout' AND charge IS NULL RETURNING uid,bot_id,days)
            UPDATE group_clone_bots b SET expires=GREATEST(b.expires,%s)+paid.days*86400::bigint,enabled=TRUE
            FROM paid WHERE b.uid=paid.uid AND b.bot_id=paid.bot_id RETURNING b.username,b.expires""",
            (p.telegram_payment_charge_id,p.invoice_payload,uid,p.total_amount,now))
    if rows:
        await u.effective_message.reply_text("✅ Clone payment confirmed. Open /clonebot and add your clone to your group as admin. Use /clonegroup, then /clonehelp in the group.")
        try:
            await c.bot.send_message(owner,f"⭐ Clone subscription confirmed for @{rows[0][0]} • {p.total_amount} Stars.")
        except Exception:
            logging.warning("Clone payment notification unavailable")
    else:
        await u.effective_message.reply_text("Payment already processed or needs review. Use /paysupport.")
