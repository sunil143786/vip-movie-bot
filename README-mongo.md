# JK fresh MongoDB-only bot

This deployment deliberately uses only MongoDB. The original Neon-backed source
is retained in Git history;
running either `python mongo_bot.py` or `python bot.py` launches the new service.
No PostgreSQL connection, schema change, data deletion or migration is attempted.

## Deployment
Use the Dockerfile in this branch. Keep the existing BOT_TOKEN, ADMIN_ID,
WEBHOOK_SECRET, HTTPS WEBHOOK_URL (or KOYEB_PUBLIC_DOMAIN), and MONGODB_URI
secrets. The new database defaults to `jk_movies_new`. Optionally set
MONGODB_NEW_DB_NAME to another fresh database name. The MongoDB database user
must have read/write privileges on the new database. Do not put credentials in
source code. This may need to be configured in Atlas if the user was restricted
to the original database.

Optional API_ID and API_HASH enable bot-token MTProto history indexing. Without
them, the authorized Bot API forward method is slower. Only channels where the
bot is an admin and which do not restrict saving are eligible. Index only content
you have permission to distribute.

## First use
1. Redeploy the Koyeb service using this branch's main merge.
2. In the bot's private chat, use /indexstatus. Verify MONGODB ONLY; existing fresh MongoDB files are preserved.
3. Make the bot admin in your authorized channel.
4. In private chat, send /index, then forward the last channel post, confirm.
   Or use /index -100CHANNEL LAST_ID FIRST_ID free (or vip).
5. Search an indexed title. Free files are available; VIP-only files require a
   valid new VIP grant. /addvip USER_ID DAYS; /removevip USER_ID.
6. /channels lists registered sources. /channelremove CHANNEL disables future
   automatic indexing from that channel without deleting saved files.

The new service includes durable index checkpoints, source registration, automatic
indexing for new channel posts, duplicate-safe IDs, search, private file delivery,
group result cleanup, and manually managed VIP. File links from the old catalogue
do not work against the fresh catalogue.

The Mongo-only website is available at /cinema. Visitors must create a new
website account with a new username; old accounts and their membership remain
in the untouched legacy database and are not connected. The new website uses
separate Mongo account/session collections. It displays the new catalogue and
attached Telegram thumbnails when downloadable; otherwise a placeholder. File
buttons open Telegram, where free/VIP access is checked. Browser playback and downloads are enabled when API_ID and API_HASH are configured and the media file is compatible.

## Restored Mongo modules
- /verifyon HOURS, /verifyoff, /verifystatus (SOFTURL_API required; automatic one-time restore enables both bot and website verification at startup, defaults to 12 hours if not set; later owner changes are preserved).
- /trial (5 minutes once), /refer (3 qualified invitations = one VIP day), /coupon CODE DAYS and /redeem CODE (one-use gift coupon).
- /request TITLE, /requests, /requestdone request:ID; maintenance /maintenanceon and /maintenanceoff; /ban UID, /unban UID; /fsubadd ID, /fsubremove ID.
- /setstars month AMOUNT sets exact one-time Stars price (no automatic price assumption); payment callback verifies currency/amount/order and activates only once via Mongo transaction. Existing actual ₹99 UTR receipt review with /utr and /payments. Website QR checkout requires BHARATPE_CHECKOUT=on and BHARATPE_QR_FILE_ID; site VIP is separate from Telegram VIP. Admin must verify the actual payment first.
- Browser streaming uses private expiring links or signed-in website sessions. API_ID/API_HASH required; no token or raw Telegram file ID is exposed.
- Public authorized Reel download uses a bounded subprocess, no login/cookies, max 45 MB. Instagram availability is external.
- The website uses separate Mongo-based verification when enabled.

Not all legacy features are migrated (e.g. permanent share links, automatic force-sub delivery,
full website owner dashboard/Android integration, music, advanced group moderation, and various legacy admin tools).
Original Neon data is untouched, including prior VIP and users. Reindex authorized files only.
Local tests validate shapes and mocked access checks; no live MongoDB, Telegram invoice, SoftURL,
Instagram or browser media validation was performed.

## Restored group tools and owner portal
- /ownerpasscode: generate a new private eight-digit website owner passcode.
  A new code revokes old owner sessions. Do not share the code.
- /cinema/owner: list accounts, grant or remove website VIP, ban/unban, and review
  actual payment receipts. Only approve after independently confirming funds.
