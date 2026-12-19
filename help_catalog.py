"""One structured catalogue for the Features page, command help and Telegram menus."""
import asyncio
import logging

import extras
import usage_examples

# Command, argument hint (not part of Telegram's command name), description.
MEMBER_SECTIONS = (
    ("🤖 Group Clone Bot", (
        ("clone", "", "Open the secure group clone setup"),
        ("clonebot", "", "Connect and manage your own group clone on the main server"),
        ("clonerelease", "CONFIRM", "Disconnect your expired or unpaid group clone"),
        ("delclone", "USERNAME CONFIRM", "Disconnect your own expired or unpaid clone"),
    )),
    ("🤖 AI & Developer Studio", (
        ("studio", "", "Open the manual service studio"),
        ("botsetup", "", "Request a custom bot setup"),
        ("logomaker", "", "Request an original logo design"),
        ("aivoice", "", "Request a natural voice recording"),
        ("serviceorder", "TYPE | REQUIREMENTS", "Submit a manual studio service request"),
        ("myservices", "", "Track, accept and pay service quotes or cancel unpaid orders"),
    )),
    ("📢 Sponsored Promotions", (
        ("advertise", "", "See sponsored placement prices and booking steps"),
        ("adrequest", "DAYS | TITLE | HTTPS_URL", "Request a reviewed sponsored ad"),
        ("myads", "", "View, pay or cancel your unpaid ad orders"),
        ("sponsors", "", "Browse active sponsored ads"),
    )),
    ("🏠 Main menu & search", (
        ("start", "", "Open the welcome menu"),
        ("help", "", "Show every bot feature"),
        ("features", "", "Show every bot feature"),
        ("commands", "", "List available commands"),
        ("allcommands", "", "List available commands"),
        ("about", "", "About this bot"),
        ("search", "TITLE", "Search the catalogue"),
        ("movies", "[TITLE]", "Browse or search catalogue files"),
        ("smartsearch", "", "Smart search and spelling suggestions"),
        ("details", "[TITLE]", "Catalogue title, file details and trailer search"),
        ("post", "[TITLE]", "Create a text post and manually publish to your authorized channel"),
        ("request", "TITLE", "Request a title and get a matching-file alert"),
        ("myid", "", "Show your Telegram user ID"),
    )),
    ("💎 Access & VIP", (
        ("verify", "", "Start free verification when required"),
        ("plans", "", "VIP plans and Stars checkout"),
        ("trial", "", f"Claim a one-time {extras.TRIAL_MINUTES}-minute VIP trial"),
        ("refer", "", "Refer new users and earn VIP time"),
        ("redeem", "[CODE]", "Redeem a free VIP code (or send code alone in private chat)"),
        ("vip", "", "View your VIP badge and expiry card"),
        ("coupon", "[CODE]", "Use a Stars discount coupon"),
        ("utr", "PLAN UTR", "Submit an actual previous payment receipt"),
        ("paysupport", "", "Payment support"),
    )),
    ("🎨 Premium tools", (
        ("font", "[TEXT]", "Stylish Unicode fonts"),
        ("fontcancel", "", "Exit font mode"),
        ("voice", "[hi/en] [TEXT]", "Hindi or English text-to-speech"),
        ("voicecancel", "", "Exit voice mode"),
    )),
    ("📚 Personal tools & help", (
        ("watchlist", "", "Manage saved movies / favourites"),
        ("favourite", "", "Save favourite actors and look up tagged catalogue files"),
        ("myrequests", "", "View and cancel requests; check matching uploads"),
        ("episodes", "", "Follow series and manage new episode alerts"),
        ("myreports", "", "View your file reports"),
        ("history", "", "Manage private delivery history"),
        ("alerts", "", "Manage new movie and series alerts"),
        ("coming", "", "See owner-announced upcoming titles"),
        ("surprise", "", "Get a random catalogue suggestion"),
        ("language", "", "Choose English, Hindi, Tamil or Telugu welcome/menu"),
        ("status", "", "View bot uptime and database response"),
        ("support", "", "Create a private support ticket"),
        ("supportcancel", "", "Exit support mode"),
        ("continue", "", "Reopen your last delivered file"),
        ("recommend", "", "See saved and popular catalogue suggestions"),
        ("leaderboard", "", "See anonymous referral ranking"),
        ("feedback", "", "Rate the bot from one to five"),
        ("tickets", "", "View your private support ticket statuses"),
        ("announcements", "", "Opt in or out of scheduled announcements"),
    )),
)

