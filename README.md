# JK Smart Filter Bot

A PostgreSQL-compatible Telegram media catalogue with Biisal-inspired search and single-step verification
features. This is a compatibility implementation, not an unmodified clone of
[Biisal Filter Bot](https://github.com/biisal/biisal-filter-bot).
Only index and distribute media you own or are authorized to distribute.

## Public JK Cinema website

Send /website in the bot to receive the existing HTTPS service URL with /cinema. Share this link publicly for your authorized media catalogue. Visitors create a username/password account without Telegram. The website includes catalogue search, latest/trending, Watch Online (HTML5 video with byte ranges), browser download, free verification (existing SOFTURL_API if enabled), 15 free file requests per IST day and unlimited VIP. Passwords are scrypt-hashed; session cookies are Secure/HttpOnly. The website dashboard displays registered accounts, distinct signed-in accounts and active accounts in the last five minutes (approximate) only when the signed-in website account is linked to the primary owner Telegram ID (ADMIN_ID). Ordinary members and other admins do not receive these stats from the API. Primary owner can use `/setownercode` in the private bot chat to generate a strong permanent passcode or `/setownercode YOUR_PRIVATE_CODE` to set a 8–128-character passcode (letters, numbers, at least six distinct characters; longer random passcodes are recommended). It is reusable until rotated, hashed with scrypt, and protected by login rate limits. Rotation revokes existing linked owner website sessions. Use Owner Login on any browser without a username/password. The owner's `/website` and passcode setup buttons open a dedicated owner prompt that signs out the session on that browser and requires fresh passcode entry, even if it was already signed in; public links use ordinary login. The existing linked owner account is reused, or a new owner-linked account is created. No automatic VIP or access bypass is granted. Website verification is separate from Telegram verification and unlinked visitors do not need to join Telegram channels. An optional expiring link from My Account connects the website account to the bot; remaining VIP time is moved once, with future VIP and quota shared. Website links require the signed-in account; the same six-hour file grant can be used for both streaming and downloading without recharging the daily allowance while the card remains open. Browser codec support varies (download is the fallback). legacy bot share URLs are unchanged.

Website BharatPe QR checkout is available only when existing BHARATPE_CHECKOUT=on, BHARATPE_QR_FILE_ID and LOG_CHANNEL_ID are valid. Website prices initially copy existing INR plans, then remain independent. Admin /setwebprice lists them; /setwebprice 21 41 81 149 349 599 sets all six plans in the same order as /setprice (week, month, 2month, quarter, 6month, year); /setwebprice month 99 sets one website plan; /setwebprice month 99 30 also changes duration. /webprice and /setwebplans are aliases. A price of 0 disables the plan. Bot prices are unchanged. Only the primary owner can switch Website Premium ON or OFF from the website My Account menu. OFF gives all signed-in website users unlimited access without verification or new paid checkout; ON restores regular website quota and VIP, revoking issued website file links. Bot membership and existing payment records are untouched. The old bot command and admin toggle have been removed. Owner-only `/webresetpremium` previews active website VIP counts, then requires a one-time confirmation within two minutes. Confirmation removes active website VIP from all website accounts and revokes affected website media links. For linked accounts the current bot membership expiry is remembered and suppressed on the website only; any subsequent change to the bot membership expiry can restore shared website VIP. No Telegram VIP records are modified. Account credentials, existing payments, pending receipts, prices and daily quota history remain unchanged. Pending approvals or future purchases can grant website VIP again. Existing in-progress media transfers may finish. UTRs share the existing unique payment table; manual receipt approval is required. Admin /webpayments lists pending website payments. The Telegram Mini App instead uses Telegram Stars invoice links and existing confirmed-payment membership activation. No new required variables. Optional WEB_PORTAL_ENABLED=0 turns off public website. Website passwords and session credentials are excluded from the Telegram backup; protect and back up the database through the hosting provider. No email/password-reset service is configured, so users must keep their password safe. The public landing page is crawlable and has a canonical URL, robots.txt and sitemap.xml. Submit the sitemap in Google Search Console; indexing and ranking are not guaranteed. Optional GOOGLE_SITE_VERIFICATION is the HTML meta-tag token provided by Search Console. The supplied Google HTML verification file is served at `/google30b31ce5c2f0cbaa.html`; it is included in the Docker image and must remain available to retain verification.

## JK Cinema website entry and daily file allowance

Open **JK CINEMA** on /start or send /app or /cinema in the private bot for the standalone HTTPS browser website, not an embedded Telegram WebApp dashboard. Primary owner opens the passcode prompt. Public website links remain shareable. Old Telegram Mini App messages and routes remain supported for compatibility unless MINI_APP_ENABLED=0; use a fresh /start message for the new button. Telegram's browser settings determine whether it opens its in-app browser or the device browser.

Free users may receive 15 media files per day across search, posts, Mini App and batch delivery. VIP and admins are unlimited. The persistent allowance resets at midnight IST; /limit displays remaining files. Verification and subscription checks precede the reservation, and known Telegram rejections refund it; ambiguous network failures may consume an allowance to prevent duplicate deliveries. Existing shareable browser URLs remain subject to their original policy, not this per-user Telegram delivery allowance. No catalogue rows or memberships are deleted.

## Owner-only Koyeb redeploy

On the main bot, the primary owner (`ADMIN_ID`) can send `/deploy` (alias `/redeploy`) in a private chat, then confirm within 60 seconds. This requests a fresh build of the currently configured Koyeb service and branch. Groups, other members, delegates and clone-mode installations cannot trigger it. Requests are single-use and have a five-minute local cooldown; an accepted request is not proof that the new deployment is healthy.

One-time setup: create a Koyeb API token in your Koyeb account settings and add it as a secret-backed environment variable named `KOYEB_API_TOKEN` on the main service. Koyeb provides `KOYEB_SERVICE_ID` automatically. Keep the token private; do not paste it into Telegram, Git, or log messages. The token can have broad account permissions, so restrict its scope where available and revoke it if exposed. Deploy once from the Koyeb dashboard to load the new settings and code. Never override the built-in service ID. If auto-deploy is enabled, a Git push may already have triggered a deployment.

The command never accepts a user-specified service, branch, URL, or token. It does not wipe the database or change environment settings. The bot must already be reachable; use the hosting dashboard if it is offline. A service restart may briefly interrupt responses or running jobs. Monitor the deployment in Koyeb before starting another.

## Instagram Reels

Tap **📸 Instagram Reels** on the welcome menu, paste a full public Instagram Reel URL in private chat, or use `/reel https://www.instagram.com/reel/EXAMPLE_ID/` (replace the example with an actual authorized Reel). The bot returns an available MP4 up to 45 MiB. It prefers and merges the original separate video/audio streams when available (FFmpeg stream copy), verifies the output audio track with FFprobe, and labels the result. If Instagram does not expose audio, the caption identifies that limitation. Telegram autoplay may be muted; tap the player to unmute. Download only content you own or have permission to save. Private, login-required, restricted, and unavailable Reels cannot be downloaded. The downloader is best-effort and Instagram may block server requests. One job per instance is allowed, with a per-user cooldown and bounded download time, so catalogue processing does not wait for Reel downloads. Temporary files are removed after delivery or failure. No credentials or extra required variables; optionally set `REELS_ENABLED=0` to hide/disable the downloader. Redeploy with the updated requirements to install yt-dlp.


## Multiple database channels

Open `/admin` → **Database** (or `/channel`). Add a channel by numeric ID or forwarded post, after adding the bot as administrator and confirming you have permission to distribute its media. Registered channels receive automatic indexing of supported new posts by default; **Auto Index** toggles this globally. Use `/index` for older posts, one historical scan at a time. A running scan automatically resumes from the last committed message after redeploy or restart; manual pause/cancel is respected and a temporary startup failure is retried. Removing a channel disables future indexing and cancels its unfinished checkpoint without deleting saved files. Settings persist across restarts, including removal of a channel initially configured by environment variable. Counts show tracked unique files per channel; historical catalogue rows with no recorded source are preserved and can be attributed by re-indexing their channel. The same file can count in multiple channels but appears only once in the catalogue.

## Deploy on Koyeb

Keep your existing Dockerfile-based service, branch, environment variables, and Neon database.
The database migration only adds settings and columns; it does not clear existing files,
users, members, UTR requests, Stars orders, or previous verification validity.
Use a private database backup before a production update. Don't run two webhook bots with the
same token. The Dockerfile includes the history indexer, index wizard and filter helper.

### Deployment variables — complete list

Koyeb → your app/service → Settings → Environment variables. Use the Dockerfile
builder on the `main` branch, expose HTTP port `8000`, and use the service's own
public HTTPS domain. A copyable template is available in
[VARIABLES.env.example](VARIABLES.env.example). The example values are placeholders; replace them
privately in Koyeb. The application reads environment variables directly, not a
local .env file.

#### Required for the main bot

| Variable | What to enter / where to get it |
| --- | --- |
| `BOT_TOKEN` | Your bot token from Telegram BotFather. Secret. |
| `ADMIN_ID` | Your own numeric Telegram user ID (not a username or channel ID). |
| `DATABASE_URL` | Your Neon/PostgreSQL connection string, including database credentials; use your existing database when redeploying. Secret. |
| `WEBHOOK_URL` | The public HTTPS domain of your running Koyeb service, e.g. `https://your-service.koyeb.app`. Do not use the Koyeb dashboard/deploy link. The bot adds the Telegram webhook path itself. |
| `WEBHOOK_SECRET` | A private random string using letters, digits, underscores and hyphens. Generate a 32-byte random value with Python: `python -c "import secrets; print(secrets.token_urlsafe(32))"`. Secret. |

`PORT=8000` is recommended and is the default when not set. Match the Koyeb
service's exposed HTTP port to this value.

#### Optional — required only for the feature you want

| Variable | Value / purpose |
| --- | --- |
| `API_ID` | Numeric Telegram API ID from my.telegram.org. Set both this and API_HASH for MTProto history indexing, browser streaming/download. |
| `API_HASH` | Matching Telegram API hash from my.telegram.org. Secret. Without the pair, history indexing can use slower Bot API mode and media preview/browser streaming are unavailable. |
| `INDEX_CHANNEL_ID` | Optional initial authorized source channel ID, e.g. `-1001234567890`. Add the bot as admin. Manage more sources in /channel without changing Koyeb variables. |
| `LOG_CHANNEL_ID` | Numeric private log channel ID; required for previous BharatPe receipt/UTR review and optional log notifications. Give the bot permission to post; choose a channel visible only to trusted administrators. |
| `AUTH_CHANNEL` | Numeric required-join channel/group ID. Configure only if you want Force Subscribe. Make the bot admin in that chat. |
| `AUTH_CHANNEL_LINK` | Correct public Telegram join URL or private invite for AUTH_CHANNEL; optional if the bot can resolve or create a join link. Do not set a link without the ID. |
| `SOFTURL_API` | Your SoftURL API key; required to enable free single-step verification. Secret. Verification can be enabled by admin after configuration. |
| `VERIFY_VIDEO_ID` | Optional Telegram video file ID for How to Verify. Admin can instead send the tutorial as a video with caption `/verifyvideo` in private chat to save/replace it persistently. The saved video overrides the variable; text instructions are fallback. |
| `VERIFY_HOURS` | Initial verification validity, default `12`; valid range 1–168 hours. Existing saved settings are retained on redeploy; /setverify updates them. |
| `WELCOME_PHOTO_ID` | A Telegram photo file ID obtained by sending a photo with caption /welcomephoto to this bot as owner. Leave unset for text welcome. |
| `AUTO_BACKUP` | Set to `on` for daily private database backups to the owner while the bot is running. Default `off`. |
| `CLONE_ADMIN_ID` | Optional for an independent clone only. Recipient Telegram numeric ID; both this member and primary `ADMIN_ID` can manage that clone. Ignored on the original bot. Legacy configurations only. |
| `CLONE_MODE` | Legacy independent deployments only. Leave omitted or `0` on the main bot. Existing independent bots must keep their separate token and database. |
| `KOYEB_PUBLIC_DOMAIN` | Koyeb-provided public hostname used as a WEBHOOK_URL fallback in clone mode only; do not set manually if Koyeb provides it. For the main bot, use WEBHOOK_URL. |

#### Optional payment variables

- `BHARATPE_QR_FILE_ID` is the same bot’s QR photo file ID.
- `BHARATPE_CHECKOUT` defaults to off; only explicit on with a QR ID and private
  LOG_CHANNEL_ID enables manual QR checkout. Telegram requires Stars for digital VIP;
  enabling a competing checkout may violate its rules and restrict the bot.
  Previous receipts remain reviewable without enabling checkout.
- `PAYTM_MID` and BharatPe merchant/token credentials are not needed.
- `INDEX_STORAGE_ID` is not used by the current authorized channel indexer.

VIP, Stars, referrals, free trial, support tickets, captions, anti-spam, fonts,
voice, welcome text, ratings, recommendations, analytics, announcements and
duplicate reporting do not need additional environment variables. Their
settings are managed by the bot/admin and persisted in PostgreSQL.

**Existing service:** keep your currently working values and database. Redeploy
after updating the repository. Do not replace actual values with the examples,
remove working optional settings unintentionally, publish credentials in GitHub,
or include them in deploy links or screenshots. Use Koyeb secrets/private
environment settings for credentials. Rotate any tokens or passwords previously
exposed. Docker installs the required dependencies automatically.

## Retired features

Gift VIP, Create Clone Bot, AI & Developer Studio (Bot Setup, AI Logo Maker, Natural AI Voice, My Orders), Advertise, Sponsored, Recent Files and My Tickets are no longer offered in member menus or command lists. New service, clone and advertising bookings and payments are disabled, including old checkout buttons. The existing Premium offline text-to-speech tool is unaffected. Support still works.
Previously issued Stars invoices still settle to their original recipient, and
existing VIP memberships are unchanged. Previously deployed independent bots
retain their database ownership and webhook safety checks. No database deletion
or environment variable change is required.

## Force Subscribe using Koyeb variables

- `AUTH_CHANNEL` — Telegram channel/supergroup/group ID, e.g. `-1001234567890`.
- `AUTH_CHANNEL_LINK` — optional matching Telegram join link. If omitted, the bot
  uses a public username or creates an additional private direct-join invite.
  For automatic private invites, grant the bot permission to invite users.
- Make the bot an administrator in the specified chat before deploying. A valid
  new/changed configuration automatically enables Force Subscribe. The existing
  manual chats and database are retained. Changing the ID replaces the previous
  variable-managed chat; removing both variables removes that managed chat only.
  An explicit /fsuboff remains off across restarts until the variables change.
- /fsublist reports whether configuration succeeded and the gate is ON/OFF.
- The latest blocked file or Send All request is saved for up to one hour. Joining all required chats automatically resumes it in the private bot, subject to the existing verification and maintenance checks. A bounded background check recovers missed membership updates and restarts. Check Again is optional. The bot must be admin in the subscription chats. The existing join-request acceptance policy remains unchanged. An interrupted send can be requested again.
  If setup fails, the previous working settings remain unchanged. A manually
  supplied private invite cannot be matched to a chat ID by the Bot API; use
  the correct link for the selected channel/group. Never commit private invites.
- /fsubadd CHANNEL_ID [JOIN_LINK] still works; with only the ID it resolves a
  public link or creates a private invite. /fsubon and /fsuboff remain available.
  The gate continues to apply to file deliveries, browser streams and quality
  previews for both free and premium users (existing bot-owner exemption remains).
  Join-request links retain the existing pending-request access behavior.

## Response performance

- PostgreSQL connections are reused (2 warm connections, up to 6).
- Slow search and indexing database operations run off the Telegram event loop.
- Up to 12 updates can run concurrently, while updates from the same user stay
  serialized to protect the wizard, verification, payment and batch state.
- Fuzzy search avoids duplicate title comparisons without changing its thresholds.
- Admin-only /speed measures database and Telegram API round-trip times. Actual
  response times depend on the hosting region, network and catalogue size.

## Complete Features and commands menu

The Features button (also /help or /features) lists each member and admin feature on a separate ✅ line, distinguishing conditional services and Premium tools. Keep this list current when adding functionality. The page includes an All Commands button. /commands or /allcommands displays member commands to everyone in private chat and the complete additional admin command list to the configured owner only; group requests direct users to the private bot. Button-only settings are explained under the admin command list.

At startup the bot attempts to publish scope-specific Telegram command menus: basic group commands, full private member commands, and the 100 highest-priority commands in the configured owner's private chat (Telegram's limit). All 119 registered commands remain listed in /commands, including aliases and less-used commands. These menus do not grant privileges; the existing handler authorization checks still apply. If menu registration fails, /commands remains usable and the error is logged. No additional deployment variables are needed.