- /groupguard on (group administrators): enables group guard; flags can be
  configured individually with /groupguard spam|links|badwords|smart|activity on|off.
  It is OFF by default. Grant the bot the required group moderation permissions.
- /groupbad add|remove WORD, /grouptop, /groupinactive DAYS, /groupmod.
- /setwelcome TEXT, /resetwelcome, /setcaption TEXT, /resetcaption (private owner).
  Captions support {name} and {size}.
- Existing Mongo collections and indexed documents are kept. No reset required.

## Payment menus restored
GET VIP now opens payment options with Telegram Stars, previous BharatPe receipt
review, payment status/help, trial, and coupon. /starplans, /oldpayment,
/paymentstatus and /paysupport open individual screens. The existing paid
₹99 receipt flow accepts a twelve-digit UTR without a command after selecting
the previous receipt plan; /utr still works. Admin must check actual funds
before approval. New Telegram digital VIP payments use Stars, with the owner's
price configured by /setstars month AMOUNT. No unconfirmed Star/INR conversion.

Website payment is independent. Existing Koyeb QR variables remain supported.
Owner can upload a photo with caption /setpaymentqr; this stores its file ID
in the same Mongo database and disables website checkout until reviewed.
Use /paymentqr to preview and /webcheckout on to enable website-only checkout.
The website lists the member's own receipt statuses, and /payments lists pending
receipts for private owner approval. No catalogue or existing VIP records are reset.

## Legacy website and command menu
The original JK Cinema gold/navy CSS and existing artwork are reused on the
Mongo-only website, with the original login/banner and catalogue layout.
No old SQL web backend or JavaScript calling obsolete APIs is started.
The account menu exposes VIP, watch and requested-download history, and support.
History is bounded to 30 items per account; trending is based on website watch-page
opens, not completed views. Music accepts only authorized owner-supplied Telegram
audio (caption /musicadd). The previous external music library is not imported.
The Android link uses the existing release URL; the APK itself is not rebuilt.
Existing MongoDB records, sessions and VIP data remain intact.

The Telegram command lists (member, owner and group) are registered at startup.
Use /commands for the implemented command catalogue. /deploy or /redeploy
restores the existing owner-only Koyeb confirmation flow with idempotent
confirmation and cooldown; the deployment's KOYEB_API_TOKEN secret and
KOYEB_SERVICE_ID must already be configured. /logs shows sanitized warnings,
not credentials; /speed shows DB ping latency. Older unsupported commands are
not registered as working commands until their Mongo implementations exist.


## Restored controls (MongoDB)
- /watchlist, /history, /continue, /coming, /surprise, /feedback, /tickets, /alerts.
- /comingadd YYYY-MM-DD TITLE, /comingremove ID, /ticketsadmin [close ID].
- /streamon, /streamoff, /streamstatus, /protecton, /protectoff. Changing stream or protection settings revokes earlier browser tokens without deleting media.
- /pmsearchon, /pmsearchoff, /fsubon, /fsuboff, /fsublist; membership recovery for pending single-file requests when Telegram delivers channel member updates.
- /deleteon, /deleteoff, /setdelete MINUTES: private file/search reply cleanup only; group search cleanup stays at 10 minutes.
- /webfree on|off or the authenticated website owner panel: website-only free mode, existing memberships unchanged. Website profile has a one-time 5-minute trial. Details pages group matching filename quality variants and episodes conservatively; watchlist and payment accounts remain separate from bot VIP.
- VIP reminder is best-effort once per entitlement expiry and uses a bounded batch. Log channel must be private and accessible to the bot.
- Existing payment, DB and deployment configuration are not overwritten. Test the current build on Koyeb before enabling new settings.


## Force Subscribe (Koyeb)
- `AUTH_CHANNEL` (or `AUTH_CHANNEL_ID` if the former is absent): negative numeric Telegram channel/group ID.
- `AUTH_CHANNEL_LINK`: optional matching HTTPS t.me public or private invite link. The bot resolves or creates a link when no link is supplied and it has permission.
- Environment-managed channels and manually added channels are checked together. Changing the environment ID does not modify the manual list. An explicit OFF setting remains OFF.
- The owner is exempt; test with a regular account. The bot must be administrator; Invite Users permission enables tracked join request handling.
- /fsublist reports effective channels and admin/invite permission status. /delreq declines only pending requests recorded by this bot, not existing members. Membership is checked through Telegram, not inferred from a pending request.
