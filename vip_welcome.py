"""Personalized welcome messages after a confirmed membership grant."""
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from telegram import InlineKeyboardButton as B, InlineKeyboardMarkup as M


def card(uid, expiry, reason, name=None, lang="en"):
    member = " ".join(str(name or "").split())[:80] or f"VIP #{uid}"
    valid = datetime.fromtimestamp(expiry, ZoneInfo("Asia/Kolkata")).strftime("%d %b %Y • %I:%M %p IST")
    headings = {
        "payment": ("✅ Payment successful! VIP activated.", "✅ भुगतान सफल! VIP सक्रिय।"),
        "gift": ("🎁 VIP gift activated!", "🎁 VIP गिफ्ट सक्रिय!"),
        "redeem": ("🎟️ Premium activated!", "🎟️ प्रीमियम सक्रिय हो गया!"),
        "trial": ("🎁 VIP trial activated!", "🎁 VIP ट्रायल सक्रिय!"),
        "referral": ("🎉 Referral reward activated!", "🎉 रेफ़रल रिवॉर्ड सक्रिय!"),
        "admin": ("✅ VIP activated by admin!", "✅ एडमिन द्वारा VIP सक्रिय!"),
    }
    hi = lang == "hi"
    heading = headings[reason][int(hi)]
    return (
        "👑 𝐕𝐈𝐏 • 𝐖𝐄𝐋𝐂𝐎𝐌𝐄 𝐂𝐀𝐑𝐃\n━━━━━━━━━━━━━━━━\n"
        f"{heading}\n\n"
        f"💎 {member}\n"
        + (f"🟢 स्थिति: सक्रिय\n⏳ वैधता: {valid}\n\n⚡ बिना वेरिफिकेशन • प्रीमियम टूल्स" if hi else
           f"🟢 Status: ACTIVE\n⏳ Valid until: {valid}\n\n⚡ Verification-free • Premium tools")
        + ("\nNo payment or automatic renewal. Open your requested file again." if reason == "trial" and not hi else
           "\nकोई भुगतान या स्वतः नवीनीकरण नहीं। अपनी फ़ाइल फिर से खोलें।" if reason == "trial" else "")
    )


def keys(lang="en"):
    return M([[B("👑 मेरा VIP" if lang == "hi" else "👑 My VIP", callback_data="vf:vip", style="success")]])


async def reply(message, uid, expiry, reason, name=None, lang="en"):
    return await message.reply_text(card(uid, expiry, reason, name, lang), reply_markup=keys(lang))


async def notify(bot, uid, expiry, reason):
    """A blocked DM must not undo or misreport a committed VIP grant."""
    try:
        await bot.send_message(uid, card(uid, expiry, reason), reply_markup=keys())
    except Exception:
        logging.warning("VIP welcome notification unavailable")