## Private log channel events

Set the existing `LOG_CHANNEL_ID` to an administrator-only channel and give the bot permission to post. First-time private bot registrations, successfully consumed shortlink verifications, successful Stars payments, approved BharatPe receipts and administrator VIP grants each send a structured event: member name, Telegram username (if set), numeric user ID, bot and event timestamp in IST; verification/Premium expiry and applicable paid amount/plan are included. Replayed registration, verification or payment events do not produce duplicate success logs. Profile lookup on manually approved payments/grants is best-effort; the ID is retained even if details are unavailable. Do not expose this channel publicly. No new secrets or deployment variables needed.

## VIP Club features

The welcome screen now adds the active VIP badge, Smart Search, Movie Details,
Watchlist, History, Redeem Code, Release Alerts and Language. Existing
welcome photo, user-defined welcome message, verification, payment and file actions
are retained. File delivery has Save and Details alongside the existing buttons.
- **Smart Search:** bounded on-device fuzzy matching and spelling suggestions; no paid
  LLM API or automatic claim that an uncertain match is correct.
- **Movie Details:** local catalogue title, year/season/episode tags, languages,
  quality and formats when present in the indexed filenames. Unavailable tags are
  omitted. No external metadata API is required. The official-trailer search button
  is a search link, not a verified direct trailer.
