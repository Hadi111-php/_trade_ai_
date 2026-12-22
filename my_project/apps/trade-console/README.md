# کنسول معاملاتی (Trade Console)

بک‌اند و فرانت جدا؛ تنظیمات در `config/settings.json` (نه در کد). فقط PAPER؛ live غیرفعال و قفل است.

## ساختار
- `backend/` — FastAPI. فقط داده‌ی واقعی validated و نتایج (JSON/checkpoint). بدون داده‌ی ساختگی.
- `frontend/` — React + Vite. فقط `/api` نسبی را صدا می‌زند؛ پروکسی به بک‌اند در سرور.
- `config/settings.json` — کیف‌پول‌ها، تم، داده. فقط از صفحه‌ی تنظیمات یا API تغییر می‌کند و اعتبارسنجی می‌شود.

## اجرا
```
# بک‌اند
cd backend && python -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000
# فرانت (جدا)
cd frontend && npm install && API_TARGET=http://127.0.0.1:8000 npm run dev -- --host 0.0.0.0
```
تست‌ها: `cd backend && python -m pytest -q tests`

## قواعد ایمنی
- `live.enabled` از API قابل تغییر نیست؛ فعال‌سازی نیاز به تیکت مجوز ثبت‌شده دارد (هنوز پیاده‌سازی نشده).
- کلید توقف اضطراری از API فقط روشن می‌شود.
- سقف اهرم ۵ و سقف ریسک/زیان روزانه در اعتبارسنجی اعمال می‌شود.
- معاملات مجازی همیشه با برچسب PAPER/virtual نمایش داده می‌شوند.

## معامله‌ی دستی و ترید واقعی (آماده، غیرفعال)
- تب «معامله‌ی دستی»: تیکت، پیش‌نمایش ریسک، ثبت سفارش **مجازی** (PAPER)، بخش ترید واقعی با دروازه‌ها.
- ترید واقعی فقط وقتی ارسال می‌شود که هم‌زمان: `live.enabled=true` (از API قابل تغییر نیست)، kill switch خاموش، تیکت مجوز معتبر در `logs/tickets/<id>.json` (scope=live_trading، approver، valid_until، sha256)، کلیدهای `BITUNIX_API_KEY`/`BITUNIX_API_SECRET` در محیط، و تأیید متنی `SEND LIVE ORDER`.
- در این نسخه حتی با همه‌ی شرط‌ها، ارسال واقعی انجام **نمی‌شود**: فقط درخواست امضاشده ساخته و ممیزی می‌شود (`LIVE_ORDER_PREPARED_NOT_SENT`).
- ممیزی: `logs/audit.jsonl` با زنجیره‌ی hash (append-only)؛ `GET /api/audit` وضعیت زنجیره را گزارش می‌کند.
- کلیدهای API هرگز در repo یا لاگ نوشته نمی‌شوند. کلید باید فقط دسترسی ترید (بدون برداشت) داشته باشد.
- API سفارش Bitunix (`place_order` و امضا) از مستندات رسمی گرفته شده؛ قبل از فعال‌سازی، حساب واقعی و منبع equity باید پیاده‌سازی و تست شوند.
