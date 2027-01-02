# HyperFlow Desk: بسته آفلاین Termux (PAPER، بدون شبکه)

این بسته نسخهٔ HyperFlow موجود در snapshot را **فقط برای اجرای آفلاین و PAPER** آماده می‌کند.
- بدون اتصال به صرافی، بدون API، بدون WebSocket، بدون سفارش واقعی.
- منبع، یعنی `data/imported/phone_hyperflow_desk/20261226T091908Z`، فقط خوانده می‌شود و هیچ فایلی در آن تغییر نمی‌کند.
- دیتابیس‌ها و لاگ‌های این بسته در `~/hyperflow-offline/data` ساخته می‌شوند و هرگز دیتابیس اصلی یا Shadow را باز یا تغییر نمی‌دهند.

## چه چیزی تضمین می‌شود (و چه نه)
- **guard شبکه** (`offline_guard.py`) در سطح سوکت نصب می‌شود. هر اتصال خروجی غیر loopback یا هر DNS lookup خارجی، با خطای `OfflineViolation` بسته می‌شود. این گارد قبل از کد برنامه فعال می‌شود.
- سرور فقط روی `127.0.0.1` گوش می‌دهد. مقدار `HYPERFLOW_HOST` غیر از `127.0.0.1` باشد، اجرا رد می‌شود.
- `HYPERFLOW_INSTANCE_MODE` باید `PAPER` باشد. متغیرهای `HYPERFLOW_LIVE_UNLOCKED` و `HYPERFLOW_HL_LIVE_UNLOCKED` اگر تنظیم شده باشند، اجرا رد می‌شود.
- **محدودیت:** UDP بدون `connect()` رهگیری نمی‌شود. کد برنامه به UDP خارجی وابسته نیست، اما این ضمانت کامل نیست.
- **داده بازار:** بدون اینترنت داده زنده‌ای نیست. وضعیت اتصال `OFFLINE` گزارش می‌شود و این رفتار مورد انتظار است.

## نصب (یک بار)
از داخل پوشهٔ `research_sandbox/hyperflow_termux_offline` در مخزن، یا بعد از کپی این پوشه به گوشی:
```sh
bash install_offline.sh
```
- مسیر مقصد پیش‌فرض: `~/hyperflow-offline`. با `HYPERFLOW_OFFLINE_HOME=/path` عوض می‌شود.
- مسیر منبع پیش‌فرض: snapshot کنار این پوشه. با `HYPERFLOW_SRC=/path` عوض می‌شود.
- فقط `core/`، `web/`، `tools/` کپی می‌شوند. هیچ `.sqlite3` یا داده‌ای کپی نمی‌شود.

## بررسی (سبک، بدون سرور)
```sh
cd ~/hyperflow-offline
python3 run_offline.py --check      # باید OFFLINE_CHECK_OK و guard_installed=True بدهد
python3 -m unittest discover -s tests   # تست‌های guard (۶ تست)
```

## اجرا
```sh
cd ~/hyperflow-offline
python3 run_offline.py
```
- داشبورد: `http://127.0.0.1:8080`
- BrainScope: `http://127.0.0.1:8081`
- توقف: `Ctrl+C`

## آزمون انجام‌شده
- نصب از snapshot به مسیر موقت: موفق.
- `run_offline.py --check`: موفق، guard نصب است.
- `tests/` گارد: ۶ از ۶ موفق.
- اجرای زنده سرور: `/`، `/api/v1/health`، `/api/health` همه ۲۰۰ برگرداندند. وضعیت اتصال `OFFLINE` است.
- بررسی سیستم‌عامل: صفر سوکت غیر loopback برای پروسه.
- منبع snapshot بعد از اجرا بدون تغییر (`git status` روی `research_sandbox/data` خالی).

## آزمون انجام‌نشده (محدودیت‌های باقی‌مانده)
- اجرا روی گوشی واقعی Termux. فقط Linux تست شد.
- `core.selftest` روی این بسته اجرا نشد.
- بازسازی یا بررسی SHA256 همه فایل‌ها. فایل `SHA256SUMS.txt` منبع ناسازگار است: ۵۱ ورودی (بیشتر `__pycache__` و فایل‌های git-ignored) وجود ندارند و خود فهرست یک hash ناسازگار دارد.
- دیتابیس اصلی `hyperflow.sqlite3` در snapshot نیست. داده‌های قدیمی PAPER و مغز آموزش‌دیده در این بسته نیستند.
- گارد فقط سوکت‌های Python را پوشش می‌دهد. کد native یا UDP بدون connect را پوشش نمی‌دهد.
- دیتابیس‌های shadow در این بسته استفاده نمی‌شوند. خواندن آن‌ها فقط با ابزار جدا و read-only ممکن است، و در این مرحله پیاده‌سازی نشده است.
