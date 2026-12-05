"""تنظیمات برنامه — همه از متغیرهای محیطی، با پیش‌فرض‌های امن برای dev."""

from __future__ import annotations

import os
from functools import lru_cache


class Settings:
    APP_NAME = "فال شفاف — Fortune Shafaf"
    VERSION = "0.2.1"
    MODE = "entertainment"

    # ذخیره‌سازی: SQLite برای dev، PostgreSQL در prod (DATABASE_URL)
    DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./shafaf.db")

    # AI اختیاری است. اگر کلید نبود، متن‌ها از موتورهای محلی ساخته می‌شوند.
    AI_PROVIDER = os.getenv("AI_PROVIDER", "").lower()  # openai | anthropic | ""
    OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
    ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
    AI_MODEL = os.getenv("AI_MODEL", "gpt-4o-mini")
    AI_TIMEOUT = float(os.getenv("AI_TIMEOUT", "20"))

    TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
    TELEGRAM_WEBHOOK_SECRET = os.getenv("TELEGRAM_WEBHOOK_SECRET", "")

    ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "dev-admin-token-change-me")
    # کوکی نشست فقط روی HTTPS با Secure ارسال شود
    COOKIE_SECURE = os.getenv("COOKIE_SECURE", "0") == "1"
    # ثبت‌نام باز؟ اگر خاموش شود فقط ادمین کاربر می‌سازد
    ALLOW_REGISTRATION = os.getenv("ALLOW_REGISTRATION", "1") == "1"
    CORS_ORIGINS = os.getenv("CORS_ORIGINS", "*").split(",")

    # حریم خصوصی: ذخیرهٔ خام ورودی کاربر غیرفعال است؛ فقط هش نگه داشته می‌شود
    STORE_RAW_INPUT = os.getenv("STORE_RAW_INPUT", "0") == "1"
    REPORT_RETENTION_DAYS = int(os.getenv("REPORT_RETENTION_DAYS", "180"))

    @property
    def ai_enabled(self) -> bool:
        return bool(
            (self.AI_PROVIDER == "openai" and self.OPENAI_API_KEY)
            or (self.AI_PROVIDER == "anthropic" and self.ANTHROPIC_API_KEY)
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