ADMIN_SECTIONS = (
    ("🤖 Group Clone Plans", (
        ("setcloneprice", "7D 30D 90D 365D", "Set clone prices in Stars; zero disables a plan"),
        ("cloneusers", "", "List clone slots and status without tokens"),
        ("cloneadminrelease", "USER_ID CONFIRM", "Disconnect an expired or unpaid clone, never an active paid clone"),
    )),
    ("🤖 Studio Order Management", (
        ("serviceorders", "[ORDER_ID]", "Review custom service orders"),
        ("servicequote", "ORDER_ID STARS ESTIMATE", "Set price and delivery estimate before payment"),
        ("servicereject", "ORDER_ID", "Decline an unpaid service order"),
        ("servicedeliver", "ORDER_ID", "Reply to your own finished text or file to deliver paid work"),
        ("servicerefund", "ORDER_ID CONFIRM", "Refund a paid service order in full when appropriate"),
    )),
    ("📣 Sponsored Ads", (
        ("ads", "[AD_ID]", "Review sponsor orders"),
        ("adapprove", "AD_ID", "Approve a lawful ad before payment"),
        ("adreject", "AD_ID", "Reject an unpaid ad"),
        ("adstop", "AD_ID", "Stop a paid ad and review payment support"),
    )),
    ("⚙️ Administration", (
        ("admin", "", "Open admin control panel and Extra Features"),
        ("dashboard", "", "View VIP and usage statistics"),
        ("users", "", "Count registered users"),
        ("members", "", "List active VIP members"),
        ("ban", "USER_ID", "Restrict a user"),
        ("unban", "USER_ID", "Restore a user's access"),
        ("maintenanceon", "", "Enable maintenance mode"),
        ("maintenanceoff", "", "Disable maintenance mode"),
        ("setwelcome", "TEXT", "Set the welcome message"),
        ("broadcast", "TEXT", "Send a message to registered users"),
        ("custombroadcast", "[LABEL | HTTPS_URL]", "Reply to your own text, photo or video to draft an opt-in broadcast"),
        ("requests", "", "View pending title requests"),
        ("requestdone", "REQUEST_ID FILE_ID", "Match a request to a catalogue file and queue notification"),
        ("filereports", "", "Review and close member file reports"),
        ("setcast", "FILE_ID ACTOR, ACTOR", "Set favourite-actor search cast tags for a file"),
        ("backup", "", "Send a private database backup"),
        ("logs", "", "Read recent sanitized bot error logs"),
        ("logtest", "", "Test the configured log channel"),
        ("speed", "", "Test database and Telegram API response"),
        ("analytics", "", "Advanced daily usage statistics"),
        ("duplicates", "", "Review possible duplicate catalogue entries"),
        ("dbhealth", "", "Check database response and logical size"),
        ("ticketsadmin", "", "View open support tickets"),
        ("schedule", "YYYY-MM-DD HH:MM MESSAGE", "Draft an opt-in announcement in IST"),
        ("schedules", "", "List scheduled announcements"),
        ("schedulecancel", "ID", "Cancel an announcement"),
    )),
    ("📂 Catalogue & index", (
        ("addmovie", "NAME | DESCRIPTION | free", "Add a text catalogue entry"),
        ("deletemovie", "ID", "Delete a catalogue entry"),
        ("index", "[FIRST_ID LAST_ID]", "Start the channel index wizard"),
        ("indexstatus", "", "View indexing progress and checkpoint"),
        ("indexpause", "", "Pause an active index"),
        ("indexresume", "", "Resume from the saved checkpoint"),
        ("indexstop", "", "Stop indexing and retain saved files"),
        ("indexcancel", "", "Cancel an index request or job"),
        ("channel", "", "List indexing channels"),
        ("setskip", "", "Show the index wizard skip instructions"),
        ("comingadd", "YYYY-MM-DD TITLE", "Announce an upcoming title (IST date)"),
        ("comingremove", "ID", "Remove an upcoming title"),
    )),
    ("💎 Membership & verification", (
        ("addvip", "USER_ID PLAN", "Grant VIP membership"),
        ("removevip", "USER_ID", "Remove VIP membership"),
        ("setprice", "[PLAN PRICE]", "Set or view legacy receipt prices; six amounts also accepted"),
        ("setplans", "[SIX PRICES]", "Set all six legacy receipt prices in rupees"),
        ("setstars", "[SIX PRICES]", "Set or view six Telegram Stars prices for new purchases"),
        ("paymentqr", "", "Privately test the configured legacy QR photo (admin only)"),
        ("makecode", "DAYS [USES] [HOURS]", "Generate a VIP redemption code (defaults: 1 use, 24h)"),
        ("makecoupon", "PLAN PERCENT USES HOURS", "Create a Stars discount coupon"),
        ("verifyon", "", "Enable single-step verification"),
        ("verifyoff", "", "Disable verification"),
        ("setverify", "HOURS", "Set verification validity"),
        ("verifystages", "1", "Keep one verification step"),
        ("verifystatus", "", "View verification configuration and status"),
        ("verifyresetme", "", "Reset only your own verification"),
    )),
    ("📢 Force Subscribe & group search", (
        ("fsubadd", "CHANNEL_ID [JOIN_LINK]", "Add a required channel or group"),
        ("fsubremove", "CHANNEL_ID", "Remove a manually added channel"),
        ("fsubon", "", "Enable Force Subscribe"),
        ("fsuboff", "", "Disable Force Subscribe"),
        ("fsublist", "", "List required channels and setup status"),
        ("groupfilteron", "", "Re-enable auto-filter in the current group (group administrator)"),
        ("groupfilteroff", "", "Disable auto-filter in the current group (group administrator)"),
        ("groupguard", "[on/off | FEATURE on/off]", "Manage group spam, links, bad words, smart search and activity (group admins)"),
        ("groupbad", "[list/add/remove WORD]", "Manage exact blocked words in the current group"),
        ("grouptop", "", "Show weekly active members (group admin)"),
        ("groupinactive", "[DAYS]", "Show observed inactive members (group admin)"),
        ("groupmod", "warn/mute/unmute/ban/unban", "Reply to a member to moderate; protects administrators"),
        ("pmsearchon", "", "Enable private search"),
        ("pmsearchoff", "", "Disable private search"),
    )),
    ("🎬 File settings", (
        ("deleteon", "", "Enable auto-delete of new private and enabled-group messages"),
        ("deleteoff", "", "Disable auto-delete and cancel pending deletions"),
        ("setdelete", "MINUTES", "Set general auto-delete timeout (group searches stay 10 minutes)"),
        ("protecton", "", "Enable file protection and lock browser access"),
        ("protectoff", "", "Disable bot delivery protection"),
        ("streamon", "", "Enable browser streaming and downloads"),
        ("streamoff", "", "Disable browser streaming and downloads"),
        ("streamstatus", "", "Check streaming setup"),
    )),
)