- **Watchlist / History:** save up to 100 file entries, reopen through normal access
  checks and remove entries. History records successful deliveries, keeps up to 50 for
  30 days, and can be disabled or cleared. Private history is never shown to other users.
- **Redeem code:** admin Dashboard has buttons to issue a one-use 7- or 30-day code,
  valid for 24 hours. `/makecode DAYS [USES] [HOURS]` supports 1–365 days, 1–100 users,
  1–720 hours. For example /makecode 2 defaults to one user and 24 hours to redeem. Only the configured ADMIN_ID may create codes; a private non-owner request receives an explicit permission message rather than being silently ignored. Only a hash is stored; one redemption per user, remaining uses and
  expiry are checked atomically. Codes add time to existing valid Premium. Send the full JK-… code alone in the normal private bot chat (no command or button needed). Existing /redeem and Redeem Code button still work; active support or other input modes take priority.
- **Release Alerts:** off by default; members can opt in/out for at most one daily
  digest of newly posted or uploaded authorized catalogue media. Bulk historic indexing
  does not generate alerts. Failed sends are not retried in a burst. Alerts are not
  release-date predictions or a promise that delivery will succeed.
- **Language:** English/Hindi selection persists for the welcome/menu, localized new user
  prompts and reminders. Some existing legacy screens and metadata fields stay in English.
- **Dashboard:** admin-only button shows current user/VIP/file counts, aggregate searches,
  recent history entries, saves, alert opt-ins, completed Stars orders and active redeem codes.
  The 24-hour expiry reminder now links straight to Premium renewal. New data is per-bot;
  legacy records remain in place. No external media provider is used for search or streaming.

## Extra VIP features (no new variables)

The home menu's **⚡ Advanced Features** submenu exposes **Free Trial**, **Refer & Earn** and **Bot Status**; the first two are also on the Premium menu. Admin → Extra Features controls anti-spam, trial, referrals and the optional custom delivery caption. All three switches default ON and persist in PostgreSQL; no existing membership or payment settings are replaced.

- **Anti-spam:** 12 member messages or callbacks in a rolling 10-second window, then an 8-second cooldown, with one warning. Applies to private and enabled filter groups, not owner updates or payment processing. The bounded per-instance limiter resets after a restart; it is not a permanent ban or a guarantee against distributed spam.
- **Free Trial:** available from the Advanced Features, Premium, and verification screens (including failed verification links). One 5-minute VIP grant per registered Telegram account, only if membership is not already active. No payment or renewal; channel membership requirements remain. The claim and VIP grant share one database transaction and the claim survives redeploys.
- **Refer & Earn:** private invite deep link; only a new registered account can be attributed, and only once. The invitee must successfully receive an authorized file through the normal subscription/access flow at least 10 minutes after joining. Three qualifying invites grant one day VIP automatically, extending an existing membership. Self-referrals and duplicate claims are rejected. Reward time is not money; account uniqueness beyond Telegram account IDs cannot be guaranteed.
- **Custom Caption:** owner-only text (up to 240 characters) appended to new file delivery messages, preserving required notices and Telegram's caption length. Reset restores default captions. The caption applies to future deliveries, not old messages.
- **Live Bot Status:** process uptime, current index state, IST check time, catalogue count and measured catalogue database response; database status is cached for up to 20 seconds. Existing admin /speed still tests Telegram API response.
- **Trailer:** new video deliveries have a public YouTube search button for the cleaned title and year plus “official trailer”. This is a search, not a verified direct video link; no metadata API key is needed. No media-protection or access checks are bypassed.

