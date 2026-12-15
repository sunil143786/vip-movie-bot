import os
import time
import logging
import psycopg
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, MessageHandler, filters

logging.basicConfig(level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
ADMIN = int(os.environ["ADMIN_ID"])

def sql(query, args=()):
    with psycopg.connect(os.environ["DATABASE_URL"], sslmode="require") as db:
        with db.cursor() as cur:
            cur.execute(query, args)
            return cur.fetchall() if cur.description else []

def setup():
    sql("CREATE TABLE IF NOT EXISTS users (id BIGINT PRIMARY KEY)")
    sql("CREATE TABLE IF NOT EXISTS members (id BIGINT PRIMARY KEY, expiry BIGINT)")
    sql("CREATE TABLE IF NOT EXISTS plans (name TEXT PRIMARY KEY, price INTEGER, days INTEGER)")
    sql("CREATE TABLE IF NOT EXISTS catalogue (id BIGSERIAL PRIMARY KEY, name TEXT, description TEXT, file_id TEXT, kind TEXT, access TEXT)")
    for plan in [('week',9,7),('month',29,30),('quarter',79,90),('year',299,365)]:
        sql("INSERT INTO plans VALUES (%s,%s,%s) ON CONFLICT DO NOTHING", plan)

def active(uid):
    return bool(sql("SELECT id FROM members WHERE id=%s AND expiry>%s",(uid,int(time.time()))))

def home():
    return InlineKeyboardMarkup([[InlineKeyboardButton("🎬 Latest Movies",callback_data="all")],[InlineKeyboardButton("Free Movies",callback_data="free"),InlineKeyboardButton("VIP Movies",callback_data="vip")],[InlineKeyboardButton("Search",callback_data="search"),InlineKeyboardButton("Membership",callback_data="plans")],[InlineKeyboardButton("Profile",callback_data="profile")]])

async def start(u,c):
    sql("INSERT INTO users VALUES (%s) ON CONFLICT DO NOTHING",(u.effective_user.id,))
    await u.effective_message.reply_text("Welcome to VIP Movie Bot",reply_markup=home())

async def listing(m,mode="all",name=""):
    rows=sql("SELECT id,name,access FROM catalogue WHERE name ILIKE %s AND (%s='all' OR access=%s) ORDER BY id DESC LIMIT 50",("%"+name+"%",mode,mode))
    keys=[[InlineKeyboardButton(n[:55]+(" 🔒" if a=="vip" else ""),callback_data=f"movie:{i}")] for i,n,a in rows]
    keys.append([InlineKeyboardButton("Home",callback_data="home")])
    await m.reply_text("Movies" if rows else "No movies found",reply_markup=InlineKeyboardMarkup(keys))

async def buttons(u,c):
    q=u.callback_query
    await q.answer()
    uid=u.effective_user.id
    d=q.data
    if d in ("all","free","vip"):
        await listing(q.message,d)
    elif d=="home":
        await start(u,c)
    elif d=="search":
        await q.message.reply_text("Send movie name or /search Name")
    elif d=="plans":
        await q.message.reply_text("Membership plans (manual activation; no online payment):\n"+"\n".join(f"{n}: ₹{p} / {days} days" for n,p,days in sql("SELECT * FROM plans ORDER BY days")))
    elif d=="profile":
        await q.message.reply_text(f"ID: {uid}\nVIP: {'Active' if active(uid) else 'Inactive'}")
    elif d.startswith("movie:"):
        rows=sql("SELECT name,description,file_id,kind,access FROM catalogue WHERE id=%s",(int(d.split(":")[1]),))
        if not rows:
            await q.message.reply_text("Movie not found")
            return
        n,desc,fid,kind,access=rows[0]
        if access=="vip" and uid!=ADMIN and not active(uid):
            await q.message.reply_text("VIP membership required.")
            return
        await q.message.reply_text(n+"\n"+(desc or ""))
        if fid:
            send={"video":q.message.reply_video,"document":q.message.reply_document,"photo":q.message.reply_photo}.get(kind)
            if send:
                await send(fid)

async def search(u,c):
    await listing(u.effective_message,name=" ".join(c.args) if c.args else "")

async def text_search(u,c):
    await listing(u.effective_message,name=u.effective_message.text)

async def myid(u,c):
    await u.effective_message.reply_text(str(u.effective_user.id))

async def admin(u,c):
    if u.effective_user.id!=ADMIN:
        return
    m=u.effective_message
    cmd=m.text.split()[0].split("@")[0].lower()
    a=c.args
    try:
        if cmd=="/admin":
            await m.reply_text("/addmovie Name | Description | free\nUpload owned/licensed media with caption Name | Description | vip\n/deletemovie ID\n/addvip USER_ID month\n/removevip USER_ID\n/setprice week 9\n/members\n/users\n/broadcast Message")
            return
        if cmd=="/addmovie":
            n,d,v=map(str.strip," ".join(a).split("|",2))
            if not n or v not in ("free","vip"):
                raise ValueError()
            i=sql("INSERT INTO catalogue(name,description,file_id,kind,access) VALUES (%s,%s,'','text',%s) RETURNING id",(n,d,v))[0][0]
            await m.reply_text(f"Movie added: {i}")
        elif cmd=="/deletemovie":
            sql("DELETE FROM catalogue WHERE id=%s",(int(a[0]),))
            await m.reply_text("Deleted")
        elif cmd=="/addvip":
            uid=int(a[0])
            days=sql("SELECT days FROM plans WHERE name=%s",(a[1],))[0][0]
            sql("INSERT INTO members VALUES (%s,%s) ON CONFLICT(id) DO UPDATE SET expiry=GREATEST(members.expiry,%s)+%s",(uid,int(time.time())+days*86400,int(time.time()),days*86400))
            await m.reply_text("VIP activated")
        elif cmd=="/removevip":
            sql("DELETE FROM members WHERE id=%s",(int(a[0]),))
            await m.reply_text("VIP removed")
        elif cmd=="/setprice":
            price=int(a[1])
            if price<0 or a[0] not in ("week","month","quarter","year"):
                raise ValueError()
            sql("UPDATE plans SET price=%s WHERE name=%s",(price,a[0]))
            await m.reply_text("Price updated")
        elif cmd=="/members":
            rows=sql("SELECT id,expiry FROM members WHERE expiry>%s",(int(time.time()),))
            await m.reply_text("Active members: "+str(len(rows))+"\n"+"\n".join(str(i) for i,e in rows[:100]))
        elif cmd=="/users":
            await m.reply_text("Users: "+str(sql("SELECT COUNT(*) FROM users")[0][0]))
        elif cmd=="/broadcast":
            if not a:
                raise ValueError()
            sent=0
            for (uid,) in sql("SELECT id FROM users"):
                try:
                    await c.bot.send_message(uid," ".join(a))
                    sent+=1
                except Exception:
                    pass
                import asyncio
                await asyncio.sleep(0.08)
            await m.reply_text(f"Sent: {sent}")
    except (ValueError,IndexError):
        await m.reply_text("Invalid command. See /admin")

async def upload(u,c):
    if u.effective_user.id!=ADMIN:
        return
    m=u.effective_message
    try:
        n,d,a=map(str.strip,(m.caption or "").split("|",2))
        if not n or a not in ("free","vip"):
            raise ValueError()
    except ValueError:
        await m.reply_text("Caption: Name | Description | free (or vip). Upload only media you have rights to distribute.")
        return
    kind,fid=("video",m.video.file_id) if m.video else ("document",m.document.file_id) if m.document else ("photo",m.photo[-1].file_id)
    i=sql("INSERT INTO catalogue(name,description,file_id,kind,access) VALUES (%s,%s,%s,%s,%s) RETURNING id",(n,d,fid,kind,a))[0][0]
    await m.reply_text(f"Uploaded: {i}")

def main():
    setup()
    app=Application.builder().token(os.environ["BOT_TOKEN"]).build()
    app.add_handler(CommandHandler("start",start))
    app.add_handler(CommandHandler("myid",myid))
    app.add_handler(CommandHandler("search",search))
    app.add_handler(CommandHandler("movies",search))
    app.add_handler(CommandHandler(["admin","addmovie","deletemovie","addvip","removevip","setprice","members","users","broadcast"],admin))
    app.add_handler(CallbackQueryHandler(buttons))
    app.add_handler(MessageHandler(filters.VIDEO | filters.Document.ALL | filters.PHOTO,upload))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND,text_search))
    app.run_webhook(listen="0.0.0.0",port=int(os.getenv("PORT","8000")),url_path="telegram",webhook_url=os.environ["WEBHOOK_URL"].rstrip("/")+"/telegram",secret_token=os.environ["WEBHOOK_SECRET"],bootstrap_retries=5)

if __name__=="__main__":
    main()