def entries(sections):
    return [entry for _, rows in sections for entry in rows]


def command_names(sections):
    return {name for name, _, _ in entries(sections)}


def command_menu(sections):
    return [(name, description) for name, _, description in entries(sections)]


def command_text(sections, heading):
    return heading + "\n\n" + "\n\n".join(
        name + "\n" + "\n".join(
            "/" + command + (" " + args if args else "") + " — " + description
            + ("\n  " + usage_examples.example_line(command) if args and usage_examples.example_line(command) else "")
            for command, args, description in rows
        ) for name, rows in sections
    )


def command_pages(sections,heading,note=""):
    """Telegram text must stay below 4096 UTF-16 units; all commands are still listed."""
    pages=[]
    page=heading
    blocks=[command_text(((name,rows),),"").strip() for name,rows in sections]
    if note: blocks.append(note)
    for block in blocks:
        candidate=page+"\n\n"+block
        if len(candidate.encode("utf-16-le"))//2>3900:
            pages.append(page)
            page=heading+"\n\n"+block
        else:
            page=candidate
    pages.append(page)
    return pages


def admin_sections(primary=True):
    if primary:
        return ADMIN_SECTIONS
    return tuple((heading,tuple(row for row in rows if row[0] not in {"backup"})) for heading,rows in ADMIN_SECTIONS)