The optional commands /trial, /refer and /status open the same member pages. Database setup automatically adds the new tables at startup; backups include the settings, trial claims and referral progress.

## Member tools and Bot Management

No new deployment variables are needed. The Features button and /commands list include these additions.

### Members
- **Last File** (/continue): reopen the last file recorded in your enabled private 30-day history using normal file access checks. The bot does not track playback position.
- **Recommended** (/recommend): saved catalogue items and seven-day popularity, excluding the user's enabled recent history. No external suggestions or playback tracking.
- **Referral Leaderboard** (/leaderboard): anonymous qualifying referral scores and the current user's own rank. No member identities are published.
- **Rate Bot** (/feedback): a 1–5 rating per user, editable; the admin dashboard aggregates ratings. Send written feedback through Support.
- **Support** (/support): privately relay each question to the owner with a ticket number and allow owner reply/close. The separate member ticket list is retired. Only status, user ID and timestamps are stored; message bodies are not stored in the database or sent to a log channel. Existing legacy support Reply buttons remain functional. Ticket metadata expires after 90 days.
- **Announcements** (/announcements): optional member subscription to scheduled announcements, off by default.
- **Languages**: English, Hindi, Tamil, Telugu welcome/menu selection. Older screens, technical messages and some prompts stay in English/Hindi.

### Owner: /admin → Bot Management
- **Welcome**: edit the custom start message without a command, and toggle a private new-member notification (maximum one per minute, in addition to the existing configured log-channel notification). First registrations also get a welcome hint.
- **Advanced Analytics** (/analytics): seven UTC days of registered users, active VIP, catalogue count, searches, unique file recipients, ratings and support status. Actual successful member file sends are counted starting with this deployment, not historical sends, browser downloads or playback. The existing popularity write and count use one database statement.
- **Duplicate File Manager** (/duplicates): read-only report of repeated Telegram file IDs and possible same-name/same-size matches. The latter are not proof of duplicates. No record is deleted automatically; review before using the existing deletion command.
- **Database Health** (/dbhealth): live SELECT 1 response timing, optional logical database size (not hosting quota), and a periodic check with a private alert after two consecutive failures and a recovery message. Toggle alerts in Bot Management. Checks run only while the bot process is awake.
- **Support Inbox** (/ticketsadmin): view open/replied ticket metadata, reply privately or close. The original support message remains in the owner's Telegram chat; it is not stored in the database.
- **Scheduled Announcements** (/schedule YYYY-MM-DD HH:MM MESSAGE): uses India time, accepts a future time between 1 minute and 30 days, and creates an admin-confirmed draft. /schedules lists status and /schedulecancel ID cancels. Sends only to opted-in, non-banned registered members, after checking subscription again immediately before delivery. Bounded batches while the service is awake; Koyeb sleep or outages can delay delivery. Batches are claimed before sending to prevent repeated sends after restart, so interruptions can skip a claimed batch. A cancelled in-flight delivery may finish. No announcement is scheduled by deploying this code.

New settings, counters, ratings, ticket metadata, subscriptions and schedule data are added automatically by database setup and included in backups. Telegram's owner menu is capped at 100 commands; the complete text command list is paginated when necessary.

## VIP upgrade — member buttons and owner controls

No additional deployment variables, tokens or payment credentials are required.
Use the existing service and database; new tables/columns are additive.

The compact /start menu has one **⚡ Advanced Features** button for Smart Search, Movie Details, Watchlist, History, Redeem Code, New Movie Alerts, Language, My VIP, Discount Coupon, Coming Soon, Surprise Me, Free Trial, Refer & Earn, Bot Status, Last File, Recommended, Referral Rank, Feedback, Announcements and Support. A Back button returns to the main menu. Existing commands and shortcuts in other relevant screens (such as Premium and file delivery) still work. The Features help page links to this submenu and keeps the full feature list.

| Member feature | Command / behavior |
| --- | --- |
| 👑 My VIP / VIP Badge | `/vip` — active/free/expired card, actual expiry in IST and remaining time, renewal buttons. |
| 🔔 New Movie / Series Alerts | `/alerts` — opt-in daily digest of newly added authorized catalogue entries (not bulk index imports). |
| 📅 Coming Soon | `/coming` — owner-entered upcoming title and date, not a guaranteed release or availability. |
| 🎲 Surprise Me | `/surprise` — a random-ish catalogue suggestion using a bounded ID lookup; file delivery still uses normal access checks. |
| 🎟 Discount Coupon | `/coupon CODE` — creates a discounted Telegram Stars invoice; VIP activates only on successful payment. Free VIP codes can be sent directly in private chat; `/redeem` also works. |
| ⏳ VIP Expiry | 24-hour renewal reminder (while service is running), plus exact expiry on the My VIP card. |
| ⭐ Feedback | `/feedback` — change your rating or send written feedback via private Support. |
| 📡 Live Bot Status | `/status` — uptime, index state, catalogue response and IST time. Database probe is cached for up to 20 seconds. |

**Owner commands (private bot chat):**

- `/comingadd YYYY-MM-DD TITLE` — add a date (India time) from today to 365 days ahead.
  Review/remove in Admin → Coming Soon, or use `/comingremove ID`. Listed dates are
  owner announcements, not scraped or automatically confirmed release information.
- `/makecoupon PLAN PERCENT USES HOURS` — example `/makecoupon month 20 5 24` creates a
  coupon for the 30-day plan at 24 Stars instead of 30 Stars, with up to five distinct
  member invoice reservations in 24 hours. Plans: week/month/quarter/year; 5–90% discount
  rounded up to whole Stars (minimum one; must actually reduce the price), 1–100 reservations,
  1–720 hours. Only the hash is stored; share the code privately. A reservation counts
  when its invoice is created, including an abandoned or failed-to-display invoice;
  each user can reserve a code once. Issued invoices retain the saved price even after
  reservation expiry. If an invoice fails to display, contact Support rather than paying
  twice. No VIP is granted by reservation alone. Existing Stars validation remains; previously issued gift invoices still settle correctly.
- `/custombroadcast` — reply to your own unprotected text, photo or video. Optionally
  add a button using `/custombroadcast More info | https://example.com`. The owner reviews
  and confirms within ten minutes; only opted-in, registered, non-banned members receive it.
  Users can opt in via Announcements. It uses the existing bounded schedule worker,
  status/cancellation and anti-duplicate behavior. Sending can be delayed if the host sleeps;
  no broadcast is sent merely by deploying. Use only content and links you have rights to share.
