"""Copyable command examples and short explanations; no real credentials or codes."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

# Examples use generic sample IDs, placeholders or a fictional catalogue title.
# Dates for time-sensitive commands are calculated when help is displayed.
EXAMPLES = {
    "setcloneprice": ("7D 30D 90D 365D", "/setcloneprice 7 30 60 120", "Example Stars prices, not defaults. Zero disables the corresponding plan."),
    "cloneadminrelease": ("USER_ID CONFIRM", "/cloneadminrelease 123456789 CONFIRM", "Use the real member ID from /cloneusers; only expired or unpaid clones can be released."),
    "delclone": ("USERNAME CONFIRM", "/delclone @MyNewBot CONFIRM", "Use your own clone username. Only disconnect expired or unpaid clones."),
    "clonerelease": ("CONFIRM", "/clonerelease CONFIRM", "Disconnect your expired or unpaid clone; active paid orders and unresolved checkouts are protected."),

    "serviceorder": ("TYPE | REQUIREMENTS", "/serviceorder logo | JK Art Studio, black and gold circular logo", "Types: bot, logo, voice. Manual review and quote. Never submit secrets."),
    "serviceorders": ("[ORDER_ID]", "/serviceorders 12", "Use the real studio order ID, or omit it for the latest orders."),
    "servicequote": ("ORDER_ID STARS ESTIMATE", "/servicequote 12 150 2 days", "Example only. Choose the real ID, Stars price and delivery estimate."),
    "servicereject": ("ORDER_ID", "/servicereject 12", "Reject an unpaid studio order."),
    "servicedeliver": ("ORDER_ID", "/servicedeliver 12", "Reply to your own finished work in the bot chat. Only paid orders can be delivered."),
    "servicerefund": ("ORDER_ID CONFIRM", "/servicerefund 12 CONFIRM", "Refund the full confirmed Stars payment when appropriate; use the actual ID."),

    "adrequest": ("DAYS | TITLE | HTTPS_URL", "/adrequest 3 | My Art Channel | https://example.com", "Choose 1, 3 or 7 days. Admin reviews the actual destination before Stars payment."),
    "ads": ("[AD_ID]", "/ads 12", "Replace 12 with the actual ad ID, or use /ads for the latest orders."),
    "adapprove": ("AD_ID", "/adapprove 12", "Only approve lawful, reviewed promotions. Replace 12 with the real ID."),
    "adreject": ("AD_ID", "/adreject 12", "Reject an unpaid order; replace the sample ID."),
    "adstop": ("AD_ID", "/adstop 12", "Stop an active ad. Review payment support for unused time."),

    "groupguard": ("[on/off | FEATURE on/off]", "/groupguard on", "Run as a group administrator in that group."),
    "groupbad": ("[list/add/remove WORD]", "/groupbad add unwantedword", "Manage this group's blocked words."),
    "groupinactive": ("[DAYS]", "/groupinactive 7", "Report previously observed members; 1–90 days."),
    "groupmod": ("warn/mute/unmute/ban/unban", "/groupmod warn", "Reply to the intended member as a group administrator."),

    "search": ("TITLE", "/search Example Film 2026", ""),
    "movies": ("[TITLE]", "/movies Example Film", "Without a title, browse the catalogue."),
    "details": ("[TITLE]", "/details Example Film 2026", "Use the title and optional year."),
    "request": ("TITLE", "/request Example Film 2026", "Use the movie or series title. Get an alert on matching new uploads."),
    "requestdone": ("REQUEST_ID FILE_ID", "/requestdone 12 42", "Replace both sample IDs; queue a private request notification."),
    "setcast": ("FILE_ID ACTOR, ACTOR", "/setcast 42 Example Actor, Another Actor", "Replace the sample file ID and add comma-separated actual cast names."),
    "redeem": ("[CODE]", "JK-0123456789ABCDEF", "Sample only. Send your actual issued JK code directly; no command needed."),
    "coupon": ("[CODE]", "/coupon VC-0123456789ABCDEF", "Sample only. Use your issued VC coupon; Stars payment is required."),
    "utr": ("PLAN UTR", "/utr month YOUR_12_DIGIT_UTR", "Use your actual previous receipt. Plans: week, month, 2month, quarter, 6month, year. Do not submit sample numbers."),
    "font": ("[TEXT]", "/font Jaynath VIP", ""),
    "voice": ("[hi/en] [TEXT]", "/voice hi नमस्ते दोस्तों", "hi = Hindi, en = English."),
    "ban": ("USER_ID", "/ban 123456789", "Replace the sample with the intended user's real ID."),
    "unban": ("USER_ID", "/unban 123456789", "Replace the sample with the user's real ID."),
    "setwelcome": ("TEXT", "/setwelcome Welcome to VIP Cinema!", "Changes the welcome text."),
    "broadcast": ("TEXT", "/broadcast Bot maintenance is complete.", "Sends immediately to registered users; replace the sample text."),
    "custombroadcast": ("[LABEL | HTTPS_URL]", "/custombroadcast Open website | https://example.com", "Reply to your own text/photo/video; optional button; confirm the draft before sending."),
    "schedule": ("YYYY-MM-DD HH:MM MESSAGE", "", "India time; 1 minute–30 days ahead. Confirm the opt-in draft."),
    "schedulecancel": ("ID", "/schedulecancel 3", "Replace 3 with the schedule ID shown in /schedules."),
    "addmovie": ("NAME | DESCRIPTION | free", "/addmovie Example Film | Short description | free", "Use free or vip; creates a text catalogue entry."),
    "deletemovie": ("ID", "/deletemovie 42", "Replace 42 with the intended catalogue item ID."),
    "index": ("[FIRST_ID LAST_ID]", "/index 1 500", "Numeric range uses the configured channel. Use /index alone for the forward/link wizard."),
    "post": ("[TITLE]", "/post Example Film 2026", "Use a title and optional year/season to create a text-only post with catalogue details. Example: /post Example Show Season 4. Tap POST TO CHANNEL, enter @ExampleChannel or the -100 channel ID, then confirm."),
    "comingadd": ("YYYY-MM-DD TITLE", "", "India date; today through the next 365 days."),
    "comingremove": ("ID", "/comingremove 3", "Replace 3 with the ID of the upcoming announcement."),
    "addvip": ("USER_ID PLAN", "/addvip 123456789 month", "Replace the sample ID. Plans: week, month, 2month, quarter, 6month, year."),
    "removevip": ("USER_ID", "/removevip 123456789", "Replace the sample with the intended member's ID."),
    "setprice": ("[PLAN PRICE]", "/setprice month 29", "Legacy receipt price in rupees; this does not change Telegram Stars prices."),
    "setplans": ("[SIX PRICES]", "/setplans 21 41 81 149 349 599", "Six rupee prices in duration order: week, 1, 2, 3, 6, 12 months. BharatPe receipts and optional QR checkout."),
    "setstars": ("[SIX PRICES]", "/setstars 21 41 81 149 349 599", "Six Stars prices for new VIP purchases (not rupees)."),
    "makecode": ("DAYS [USES] [HOURS]", "/makecode 30 5 24", "30 days VIP for up to 5 members; redeem within 24 hours."),
    "makecoupon": ("PLAN PERCENT USES HOURS", "/makecoupon month 20 5 24", "20% off the month Stars plan, 5 invoice reservations, valid 24 hours. Plans: week, month, 2month, quarter, 6month, year."),
    "setverify": ("HOURS", "/setverify 12", "Hours of free verification access (1–168)."),
    "verifystages": ("1", "/verifystages 1", "Only one verification step is supported."),
    "fsubadd": ("CHANNEL_ID [JOIN_LINK]", "/fsubadd -1001234567890", "Replace the sample ID; optionally add its matching Telegram join link. Bot must be admin."),
    "fsubremove": ("CHANNEL_ID", "/fsubremove -1001234567890", "Replace the sample with the manually configured chat ID."),
    "setdelete": ("MINUTES", "/setdelete 10", "Delete new chat messages and files after 10 minutes (1–1440)."),
}

REDEEM_SAMPLE = "JK-0123456789ABCDEF"
COUPON_SAMPLE = "VC-0123456789ABCDEF"

def example(command, now=None):
    command=command.lstrip("/")
    sample=EXAMPLES.get(command, ("","",""))[1]
    if command in ("schedule","comingadd"):
        tomorrow=(now or datetime.now(ZoneInfo("Asia/Kolkata")))+timedelta(days=1)
        if command=="schedule":
            sample=f"/schedule {tomorrow:%Y-%m-%d} 18:00 Maintenance update"
        else:
            sample=f"/comingadd {tomorrow:%Y-%m-%d} Example Film"
    return sample

def example_line(command):
    command=command.lstrip("/")
    sample=example(command)
    if not sample:
        return ""
    # IDs and codes are illustrative; never encourage sending fake receipts.
    note=(" (sample only)" if command in ("redeem","coupon") else
          " (replace sample ID)" if command in ("ban","unban","addvip","removevip","fsubadd","fsubremove","deletemovie","schedulecancel","comingremove") else "")
    return "Example: "+sample+note

def usage(command):
    command=command.lstrip("/")
    if command not in EXAMPLES:
        return "Invalid command. See /commands for formats and examples."
    if command=="makecode":
        return MAKECODE_HELP
    syntax,_,meaning=EXAMPLES[command]
    return f"Use /{command} {syntax}\n\n{example_line(command)}"+(f"\n{meaning}" if meaning else "")

MAKECODE_HELP = (
    "🎟️ GENERATE REDEEM CODE (ADMIN)\n\n"
    "/makecode DAYS [USES] [HOURS]\n\n"
    "DAYS = VIP कितने दिन (1–365)\n"
    "USES = कितने सदस्य इस्तेमाल कर सकते हैं (1–100; default 1)\n"
    "HOURS = code कितने घंटे तक valid रहेगा (1–720; default 24)\n\n"
    "Examples / उदाहरण:\n"
    "/makecode 30 — 30 days VIP, 1 member, valid 24h\n"
    "/makecode 30 1 — 30 days VIP, 1 member, valid 24h\n"
    "/makecode 30 5 24 — 30 days VIP, 5 members, valid 24h\n\n"
    "Member ko generated JK- code भेजें. Code सीधे bot की private chat में भेजना है; /redeem जरूरी नहीं।"
)