def owner_command_menu(primary_owner=True):
    # Telegram limits each menu scope to 100; retain the new commands and primary actions.
    # /commands still shows EVERY registered command, including less-used commands/aliases.
    commands=command_menu(MEMBER_SECTIONS)+command_menu(admin_sections(primary_owner))
    secondary={"help","allcommands","movies","fontcancel","voicecancel","supportcancel","verifystages","setskip","verifyresetme","logtest","indexcancel"}
    primary=[entry for entry in commands if entry[0] not in secondary]
    return (primary+[entry for entry in commands if entry[0] in secondary])[:100]


def features_text():
    # Add new user-visible functionality here, one checked feature per line.
    # Keep the complete list below Telegram's 4096 UTF-16 character limit.
    return (
        "⚙️ JK • ALL FEATURES\nOpen ⚡ Advanced Features for member tools.\n\n"
        "🔎 SEARCH & CATALOGUE\n"
        "✅ Movie / Series Search\n"
        "✅ Smart Search & spelling suggestions\n"
        "✅ Language, Quality, Year, Season & Episode filters\n"
        "✅ Recent & Trending\n"
        "✅ Result links / buttons\n"
        "✅ Direct Page Jump (tap JUMP PAGE; actual page count)\n"
        "✅ Number keypad, First / Last & Back / Next\n"
        "✅ Send All (current page)\n"
        "✅ Automatic group search (no enable command)\n"
        "✅ Group welcome and join-notice cleanup\n"
        "✅ Opt-in group anti-spam, anti-link & bad-word filter\n"
        "✅ Group smart auto-filter & activity reports\n"
        "✅ Group administrator protection, warn, mute & ban\n"
        "✅ Group movie title & clickable requester mention\n"
        "✅ Movie Details • title, available file quality & language\n"
        "✅ Official trailer search\n\n"
        "📂 FILE DELIVERY\n"
        "✅ Telegram file delivery\n"
        "✅ Auto-delete messages, searches & files\n"
        "✅ Permanent /start welcome & main menu\n"
        "✅ Group search message + result auto-delete (10 minutes)\n"
        "✅ Browser Streaming (media server setup required)\n"
        "✅ Browser Download (requires unprotected delivery)\n"
        "✅ Premium Audio Info (actual audio / subtitle tracks)\n"
        "✅ Custom Caption\n"
        "✅ File protection controls\n\n"
        "💎 VIP & FREE ACCESS\n"
        "✅ Single-step free verification\n"
        "✅ Premium skips verification\n"
        "✅ Force Subscribe (configured channels/groups)\n"
        "✅ Telegram Stars automatic VIP activation\n"
        "✅ Previous BharatPe receipt / UTR review by admin\n"
        f"✅ Free Trial — {extras.TRIAL_MINUTES} minutes, once per account\n"
        f"✅ Refer & Earn — {extras.REFERRALS_PER_REWARD} qualifying invitations = {extras.REWARD_DAYS} day VIP\n"
        "✅ VIP Badge & My VIP (expiry / remaining time)\n"
        "✅ Redeem VIP codes directly (no command)\n"
        "✅ Stars discount coupons\n"
        "✅ VIP expiry reminders (24 hours)\n\n"
        "🎨 PREMIUM TOOLS\n"
        "✅ Stylish Fonts (copyable Unicode)\n"
        "✅ Hindi / English voice generation\n\n"
        "👤 MEMBER TOOLS\n"
        "✅ Watchlist / saved movies\n"
        "✅ Private History\n"
        "✅ Last File (reopen)\n"
        "✅ New Movie / Series Alerts\n"
        "✅ Coming Soon (owner-announced dates)\n"
        "✅ Surprise Me (random catalogue suggestion)\n"
        "✅ Recommended files\n"
        "✅ Anonymous Referral Leaderboard\n"
        "✅ Feedback / Rate Bot (1–5 stars)\n"
        "✅ Private Support Tickets\n"
        "✅ Opt-in Announcements\n"
        "✅ English / Hindi / Tamil / Telugu menus\n"
        "✅ Movie Requests & private match notifications\n"
        "✅ My Requests & cancellation\n"
        "✅ Follow Series / New Episode Alerts\n"
        "✅ Favourite Actors\n"
        "✅ Report File (quality, audio, wrong file, playback)\n"
        "✅ Live Bot Status\n"
        "✅ Own Group Clone Bot (secure token setup; shared hosting)\n"
        "✅ Clone-specific group filters, welcome & Force Subscribe\n"
        "✅ Configurable paid Clone Plans & automatic expiry\n"
        "✅ AI & Developer Studio (manual orders)\n"
        "✅ Custom Bot Setup Service\n"
        "✅ AI Logo Maker • manual delivery\n"
        "✅ Natural AI Voice • manual delivery\n"
        "✅ Service quotes, Stars checkout & order tracking\n"
        "✅ Sponsored Ads & Paid Promotion\n"
        "✅ Admin-reviewed Stars ad booking & automatic expiry\n"
        "✅ Manual text post • title, year, details & Get File (all members)\n"
        "✅ Post to Channel • remember your verified channel; Change Channel anytime\n"
        "✅ Get File & Get Premium buttons on channel posts\n"
        "✅ Private Support\n\n"
        "🛡️ ADMIN & BOT MANAGEMENT\n"
        "✅ Anti-spam cooldown\n"
        "✅ Ban / Unban\n"
        "✅ Admin Panel & VIP Dashboard\n"
        "✅ Users & file statistics\n"
        "✅ Channel indexing (pause, resume, cancel)\n"
        "✅ Duplicate File Manager (report only)\n"
        "✅ Private database backup\n"
        "✅ Error logs & speed check\n"
        "✅ Custom Welcome message\n"
        "✅ Rate-limited new-member admin notification\n"
        "✅ Private log channel: new members, verified users & Premium activations\n"
        "✅ Advanced Analytics\n"
        "✅ Database Health Monitor\n"
        "✅ Admin ticket inbox, reply & close\n"
        "✅ Scheduled Broadcasts (confirmed, opt-in)\n"
        "✅ Custom Broadcast (text/photo/video + optional link; opt-in)\n"
        "✅ Broadcast, maintenance & settings\n\n"
        "Share only owned/licensed media. Some features require setup, Telegram permissions or external services."
    )


