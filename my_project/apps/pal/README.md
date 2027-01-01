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

## فاز ۳ — ذخیره‌سازی pal.db (انجام شد)
- `pal/store.py`: جدول‌های `pal_*` مطابق spec. فقط `pal.db` نوشته می‌شود؛ اگر مسیر pal.db با یکی از دیتابیس‌های منبع یکی باشد، اجرا رد می‌شود.
- `ingest` ایدempotent است: هر ردیف خام یک‌بار ذخیره می‌شود (`source_identifier` یکتا). اجرای دوباره چیزی اضافه نمی‌کند.
- هر دسته یک تراکنش است؛ خطا = rollback + ثبت در `pal_error_logs`.
- `pal_market_events` append-only است (UPDATE و DELETE با trigger رد می‌شوند).
- شناسه‌ی رویداد: `PAL-000001`، ... ; JSON کامل هر رویداد در ستون `event_json`.

```bash
python3 -m pal ingest                              # همه‌ی صرافی‌های فعال، همه‌ی دسته‌ها
python3 -m pal ingest --source bitunix --category trades --limit 1000
python3 -m pal db-status                           # شمارش‌ها و ردیف‌های نامعتبر
```
خروجی در `paths.database` (پیش‌فرض `pal/data/pal.db`) است.

## محدودیت‌ها
- `timestamps.unit` فعلاً فقط `auto` است؛ واحد هر مقدار جداگانه گزارش می‌شود.
- `timestamp_uncertainty_ms` منبع ندارد و `null` است.
- نبود `book_update_sequence` و `all_mids`/`candles` در schema، به‌صورت `UNAVAILABLE` گزارش می‌شود.
- هنوز الگوریتم، snapshot مغزها و داشبورد پیاده نشده‌اند (فازهای ۴ تا ۷).
- `pal_*` جدول‌های snapshot، الگوریتم و classification را دارد ولی هنوز داده‌ای در آن‌ها نوشته نمی‌شود.


## آزمایشگاه الگوریتمی (`pal lab`) — SYNTHETIC و داده‌ی آفلاین فقط‌خواندنی
مستندات: `docs/LAB_ARCHITECTURE.md`.
```bash
cd my_project/apps/pal
python3 -m pal lab list
python3 -m pal lab register-builtins --version 1.1.0
python3 -m pal lab offline-build --period 2026-08..2026-11 --name offline_btc_bitunix_bybit_2026_08_11
python3 -m pal lab run --algorithm SYN-ALG-01 --version 1.1.0 --dataset data/lab/offline/offline_btc_bitunix_bybit_2026_08_11.json.gz --params '{"sample_s":60,"window_s":900,"z_threshold":2.0}'
python3 -m pal lab synth --seed 11 --duration-s 1800 --mode planted
python3 -m pal lab run --algorithm SYN-ALG-01 --version 1.0.0 --dataset data/lab/synthetic/synthetic_planted_s11_1800s.json.gz
python3 -m pal lab sweep --algorithm SYN-ALG-01 --version 1.0.0 --dataset <file>
python3 -m pal lab replicate --algorithm SYN-ALG-01 --version 1.0.0 --seeds 21,22,23 --duration-s 3600
python3 -m pal lab report
python3 -m pal lab demo
```
- داده‌ی `REAL` فقط از فایل‌های آفلاین و sha256-verified (`lab.offline_manifests`) و فقط‌خواندنی خوانده می‌شود؛ فلگ `lab.real_data_enabled=true` همین را مجاز می‌کند.
- `lab.online_feeds_enabled` و `lab.live_execution_enabled` باید `false` بمانند؛ `true` بودن آن‌ها خطای پیکربندی است.
- هر اجرا دو بازوی `base` و `hedged` را جدا ثبت می‌کند (`lab_eval_v3_two_arm`). الگوریتم‌های سه‌منبعی روی دیتاست دو‌منبعی `NOT_TESTABLE_YET` ثبت می‌شوند.
- هیچ اتصال آنلاین، WebSocket، API زنده یا نوشتن روی DB منبع انجام نمی‌شود.
