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
2. In the bot's private chat, use /indexstatus. Verify MONGODB ONLY and zero files.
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
buttons open Telegram, where free/VIP access is checked.

Payments, third-party verification, old VIP records, Android app integration,
browser streaming, group moderation, coupons, and other legacy features are **not** ported.
No new payment is solicited or accepted. The fresh deployment does not carry old
users or entitlements. Files must be reindexed as requested. The old Neon project
remains untouched. Syntax/static checks and mocked store tests are not live
MongoDB or Telegram verification.