async def sync_menus(bot, admin_id, delegate_ids=()):
    """Publish scope-specific command menus. Access checks remain in handlers."""
    from telegram import BotCommandScopeDefault, BotCommandScopeAllPrivateChats, BotCommandScopeChat
    member = command_menu(MEMBER_SECTIONS)
    owner = owner_command_menu()
    # Only group-capable commands in default scope; private scope has the full member list.
    group = [(name, desc) for name, desc in member if name in {"start", "search", "movies", "commands", "allcommands"}]
    group += [(name,desc) for name,desc in command_menu(ADMIN_SECTIONS) if name in {"groupguard","groupbad","grouptop","groupinactive","groupmod"}]
    scoped = [
        (group, BotCommandScopeDefault()),
        (member, BotCommandScopeAllPrivateChats()),
        (owner, BotCommandScopeChat(chat_id=admin_id)),
    ]
    scoped.extend((owner_command_menu(False),BotCommandScopeChat(chat_id=delegate)) for delegate in delegate_ids)
    results = await asyncio.gather(*(bot.set_my_commands(commands, scope=scope) for commands, scope in scoped),
                                   return_exceptions=True)
    if not all(result is True for result in results):
        logging.warning("One or more Telegram command menus could not be updated")
    return all(result is True for result in results)
