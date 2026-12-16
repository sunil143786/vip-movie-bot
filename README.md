# VJ Smart Filter Bot

A PostgreSQL-compatible Telegram media catalogue with Biisal-inspired search and verification
features. This is a compatibility implementation, not an unmodified clone of
[Biisal Filter Bot](https://github.com/biisal/biisal-filter-bot).
Only index and distribute media you own or are authorized to distribute.

## Deploy on Koyeb

Keep your existing Dockerfile-based service, branch, environment variables, and Neon database.
The database migration only adds settings and columns; it does not clear existing files,
users, members, UTR requests, Stars orders, or previous verification validity.
Use a private database backup before a production update. Don't run two webhook bots with the
same token. The Dockerfile includes the history indexer, index wizard and filter helper.

Existing variables are unchanged:

- BOT_TOKEN, ADMIN_ID, DATABASE_URL
- WEBHOOK_URL, WEBHOOK_SECRET, PORT (default 8000)
- INDEX_CHANNEL_ID, API_ID, API_HASH, LOG_CHANNEL_ID
- SOFTURL_API, VERIFY_HOURS (used for initial setup; existing settings remain)
- WELCOME_PHOTO_ID, BHARATPE_QR_FILE_ID, AUTO_BACKUP, INDEX_STORAGE_ID (legacy)

Never commit their values. The app uses the existing requirements.txt unchanged.

## Users

- /start — Biisal-style welcome with your existing welcome photo, greeting, Add to
  Group, Features, Premium, Free Access/Verify, Profile, About, Search, Request,
  Recently Added and Trending. /help and /about open functional submenus. The
  bot's own VJ branding and configured welcome text are retained. Free Access
  uses existing verification; it does not promise free paid membership or earnings.
- /search TITLE — search by filename or caption; ordinary text also searches.
- Results have a full-width Choose Language row, Quality/Year, Season/Episode,
  and Send All, with page navigation. The files show names, sizes and clickable
  Telegram links (default) or individual file buttons. Filter buttons open a
  focused choice menu with Back to Main Page. Filters are combined and can be reset.
- Send All opens the private bot with the exact page's files (up to eight).
  Group and private batches are tied to the original searcher and expire after
  an hour or on bot restart. Normal force-subscribe and verification checks apply;
  verification success offers Get All Files and continues the remaining batch.
  Premium bypasses verification. No additional secrets are needed.
- /verify — request a verification link, when required. The verification confirmation
  offers the original requested file. Active Premium skips all verification stages.
- /plans — Premium durations and Telegram Stars checkout, plus a previous-payment receipt
  review button when the existing BharatPe and log-channel settings are configured.
- Already paid via BharatPe? Use the previous-payment button, choose the previously
  purchased plan, and submit the actual UTR. Alternatively use /utr PLAN UTR.
  Admin must check the received transaction independently before approving the request.
  No new BharatPe checkout is offered for in-bot digital VIP purchases; these use Stars
  as required by [Telegram](https://core.telegram.org/bots/payments-stars).
- /paysupport — payment help
- /request TITLE — request authorized media

## Admin

- /admin — settings and counters; Result mode switches between clickable file links and individual file buttons. /commands — advanced commands; /logs — recent errors
- /verifyon and /verifyoff — keep existing global toggle
- /verifystatus — show verification policy; /setverify HOURS — validity window
- /verifystages 3 4 4 — up to three challenges, second and third after four
  hours each, only when another file is requested. /verifystages 1 returns to one
  challenge. All stages use your existing SoftURL API (no new keys needed).
  During the first update, existing windows over eight hours receive three stages;
  over four hours receive two; shorter windows receive one. Already verified users
  retain their previous expiry. Unlike upstream's daily reset and separate providers,
  this version retains the existing configurable timed window and single provider.
- /groupfilteron in an authorized group enables text auto-filter for that group.
  Make the bot an admin so it receives group messages; /groupfilteroff disables it.
  Files are delivered in private chat; Send All sends at most eight current-page files
  when the original searcher opens the private batch link.
- /pmsearchon and /pmsearchoff — private text search toggle
- /protecton and /protectoff — Telegram file forward protection
- **Biisal-style indexing:** in private chat, send /index, forward the channel's
  last message (any message type) or paste its Telegram post link, then enter the
  number of message IDs to skip (0 starts at ID 1). Tap YES to begin or CLOSE to
  cancel. Both the owner and the bot must be admins of the channel; protected
  channels are not indexed. Index only media you have distribution rights to.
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
- /backup — send admin a private compressed database snapshot; keep it secure.
- Existing force-subscribe, membership, broadcast, UTR approval/rejection, delete,
  request, maintenance and ban commands remain.

## Checks and limitations

Run `python -m unittest discover -s tests -v` and `python -m py_compile bot.py history_index.py search_filters.py index_wizard.py`.
Tests use local doubles for Telegram and PostgreSQL when dependencies are not available;
they do not confirm live Telegram, payment, shortlink, or Neon connectivity.
The update does not include every upstream feature (such as AI TTS, referrals, separate
shortener provider credentials, streaming or IMDb integrations). No upstream credentials,
external channel IDs, or promotional branding have been copied.