- Admin → Extra Features: Anti Spam ON/OFF and Custom Caption remain configurable.
- The Features button includes the new features, and /commands contains all 108 commands.
  Because Telegram limits its in-app owner command menu to 100, some aliases and less-used
  commands are accessible through /commands rather than the picker.

## Manual movie text posts (members and admins)

- In the private bot chat, use `/post Movie Name` or `/post Movie Name (2026)`.
  `/post` alone or Advanced Features → Create Post prompts for the title. Members
  can use this when private catalogue search is enabled. The bot creates a text-only VIP Cinema
  Collection post with the title, matching file count,
  and available year, season, episode, language, quality and format tags. Tags are
  taken from the latest 200 matching catalogue filenames (when more files exist);
  they are filename labels, not independently verified media attributes.
  The year line is always shown: the admin-supplied year takes priority, otherwise filename year tags are displayed; if none are found, it says Not specified. Other missing tags are omitted. No external metadata lookup or API key is required.
- A **GET FILE** URL button and a text link open the same bot using a persistent
  post key. They show currently matching video/document catalogue entries, not
  a substitute fuzzy title. Existing verification, force-subscribe, ban and premium
  gates still apply to file delivery. If no files are indexed yet, the post says so;
  the link will check the current catalogue again each time. A year in the command
  narrows the search. After creating the draft, tap **POST TO CHANNEL** in the private bot chat,
  enter the target channel ID (e.g. `-1001234567890`) or public username once, and tap
  **CONFIRM POST**. Each member's verified default channel is saved in the database;
  later drafts offer confirmation directly, with **CHANGE CHANNEL** to replace it.
  Both the bot and the requesting member need administrator permission to post
  in that channel, checked again before every publication. The bot sends the original text
  and formatting without a photo or link preview and attaches GET FILE and GET PREMIUM.
  GET PREMIUM opens the bot's existing private VIP plan menu; the private draft-only publish
  button is omitted. Complete confirmation within five minutes. An older photo
  draft needs to be recreated as a text post. No additional environment variables or automatic posting.
  Share only posts and media you are authorized to distribute.

## Users

- /font NAME — Premium-only stylish Unicode names and bios. Use /font or Stylish Fonts
  on the start menu to style the next text; /fontcancel closes the one-shot mode.
  Copy buttons copy the displayed text. English letters/digits receive alternate
  Unicode styles; other scripts are preserved with decorative options. No API key
  or database changes needed.
- /voice TEXT (or /voice hi TEXT, /voice en TEXT) — Premium-only offline text-to-speech voice
  generation in Hindi/English. /voice opens language selection; /voicecancel
  exits. The bot creates short Ogg/Opus notes using eSpeak NG and FFmpeg installed
  by Docker. Voices are synthetic and may sound robotic; Hindi Devanagari text is
  recommended. No external paid API or new environment variables. Text limited
  to 300 characters; two concurrent conversions and a brief per-user cooldown.
- Stylish Fonts and Voice require active Premium. Search and free verification remain available.

- /start — Biisal-style welcome with your existing welcome photo, greeting, Add to
  Group, Features, Premium, Stylish Fonts, Voice, About, Request,
  Trending. /help and /about open functional submenus. The
  bot's own JK branding and configured welcome text are retained. Free Access is
  not a separate start-menu button: file delivery still offers free verification
  or Premium when required, and /verify remains available.
- /support — Support button on the start menu and file delivery for free and Premium members.
  Type one private text message; the bot relays it directly to ADMIN_ID (not
  the log channel). The admin taps Reply and types a response; the member can
  reply again in the bot. No new variables or public support username are
  required. Messages are protected against forwarding, not stored by the bot
  in its database, and limited to 1,500 characters. One message per 30 seconds,
  up to 20 daily; use /supportcancel or /start to leave support mode. The admin
  must have started the bot; normal ban and maintenance rules apply.
- /search TITLE — search by filename or caption; ordinary text also searches.
- Results have a full-width Choose Language row, Quality/Year, Season/Episode,
  and Send All, with page navigation. Private search results omit New Search and
  Home; simply type another title or use /start. The files show names, sizes and clickable
  Telegram links (default) or individual file buttons. Filter buttons open a
  focused choice menu with Back to Main Page. Filters are combined and can be reset.
- Send All opens the private bot with the exact page's files (up to eight).
  Group results and filters are shared by all members of the same group, and stored in PostgreSQL for one hour, including across restarts. Each recipient has independent Send All progress; private search results remain private and expire after an hour or on restart. Normal force-subscribe and verification checks apply;
  verification success offers Get All Files and continues the remaining batch.
  Premium bypasses verification. No additional secrets are needed.
- /verify — request a verification link, when required. The verification confirmation
  offers the original requested file. Active Premium skips verification. The Free
  Access button reports whether Premium is active, verification is OFF, or an
  existing verification is still valid (with remaining time).
- /plans — Payment method chooser, with the configured BharatPe option first and a single
  Telegram Stars button that opens the duration and price submenu; previous-payment review
  stays available when LOG_CHANNEL is configured.
