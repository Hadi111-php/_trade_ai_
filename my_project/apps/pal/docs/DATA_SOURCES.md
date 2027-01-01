# منابع داده‌ی PAL (مرجع ثبت‌شده)

این فایل مرجع مسیرها و schema داده‌هاست. مقادیر پیش‌فرض از zip پروژه‌ی
`hyperflow-desk-rebuild` هستند و بعد از اجرای سیستم روی گوشی ساخته می‌شوند.
PAL فقط این فایل‌ها را **فقط‌خواندنی** باز می‌کند و هیچ‌وقت چیزی روی آن‌ها نمی‌نویسد.

## مسیرها (Termux)

| منبع | مسیر |
|---|---|
| داده‌ی خام هر دو صرافی | `~/scalp-live/hyperflow-desk-rebuild/data/raw_market.sqlite3` |
| مدل، یادگیری و PAPER (مغزها) | `~/scalp-live/hyperflow-desk-rebuild/data/brains.sqlite3` |
| بازپخش قیمت | `~/scalp-live/hyperflow-desk-rebuild/data/replay_price.sqlite3` |
| گزارش وضعیت | `~/storage/downloads/rebuild-status.txt` |

یادداشت: در گزارش قبلی، `replay_price.sqlite3` روی گوشی موجود نبود و مسیر گزارش
`/storage/emulated/0/Download/rebuild-status.txt` ثبت شده بود. مسیرهای بالا
طبق متن جدید کاربر است؛ قبل از استفاده باید با `ls` روی گوشی تأیید شوند.

## جدول‌های `raw_market.sqlite3`

ستون `source` صرافی را مشخص می‌کند: `hyperliquid` یا `bitunix`.

- `raw_books`: `id, source, symbol, contract_symbol, exchange_ts, recv_ts, best_bid, best_ask, bids_json, asks_json, levels_truncated`
- `raw_trades`: `id, source, symbol, contract_symbol, exchange_ts, recv_ts, price, size, side, side_raw, trade_id`
- `raw_quotes`: `id, source, symbol, contract_symbol, exchange_ts, recv_ts, last_price, mark_price, index_price, best_bid, best_ask, funding_rate, open_interest`
- `raw_context`: `id, source, symbol, contract_symbol, exchange_ts, recv_ts, mark_price, funding_rate, open_interest`
- `raw_gaps`: `id, source, symbol, kind, start_ts, end_ts, reason`

کدام جدول برای کدام صرافی:
- **Hyperliquid**: `raw_books`، `raw_trades`، `raw_context`
- **Bitunix**: `raw_books`، `raw_trades`، `raw_quotes`
- `raw_gaps`: برای هر دو

قواعد مهم:
- `side` مقدار نرمال `BUY` یا `SELL` است؛ `side_raw` مقدار اصلی صرافی است.
- `bids_json` و `asks_json` لیست JSON از قیمت و اندازه هستند.
- Hyperliquid: `trade_id` هش تراکنش است (چند fill می‌تواند یک هش داشته باشد) و `exchange_ts` در `raw_context` خالی است.

## جدول‌های `brains.sqlite3`

`outcomes`، `positions`، `processed_events`، `tail`، `meta`.

## دیتابیس جدا

`hyperflow.sqlite3` جداست. PAL آن را باز یا تغییر نمی‌دهد.

## قواعد اجرا

- هیچ اتصال جدید به صرافی ساخته نمی‌شود؛ داده فقط از `raw_market.sqlite3` خوانده می‌شود.
- هیچ اجرای معامله‌ای فعال نیست (`execution.enabled=false`).
- داده‌ی ساختگی فقط برای تست ساختاری است و نباید به‌عنوان داده‌ی بازار استفاده شود.
