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