- Already paid via BharatPe? Use the previous-payment button, choose the previously
  purchased plan, and submit the actual UTR. Alternatively use /utr PLAN UTR.
  Admin must check the received transaction independently before approving the request.
  Stars is the default as required by [Telegram](https://core.telegram.org/bots/payments-stars).
  An optional manual QR checkout is separately gated by BHARATPE_CHECKOUT; see below for platform risk.
- /paysupport — payment help
- /request TITLE — request authorized media

## Admin

- /admin — settings and counters; Result mode switches between clickable file links and individual file buttons. /commands — advanced commands; /logs — recent errors
- /verifyon and /verifyoff — keep existing ON/OFF toggle.
- /verifystatus — show the single-step policy, existing validity window,
  whether SOFTURL_API is configured, your Premium/verification status and last
  link check (never secrets). /setverify HOURS changes the validity window.
- Verification is fixed to one step. Existing unexpired verification grants stay
  valid, so a user who already verified won't be prompted again until expiry.
  Active Premium bypasses verification, but a non-premium admin follows the
  same file access gate as other non-premium users. Admin-only /verifyresetme
  clears only the admin's own verification for testing (not their membership).
- **Automatic group auto-filter:** members may add the bot to groups where bots are allowed. Filtering is automatically available in normal groups where the bot is present. Type a title directly; no enable command required. For example, `Example Film 2026` returns matching catalogue entries. Unmatched conversation is ignored. Group results display the searched movie/series title and a clickable mention of the actual requester; this stays on pagination and filter menus. Tap JUMP PAGE X/Y to jump directly: up to 24 pages display numbered buttons; larger catalogues use a numeric inline keypad with First, Last, Clear, Backspace and Go. Search filters remain selected. The bot announces the feature when newly added, if it can send messages. In enabled groups, human newcomers receive a personalized JK welcome with a private bot link. The bot attempts to delete their join service message immediately; this requires the Telegram Delete Messages admin right. Client-only join notices or non-deletable service notices cannot be removed by a bot. Both Telegram membership updates and join messages are handled, with a short persistent duplicate suppression window. Welcome messages follow normal scheduled bot-reply cleanup.
  To receive ordinary group text, make the bot a group administrator or have the bot owner disable Group Privacy using BotFather /setprivacy, then re-add the bot. Enable group joining in BotFather if necessary. Telegram group administrators must allow the addition; the bot cannot add itself or bypass Telegram rights.
  The old group-filter ON/OFF commands have been removed; group admins can remove the bot if filtering is not wanted. Database/log/storage and indexed chats are excluded from automatic searches.
  Files are delivered in private chat under existing subscription, verification and Premium checks; Send All from a group result works for each recipient independently. No extra deployment variable is needed.
- **Chat auto-delete:** automatically ON for 10 minutes on first deployment of
  this update. Both ordinary member/admin messages and bot replies/files expire in private chats, except the bot’s private `/start` and Home welcome message (with or without a photo), which stays available. Earlier welcome messages already queued by an older version are not retroactively exempted.
  Every new group search result and the human search message are scheduled together for deletion after 10 minutes, including explicit search commands. The group-search policy defaults ON independently of existing private settings. Pagination keeps the original message deletion schedule. In newly auto-enabled groups, ordinary unrelated group messages are not deleted. Previously explicitly enabled
  groups preserve their existing cleanup preference. Group-member deletion requires Telegram
  Delete Messages permission. It only applies to new messages; channel posts, database/log/storage
  channels, service/payment messages and private backup files are excluded.
  /deleteon enables both cleanup policies, /deleteoff disables both and cancels queued deletions,
  and /setdelete 10 sets general cleanup delay; group search pairs always use 10 minutes. No extra variable needed.
  Pending deletions survive restarts; deletion may be delayed during downtime or
  Telegram rate limits. Subsequent deployments preserve the configured settings.
- /pmsearchon and /pmsearchoff — private text search toggle
- /protecton and /protectoff — Telegram file forward protection
- **Biisal-style indexing:** in private chat, send /index, forward the channel's
  last message (any message type) or paste its Telegram post link, then enter the
  number of message IDs to skip (0 starts at ID 1). Tap YES to begin or CLOSE to
  cancel. Only the bot must be an administrator of the source channel; the
  configured ADMIN_ID operator does not need a channel admin/owner role. Index
  commands remain restricted to the configured bot operator. Protected channels
  are not indexed. Index only media you have distribution rights to.
  With API_ID/API_HASH set, fast MTProto reads up to 100 message IDs at once.
  Each batch saves metadata and advances its checkpoint in one database transaction;
  progress includes actual scan speed and estimated time. Telegram FloodWait limits
  are respected. An existing Bot API checkpoint upgrades to MTProto on resume
  when both credentials become available, without rescanning saved IDs.
  Without these optional credentials,
  Bot API mode scans confirmed channel message IDs via silent temporary forwards
  to the bot owner's private chat and deletes the forward after reading it.
  This is slower, may briefly show temporary messages and respects Telegram rate
  limits. It never uses protected-channel workarounds. A failed deletion is scheduled
  for retry. /index can also be sent as a reply to an already-forwarded channel post.
  The confirmation is replaced with live progress showing saved, duplicate,
  deleted/missing, non-media, unsupported, error and elapsed-time counts. Pause,
  Resume and Cancel controls work in private chat, with an optional log-channel mirror.
  Only MP4/MKV video/document files are added by the channel index. Existing files
  are not removed; duplicate unique file IDs are skipped.
  /channel lists configured or confirmed historical channels; /indexstatus shows
  the checkpoint, and /indexpause, /indexresume and /indexstop also work.
  /indexcancel closes the active wizard, or cancels an ongoing index.
  /index FIRST_ID LAST_ID remains available for the configured channel, with confirmation.
  The former auto-forward approval workflow and legacy worker have been removed.
  The configured INDEX_CHANNEL_ID still handles future channel posts; choosing a
  different historical channel does not alter that variable.
- **Browser player/download:** /streamstatus reports configuration and protection
  status; the admin panel also has Streaming ON/OFF and Media Status buttons.
  Streaming defaults to ON on first deploy, and the administrator setting is
  preserved across deployments. This update performs a one-time migration to
  Streaming ON and the bot delivery File Protection OFF, revoking old browser
  grants; subsequent admin choices persist. Source-channel restrictions remain
  in effect. Previously delivered protected messages must be requested again.
  All eligible video deliveries show Streaming
  and Download, including locked explanatory controls for protected media. Existing API_ID, API_HASH, HTTPS WEBHOOK_URL (root or /telegram)
  and WEBHOOK_SECRET are required for working browser URLs. A bare public
  Koyeb service hostname is normalized to HTTPS; a full HTTPS URL is preferred. If a legacy catalogue
  row lacks size, Telegram delivery fills it automatically and refreshes the
  buttons. Otherwise a callback offers a secure link or reports what is missing,
  instead of silently hiding the buttons. No new variables are required. Protected
  file mode disables browser links: locked callbacks explain the setting without
  issuing any URL. Admins can enable browser access for authorized content by
  turning protection OFF and requesting a new file. Home is removed from delivery keyboards. New links are permanent, revocable bearer URLs by default.
  Anyone holding a shared link can stream/download without recipient VIP, verification or force-subscribe checks.
  The original issuance still requires normal bot access; file protection, replacement/deletion, issuer ban,
  maintenance and disabled streaming block access. Admin → Permanent Sharing can turn public sharing OFF
  and revoke existing permanent links; new links then expire within three hours or the chat auto-delete duration.
  Existing previously issued temporary links keep their original expiry and authorization checks.
  Existing in-flight transfers can finish. Share only media you are authorized to distribute.
  Playback depends on browser codec/container support, so MKV and HEVC may need
  Download and a compatible player. No transcoding or copying to public storage.
  Only media with known file sizes and supported video types is eligible. The
  service proxies byte ranges through the bot's MTProto session in small pieces,
  with two concurrent transfers per instance. Koyeb network bandwidth, request
  timeouts and Telegram limits determine actual performance. If browser access
  fails, the service can retry a refreshed reference from a successful Telegram delivery. Request the file again if needed; normal Telegram delivery remains available.
- Premium file captions end with Premium Access by default. Existing auto-deletion and custom captions are unchanged.
- /backup — send admin a private compressed database snapshot; keep it secure.
- Existing force-subscribe, membership, broadcast, UTR approval/rejection, delete,
  request, maintenance and ban commands remain.

## Checks and limitations

Run `python -m unittest discover -s tests -v` and `python -m py_compile bot.py history_index.py search_filters.py index_wizard.py`.
Tests use local doubles for Telegram and PostgreSQL when dependencies are not available;
they do not confirm live Telegram, payment, shortlink, or Neon connectivity.
The update does not include every upstream feature (such as AI TTS, referrals, separate
shortener provider credentials or external metadata integrations). No upstream credentials,
external channel IDs, or promotional branding have been copied.


### Command examples in the bot

Open /commands (or /allcommands) for scoped member/admin command examples. Invalid argument prompts display the expected syntax and a concrete example. For redeem code generation, use /makecode 30 (30 days, one member, 24-hour claim window), /makecode 30 1 (same), or /makecode 30 5 24 (up to five members). Only the configured admin can generate codes. Members send their actual issued JK code directly, without a command. Example IDs/codes are illustrative, never actual user credentials. Date examples for scheduling and Coming Soon are calculated in IST. The input prompts for redeem, discounts, support, search/details, post, index, voice, custom captions and welcome messages include examples too. No new environment variables or schema changes.


### Bulk plan price settings (admin, private chat)

- /setplans or /setprice shows the example and current rupee prices for **BharatPe receipts / optional manual QR checkout**. Example: /setplans 21 41 81 149 349 599 (7, 30, 60, 90, 180, 365 days in order). /setprice month 41 still updates a single plan; /setprice also accepts six amounts.
- /setstars displays the independent new-purchase Telegram Stars prices. Example: /setstars 21 41 81 149 349 599. /setstars month 41 also works. These are Stars, not rupees.
- Existing four durations and stored INR prices are retained; new 60-day and 180-day defaults are ₹59/₹149 for historical receipts and 60/150 Stars for new checkout. The admin can edit them. Prices persist in PostgreSQL; startup fills only missing values. Already issued invoices, previously submitted receipts and active expiry dates are not rewritten. New personal invoices and coupon generation use the current Stars prices; existing coupon values are preserved.
- Use actual receipts only and review their received amount before manual approval. The optional manual checkout snapshots price/duration when a QR is displayed.

### Member request alerts, episodes, reports and favourites

- **My Requests**: use Request or /request Example Film 2026, then use
  /myrequests to view or cancel it. A new live upload with a contiguous title
  match (at least five characters) queues a private possible-match notification.
  A bounded background check also finds newly indexed and existing catalogue matches.
  Short titles and ambiguous matches can be matched by the
  owner using /requestdone REQUEST_ID FILE_ID (example: /requestdone 12 42).
- **Episode Alerts**: tap Follow Series on a delivered named episode such as
  Example.Series.S01E02.mkv, or open /episodes and add an exact series name.
  The bot alerts for newly uploaded numbered episodes, once per follow/season/episode;
  bulk historical indexing and unrecognized/multi-episode names do not alert.
  Unfollow any series to cancel its future alerts.
- **Report File**: on a delivered file, choose the problem (wrong title, audio,
  quality, playback, other). Reports are persistent and sent privately to the
  owner when possible. Members can view /myreports; owner can review and close
  from /filereports or the admin panel. Maximum five reports a day, one per file.
- **Favourite Actors**: /favourite saves actor names and searches exact-name
  matches in media descriptions or admin cast tags; the Existing Watchlist remains
  a separate saved-movie list. Owner can add/replace tags with /setcast 42
  Example Actor, Another Actor (replace sample ID/names). Untagged files with
  no actor metadata will not appear; description matches are not verified cast.
- No new deployment variables. New buttons and commands are in Advanced Features;
  the background worker checks for alerts approximately every five minutes while
  running. Notifications use ordinary file-access checks, not VIP bypasses.
  Private auto-delete still applies to notification messages; status lists persist.

## VIP Welcome Card and Smart Cache

- After a confirmed Stars purchase (including gifts), legacy approved payment,
  redeemed VIP code, free trial, earned referral reward, or admin grant,
  the recipient gets a compact VIP Welcome Card with the actual membership
  expiry in IST and a coloured My VIP button. Direct grants show the member's
  known first name when available; other notifications use their Telegram ID.
  The card is a styled Telegram text message, not a separate generated photo.
  Grants, payment validation, deduplication, prices and existing access policies
  are unchanged; a blocked recipient DM never undoes a committed grant.
- Smart Cache is on automatically: up to 256 named search-result pages are
  kept in process memory for 30 seconds. Search mode, filters, page and
  strict/spelling-suggestion options are part of the key. Catalogue mutations
  through the bot (including channel/history indexing) invalidate cached
  results after commit. Deploys start with an empty cache; external database
  edits may take up to the TTL to appear. No user data, access decisions,
  verification, subscription, file grants or payment decisions are cached.
  The result-link setting is read live on every search. Admin /speed shows
  entry, hit and miss counts for the current process. No new variables needed.

## VIP Payment Club and legacy QR diagnostics

The /plans menu groups each payment method into one button, showing the configured
BharatPe option first and Telegram Stars next. The Stars submenu uses saved prices
and durations with native coloured plan buttons and direct checkout. The main menu
retains redeem, coupon, My VIP, free trial, referral, payment help and previous-receipt
review when enabled. Payment eligibility and configuration are unchanged.
Every Stars plan is still a one-time purchase; a successful Telegram payment
extends membership and sends the VIP welcome card. No prices are reset.

Telegram requires Stars for in-bot digital purchases. Stars remains the default.
At the operator’s explicit request, optional manual QR checkout is also available
with `BHARATPE_CHECKOUT=on`. Enabling it for digital VIP purchases conflicts with
Telegram’s requirements and may lead to restrictions; keep it off for compliance.
A valid QR file ID and private `LOG_CHANNEL_ID` are also required.
Existing BharatPe receipts remain reviewable via the UTR flow. To verify a saved QR photo privately:

1. Send the photo to this bot as an admin, with caption `/paymentqr`.
2. Copy the returned Telegram photo file ID into Koyeb's
   `BHARATPE_QR_FILE_ID` variable and redeploy.
3. Run `/paymentqr` (or Admin → Legacy QR Check) in a private bot chat.
   This checks for a missing or malformed value and tries to display the photo.
   This command is an admin-only diagnostic. Telegram
   file IDs must belong to the same bot that uses them.

The Payment Help page links to existing support and receipt review. It never
requests OTPs, UPI PINs or card details. No new provider credentials are needed.
If enabled, the QR option shows saved rupee prices, snapshots the chosen price and duration in PostgreSQL, and sends the actual UTR to the configured private review channel. No VIP is granted until an authorized admin approves after verifying actual receipt. Approval is atomic and a UTR cannot be reused. Existing payments are preserved.

## JK branding and entry menu

The compact entry menu includes direct Support and moves Stylish Fonts, Voice, Request and Trending to Advanced Features. New VIP redemption codes start with JK-; existing VJ- codes remain accepted and unchanged in the database.


### Optional group guard (group administrators)
- Add the bot as a group admin with Delete Messages and Restrict Members privileges.
- Run `/groupguard on` inside the group. Defaults after opt-in: anti-spam (six messages in eight seconds or three repeated messages), anti-link, configurable bad-word filter, high-confidence smart auto-filter and activity tracking. `/groupguard off` disables these extra features without disabling existing auto-filter.
- `/groupguard spam|links|badwords|smart|activity on|off` controls individual features. `/groupbad list/add/remove WORD` controls the exact whole-word/phrase list.
- `/grouptop` reports the last seven UTC days; `/groupinactive 7` lists previously observed current members, not a complete roster. Counts, display names and last-seen times only; no message bodies stored in PostgreSQL. Activity and warnings expire after 90 days.
- `/groupmod warn|mute|unmute|ban|unban` while replying to a member. Mute lasts 10 minutes; unban also accepts the user ID. Actions are scoped to the current group; administrator and bot targets are protected. No automatic bans. Existing movie search, welcome, auto-delete, VIP and payment behavior remain.


## Discontinued paid services — existing orders only

New clone, sponsored promotion and Studio service orders are closed. Their buttons and listed commands have been removed, and old payment invoices can no longer initiate a charge. Already-confirmed payments are still recorded; no customer data or paid membership is deleted. Old ad placements are no longer displayed. Review any remaining purchased ad time with the customer and arrange an appropriate refund through payment support. Existing paid group clones retain their original expiry and webhook service; new enrollment links are disabled. Keep any existing CLONE_FACTORY_KEY private and unchanged while existing clones need it.

Unlisted legacy admin recovery commands in private chat only: `/ads`, `/adreject ID`, `/adstop ID`, `/serviceorders`, `/servicereject ID`, `/servicedeliver ID` (reply to finished work), `/servicerefund ID CONFIRM`, `/cloneusers`, and `/cloneadminrelease USER_ID CONFIRM` (expired/unpaid clones only). Members can still disconnect expired or unpaid clones using their existing release commands. These are not new purchase options. Use /paysupport for previous payments. No new deployment variables are needed.

### JK Cinema web library

Continue Watching saves playback position to the signed-in website account; Download History lists authorized download requests since this update (not completed transfers). Private Owner shows aggregate website metrics only to the linked primary owner. Install App uses the browser's install or home-screen feature and requires internet for media. Existing verification, VIP rules and daily quota still apply, including new playback grants.

Members can message support from the website. The primary owner can open Support Inbox from Private Owner or Support, read member threads, and reply. Conversations are account-scoped, text-only, and refresh while open. The latest 100 messages appear in each thread.

### External playback

Watch Online includes Android MX Player, PLAYit and VLC launch options and a private network-stream URL fallback. External apps cannot use the website cookie: the temporary bearer URL inherits the original authorized file grant, expires no later than it or the session (up to six hours), and is revoked on sign-out or grant revocation. Keep it private. External playback uses the same quota grant, and the website cannot track its playback position. Android intent launching depends on the installed player version and browser; use the player's Open Network Stream option if supported. The media server now retains up to 16 MiB of recent authorized aligned chunks in memory and releases abandoned reads on disconnect, with three bounded stream slots. Uncached seeks remain dependent on Telegram and hosting bandwidth.

Streaming fix: the installed Pyrofork 2.3.45 creates a fresh media DC session on each stream_media call. The web stream service reuses its own authorized per-DC memory sessions for document/video ranges, with two bounded requests in flight per range and six RPC slots overall. External-player handoff removes the browser source to release its competing HTTP request. Unsupported file IDs or CDN redirects keep Pyrofork's original download behavior. Existing authorization, quota, and file-grant checks stay in place.

Private Owner → Manage Members lists registered website usernames, current VIP expiry and linked status. The primary owner can grant 1–3650 days by selecting a member; active expiry is extended. Linked members receive shared website/Telegram VIP under the existing membership model. A manual grant is audited separately from payments, retries are idempotent, and the member receives an Owner-granted VIP notice. No automatic admin access is enabled.


### JK Music Zone

The **Music Zone** link opens `/cinema/music`, using the existing account session. Search by track, artist, movie/album, or language. The separate catalogue is intentionally empty until original or properly licensed tracks are provided. No external music scraping or downloads are performed. Add authorized local audio files under `music_library/` and list them in `music_library/manifest.json` as a JSON array of entries with `id`, `file`, `title`, `artist`, `album`, `language`, `authorized: true`, and `download: true` only where download distribution is authorized. The Docker image copies the directory. Existing website verification and browser-media access settings apply; music does not consume the cinema file quota. Only listed local audio files are accessible; no user-supplied URLs are fetched.

#### Online music

Set `YOUTUBE_API_KEY` as a Koyeb secret environment variable (restricted to YouTube Data API v3). The Music Zone defaults to India's YouTube trending music chart and searches public embeddable music video metadata on request. The official visible YouTube player provides playback, subject to YouTube availability/ads and embedding permissions; no YouTube media is downloaded, proxied, extracted or stored and no VIP purchase is required for the official player. The local authorized music library remains independent. Search metadata is cached for 15 minutes, trending metadata for 30 minutes, with a per-process cap of 90 new search calls per 24 hours to help stay within the provider's quota. The API key stays server-side.

Music Zone remembers the selected song, last search, language and tab in account-scoped browser storage for up to 24 hours after last activity; after a page reload the user can explicitly resume. The local authorized audio player saves position and uses the browser Media Session API where supported, including normal media controls when the device is locked. YouTube playback remains in the official visible player; background or screen-off playback is not enabled or guaranteed.

Music responsiveness: bounded concurrent YouTube metadata calls (four at once), single-flight identical searches, immediate cache hits without waiting for unrelated connections, and cancellation of outdated browser requests. Playback and buffering remain under the official player and network conditions.

Cinema search responsiveness: partial indexes for the eligible catalogue, optional PostgreSQL trigram index for title substring matching (standard search remains when unavailable), latest/search pagination before per-account watch-progress lookup, and cancellation of obsolete browser catalogue loads. Stream range behavior and membership gates remain unchanged.

### Automatic new-upload Web Push

The Android APK opens the browser. Members may tap Enable Notifications once and grant browser/Android permission. The website uses browser Web Push, a service worker and a server-generated persistent VAPID key pair in PostgreSQL. No Firebase/API key or daily owner command is needed. An automatic worker checks for newly indexed eligible movie files about every 45 seconds and sends a generic batch notification to opted-in, still-valid website sessions. Large backfills may produce multiple grouped notifications; no historical uploads are sent on initial subscription. Closing the page does not prevent Push where the browser/OS supports it, but force-stopping the browser, disabled notifications, battery restrictions, expired sessions or offline devices can delay/prevent delivery. Notifications stop after logout or unsubscribe. Only supported Google/Mozilla push endpoints are accepted; the browser receives only the public VAPID key.

Only successful website shortlink verifications update a dedicated website-only live counter visible in Private Owner. The latest website member, validity, today's IST count and total since this website-only version went live refresh every 10 seconds while the owner dashboard is open. Telegram bot verification logging is unchanged; website verification never sends a log-channel message. Counts are incremented in the transaction that consumes the website verification token.

### Music Zone thumbnails and Golden Ticket payment

Music Zone displays actual public thumbnail metadata for YouTube results from the existing YouTube Data API. Playback remains in the official player and no music files are fetched from YouTube. The movie homepage retains its Royal Gold layout, without an external poster integration. The Golden Ticket checkout displays the server's existing amount and QR code, and offers Payment Support below the UTR submission form. Access rules, prices and approval behavior remain unchanged.

### Website movie thumbnails
The cinema cards use thumbnails attached to the indexed Telegram video/document, not a third-party poster API. New uploads automatically save thumbnail IDs. Run the existing /index workflow for older authorized channels to backfill missing thumbnail IDs without duplicating catalogue rows. When an attachment has no usable thumbnail, the original gradient card remains. No extra API key is required; MTProto thumbnail retrieval uses the existing bot credentials when configured.

