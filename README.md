# VIP Movie Bot

Deploy on Koyeb using Dockerfile, port 8000 and TCP health check. Set BOT_TOKEN, ADMIN_ID, DATABASE_URL (Neon), WEBHOOK_URL (public HTTPS base URL), WEBHOOK_SECRET (random letters/numbers/underscore/hyphen). Never commit secrets. Stop any old polling bot first. Use /start and /admin. Membership activation is manual; no payment integration. Only distribute media you own or have permission to distribute. Existing Neon tables are reused; verify migrated data before relying on it. Free hosting may sleep. Live deployment not tested.
