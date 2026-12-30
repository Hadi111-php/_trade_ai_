# PAL — Parallel Algorithm Research Lab (Phase 2: read-only data bus)

وضعیت: **RESEARCH_ONLY**. هیچ سفارش، کلید API، یا داده‌ی ساختگی وجود ندارد.

## فاز ۲ انجام‌شده
- `pal/config.py`: خواندن `config/pal.json` با اعتبارسنجی fail-closed (مسیرها از کانفیگ؛ هیچ مسیری سخت‌کد نیست).
- `pal/bus.py`: آداپتر فقط‌خواندنی به `raw_market.sqlite3` (`mode=ro` + `query_only`). جدول‌های `raw_books`، `raw_trades`، `raw_quotes`، `raw_context`، `raw_gaps` و ستون `source` (`hyperliquid` / `bitunix`).
- نقشه‌ی قابلیت‌ها (capabilities): هر آیتم داده‌ی spec → `AVAILABLE` / `EMPTY` / `NO_ROWS` / `UNAVAILABLE`. مقدار NULL هرگز صفر نمی‌شود.
- هر رویداد: زمان صرافی و دریافت به UTC با مقدار خام و واحد استنباط‌شده (`ms`/`s`/`us`/`iso8601`)، `receive_delay_ms`، `sequence` (در صورت وجود `trade_id`)، و `data_quality` (fatal/warnings/missing). ردیف نامعتبر حذف نمی‌شود؛ `valid=false` می‌گیرد.
- `pal/timeutil.py`: نرمال‌سازی زمان؛ در خطا کد خطا برمی‌گرداند و حدس نمی‌زند.

## اجرا (Termux / PC)
```bash
cd my_project/apps/pal
python3 -m pal validate                 # وضعیت کانفیگ، فایل‌ها و جدول‌ها (exit 2 = آماده نیست)
python3 -m pal capabilities             # نقشه‌ی قابلیت هر صرافی
python3 -m pal sample --source bitunix --category trades --limit 5
python3 -m unittest discover -s tests -v   # تست‌ها (از داده‌ی ساختگی تست فقط در tests/fixtures.py)
```
تغییر مسیر دیتابیس: فقط `paths.raw_market_db` در `config/pal.json` (یا `--config <file>`).

## محدودیت‌ها
- `timestamps.unit` فعلاً فقط `auto` است؛ واحد هر مقدار جداگانه گزارش می‌شود.
- `timestamp_uncertainty_ms` منبع ندارد و `null` است.
- نبود `book_update_sequence` و `all_mids`/`candles` در schema، به‌صورت `UNAVAILABLE` گزارش می‌شود.
- هنوز الگوریتم، پایگاه داده‌ی PAL، snapshot مغزها و داشبورد پیاده نشده‌اند (فازهای ۳ تا ۷).
