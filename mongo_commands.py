"""Telegram command menu declarations."""
MEMBER_COMMANDS=[
    ("start","Main menu"),("search","Find movie or series"),("plans","VIP payment methods"),
    ("vipstatus","My VIP status"),("verify","Verify free access"),("trial","5-minute free trial"),
    ("refer","Refer and earn"),("redeem","Redeem coupon"),("request","Request a movie"),
    ("requests","My requests"),("reel","Reels tools"),("website","JK Cinema website"),
    ("app","Cinema Android app"),("paymentstatus","Previous payment status"),("paysupport","Payment help"),
    ("support","Contact support"),("features","Features"),("advanced","Advanced features"),
    ("about","About JK Cinema"),("watchlist","Saved files"),("history","Recently delivered files"),("continue","Continue from your history"),("coming","Upcoming titles"),("surprise","Random catalogue suggestion"),("feedback","Send feedback"),("alerts","VIP expiry alerts on/off"),("tickets","Support tickets"),("myid","Your Telegram ID"),("commands","All available commands")]
ADMIN_COMMANDS=[
    ("admin","Admin panel"),("deploy","Confirm Koyeb redeploy"),("logs","Recent safe error logs"),("logtest","Test private log channel"),
    ("load","Live load"),("status","MongoDB and index status"),("dbstatus","Separate DB1/DB2 connection, count and storage"),("speed","DB health latency"),
    ("post","Create catalogue channel post"),("index","Start channel index"),("indexcancel","Close index request"),("database","Database management"),("indexstatus","Index status"),("indexpause","Pause index"),
    ("indexresume","Resume index"),("indexstop","Stop index"),("channels","Index channels"),
    ("channelremove","Disable index source"),("autoindexon","Enable new file indexing"),("autoindexoff","Pause new file indexing"),
    ("addvip","Grant VIP: user ID and days"),("removevip","Remove VIP"),("members","Membership counts"),
    ("payments","Pending payment approvals"),("setstars","Configure Stars plans"),("setprice","Configure bot receipt plans"),("setwebprice","Configure website plans"),("paymentqr","Preview website QR"),
    ("webcheckout","Website QR checkout on/off"),("botcheckout","Bot QR checkout status"),("botpaymentqr","Preview bot QR"),("ownerpasscode","Set website owner passcode"),
    ("webmembers","Website members"),("webvip","Grant website VIP"),("webremovevip","Remove website VIP"),
    ("verifyon","Enable verification"),("verifyoff","Disable verification"),("verifystatus","Verification status"),
    ("maintenanceon","Enable maintenance"),("maintenanceoff","Disable maintenance"),
    ("ban","Ban user"),("unban","Unban user"),("fsubadd","Force subscription channel"),
    ("fsubremove","Remove required channel"),("delreq","Reset pending Force Sub join requests"),("coupon","Create coupon"),("requestdone","Complete request"),
    ("setwelcome","Set welcome message"),("resetwelcome","Reset welcome"),("setcaption","Set file caption"),("resetcaption","Reset file caption"),("streamon","Enable browser streaming"),("streamoff","Disable browser streaming"),("streamstatus","Browser streaming status"),("protecton","Protect Telegram files"),("protectoff","Disable file protection"),("pmsearchon","Enable private search"),("pmsearchoff","Disable private search"),("fsubon","Enable force subscription"),("fsuboff","Disable force subscription"),("fsublist","List required channels"),("verifystages","One-step verification"),("verifyresetme","Reset own verification"),("comingadd","Add upcoming title"),("comingremove","Remove upcoming title"),("ticketsadmin","Review support tickets"),("webfree","Website free-access mode"),("dashboard","Owner dashboard"),("deleteon","Enable general auto-delete"),("deleteoff","Disable general auto-delete"),("setdelete","General auto-delete minutes")]
GROUP_COMMANDS=[("search","Find movie or series"),("groupguard","Group moderation controls"),("groupbad","Blocked words"),("grouptop","Top members"),("groupinactive","Observed inactive members"),("groupmod","Warn, mute, ban or unban"),("help","Commands")]

def memory_snapshot():
    from pathlib import Path
    def read_int(path):
        try:return int(Path(path).read_text().strip())
        except (OSError,ValueError):return None
    try:rss=int(next(line.split()[1] for line in Path("/proc/self/status").read_text().splitlines() if line.startswith("VmRSS:")))*1024
    except (OSError,StopIteration,ValueError):rss=None
    used=read_int("/sys/fs/cgroup/memory.current")
    limit=read_int("/sys/fs/cgroup/memory.max")
    if used is None:used=read_int("/sys/fs/cgroup/memory/memory.usage_in_bytes")
    if limit is None:limit=read_int("/sys/fs/cgroup/memory/memory.limit_in_bytes")
    return rss,used,limit if limit and limit<2**60 else None


ADMIN_COMMAND_TEXT="🛡️ BOT ADMIN COMMANDS\n\n/deploy • /logs • /load • /commands\n/post TITLE — Create catalogue post\n/index — Index files\n/indexstatus — Index status\n/dbstatus — Separate DB1 and DB2 status\n/indexpause — Pause\n/indexresume — Resume\n/indexstop — Stop\n/channels — List channels\n/channelremove ID — Disable source\n/addvip UID DAYS — Grant VIP\n/removevip UID — Remove VIP\n/verifyon HOURS • /verifyoff\n/setstars PLAN AMOUNT • /setwebprice PLAN AMOUNT\n/payments • /ban UID • /unban UID\n/maintenanceon • /maintenanceoff\n/fsubadd ID • /fsubremove ID\n/delreq — Reset tracked pending join requests\n/coupon CODE DAYS • /requestdone ID\n/setwelcome TEXT • /setcaption TEXT\n/resetwelcome • /resetcaption\n/ownerpasscode — Generate new website owner code\n/commands — Full updated command list\n/streamstatus • /protecton • /fsublist • /webfree"
