"""ربات تلگرام «فال شفاف».

قوانین سخت:
- هیچ‌وقت کاربر را به پرداخت هدایت نمی‌کند.
- هیچ‌وقت پیش‌بینی قطعی یا ترسناک نمی‌دهد.
- در مواجهه با نشانه‌های بحران روانی، پیام حمایتی و شمارهٔ اورژانس می‌دهد.

اجرا: TELEGRAM_BOT_TOKEN=... python bot.py
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import sys
from datetime import date
from pathlib import Path

# امکان import کردن موتورها از بک‌اند
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from app.core.guardrails import DISCLAIMER_FA, check_user_input  # noqa: E402
from app.engines import daily, tarot  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("shafaf-bot")

WELCOME = """سلام! 🎲
من ربات **فال شفاف** هستم — یک سرگرمی کوچک و شاد.

⚠️ همهٔ چیزهایی که می‌گویم فقط **سرگرمی** است: نه پیش‌بینی، نه درمان، نه توصیهٔ مالی و حقوقی.
هیچ پرداختی، طلسم یا «فال خصوصی» اینجا وجود ندارد.

دستورها:
/daily — فال امروز
/tarot — یک کارت تاروت
/learn — آموزش شناخت ترس‌فروشی
/help — همین پیام"""


def anon_id_for(chat_id: int) -> str:
    """شناسهٔ ناشناس یک‌طرفه از chat_id — خود chat_id جایی ذخیره نمی‌شود."""
    return hashlib.sha256(f"tg::{chat_id}".encode()).hexdigest()[:16]


def format_daily(chat_id: int, day: date | None = None) -> str:
    d = daily.compute(anon_id_for(chat_id), day)
    return (
        f"🌤️ **فال امروز** ({d['date']})\n\n"
        f"**{d['theme']}**\n{d['message']}\n\n"
        f"🎨 رنگ روز: {d['color']}\n"
        f"🌬️ حال‌وهوا: {d['mood']}\n"
        f"🔢 عددهای روز: {'، '.join(str(n) for n in d['lucky_numbers'])}\n\n"
        f"«{d['affirmation']}»\n\n"
        f"{DISCLAIMER_FA}"
    )


def format_tarot() -> str:
    draw = tarot.draw("single")
    c = draw["cards"][0]
    orient = "رو‌به‌رو" if c["orientation"] == "upright" else "برگشته"
    return (
        f"🃏 **کارت امروز: {c['name']}** ({orient})\n\n"
        f"{c['meaning']}\n\n"
        f"🏷️ {' · '.join(c['keywords'][:4])}\n\n"
        f"{DISCLAIMER_FA}"
    )


def format_learn() -> str:
    return (
        "🛡️ **سه علامت ترس‌فروشی**\n\n"
        "1️⃣ پیش‌بینی بدِ بدون سند: «تا سه ماه آینده اتفاق بدی می‌افتد».\n"
        "2️⃣ راه‌حل فقط پیش خودش: «فقط من می‌توانم باطلش کنم».\n"
        "3️⃣ عجله و هزینهٔ پلکانی: «تا امشب باید انجام شود».\n\n"
        "📌 قاعدهٔ طلایی: هر سرویسی که برای «دفع بدبختی» پول می‌گیرد، "
        "به احتمال زیاد از ترس تو کسب درآمد می‌کند.\n\n"
        "🔗 مقاله‌های کامل و مسیر شکایت در سایت (بخش «آموزش ضدکلاهبرداری»)."
    )


def handle_text(text: str, chat_id: int) -> str:
    """منطق خالص پاسخ — جدا از تلگرام تا قابل تست باشد."""
    guard = check_user_input(text)
    if guard["crisis"]:
        return guard["guidance"]
    if not guard["safe"]:
        return guard["guidance"] + "\n\n" + DISCLAIMER_FA

    t = text.strip().lower()
    if t in {"/start", "start", "/help", "help", "سلام"}:
        return WELCOME
    if t in {"/daily", "daily", "فال", "فال امروز"}:
        return format_daily(chat_id)
    if t in {"/tarot", "tarot", "کارت", "تاروت"}:
        return format_tarot()
    if t in {"/learn", "learn", "آموزش"}:
        return format_learn()
    return (
        "برای گرفتن فال، یکی از این‌ها را بزن:\n"
        "/daily — فال امروز\n/tarot — یک کارت\n/learn — آموزش ضدکلاهبرداری\n\n"
        "🎲 فقط سرگرمی — نه مشاوره تخصصی."
    )


# ----------------------------- لایهٔ تلگرام -----------------------------
async def run_bot() -> None:  # pragma: no cover - نیازمند شبکه و توکن
    token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    if not token:
        raise SystemExit("TELEGRAM_BOT_TOKEN تنظیم نشده است.")

    from telegram import Update
    from telegram.constants import ParseMode
    from telegram.ext import Application, CommandHandler, MessageHandler, filters

    async def reply(update: Update, text: str) -> None:
        await update.effective_message.reply_text(text, parse_mode=ParseMode.MARKDOWN)

    async def on_start(update: Update, _ctx):
        await reply(update, WELCOME)

    async def on_daily(update: Update, _ctx):
        await reply(update, format_daily(update.effective_chat.id))

    async def on_tarot(update: Update, _ctx):
        await reply(update, format_tarot())

    async def on_learn(update: Update, _ctx):
        await reply(update, format_learn())

    async def on_message(update: Update, _ctx):
        text = update.effective_message.text or ""
        await reply(update, handle_text(text, update.effective_chat.id))

    application = Application.builder().token(token).build()
    application.add_handler(CommandHandler("start", on_start))
    application.add_handler(CommandHandler("help", on_start))
    application.add_handler(CommandHandler("daily", on_daily))
    application.add_handler(CommandHandler("tarot", on_tarot))
    application.add_handler(CommandHandler("learn", on_learn))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_message))

    log.info("ربات فال شفاف راه افتاد (polling).")
    await application.run_polling(allowed_updates=["message"])


if __name__ == "__main__":
    asyncio.run(run_bot())
