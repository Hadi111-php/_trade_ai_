# HYPERFLOW API — backend/frontend separation (API-first)

این سند قرارداد API است: **backend فقط JSON می‌دهد؛ frontend (داشبورد وب) و هر اپ
آینده (مثلاً موبایل) فقط مصرف‌کنندهٔ همین endpointها هستند.** هیچ منطق نمایشی در
backend نیست؛ هیچ دسترسی داده‌ای در frontend جز از طریق API.

- دامنه: سرور داشبورد (پیش‌فرض `0.0.0.0:8080`؛ BrainScope نظارتی روی `8081` —
  هر دو زیر ۶۰۰۰ به‌درخواست کاربر؛ با env `PORT`/`HYPERFLOW_PORT` و
  `HYPERFLOW_OBSERVER_PORT` قابل تغییر)
- فرمت: JSON با `Content-Type: application/json; charset=utf-8`
- زمان‌ها: epoch seconds (float)؛ قیمت‌ها: عدد؛ نبودِ داده = `null` (هرگز مقدار ساختگی)

## Read-only (بدون نیاز به CSRF — مناسب اپ خواندنی)

| Method | Path | پاسخ |
|---|---|---|
| GET | `/api/health` | سلامت سیستم + `http.dashboard`، پورت واقعی و PID همان پروسه |
| GET | `/api/state?symbol=BTC` | وضعیت لحظه‌ای نماد |
| GET | `/api/history?symbol=BTC&limit=240` | تاریخچهٔ تیک‌ها |
| GET | `/api/trades?status=OPEN\|CLOSED&limit=100` | معاملات مجازی |
| GET | `/api/signals?symbol=BTC&limit=50` | سیگنال‌ها |
| GET | `/api/patterns` | الگوها |
| GET | `/api/settings` | تنظیمات |
| GET | `/api/b3/sessions?status=OPEN\|CLOSED&symbol=BTC&limit=100` | sessionهای مشاهدهٔ مغز سوم |
| GET | `/api/b3/sessions/{id}` | جزئیات session + رویدادهای خام |
| GET | `/api/b3/overview` | خلاصه: شمارنده‌ها، طبقه‌بندی پاسخ‌ها، میانگین delta P&L |
| GET | `/api/b3/relationships?min_n=0&limit=100&origin_brain_id=v1` | روابط بین‌مغزی: هر brain×pattern با نرخ مطلوب + CI ویلسون ۹۵٪ + delta P&L |

### GET /api/b3/sessions/{id}
```json
{ "session": { "id": 1, "symbol": "BTC", "side": "LONG", "origin_brain_id": "v1",
    "origin_signal_id": 42, "pattern_key": "P1", "opened_ts": 1700000000.0,
    "status": "CLOSED", "outcome_class": "SAME", "bitunix_decision": "MIRROR_CLOSE",
    "pnl_hyper_pct": 0.2, "pnl_bitunix_pct": 0.0, "pnl_delta_pct": -0.2,
    "source": "hyperliquid_public_rest", "quality": "OK" },
  "events": [ { "ts": 1700000030.0, "phase": "TICK", "price": 50010.0,
    "movement_pct": 0.02, "basis_pct": 0.02, "source": "bitunix_public_rest",
    "quality": "OK" } ] }
```

### طبقه‌بندی‌های `outcome_class` (مغز سوم)
`SAME` · `OPPOSITE` · `OPPOSITE_THEN_ALIGNED` · `ALIGNED_THEN_REVERSED` ·
`DELAYED` · `NO_RESPONSE` · `INSUFFICIENT_DATA`

### تصمیم خروج `bitunix_decision` (قضاوت مستقل — ADDENDUM کاربر)
`HOLD` (روند سودمند → باز نگه داشتن) · `FAST_CLOSE` (برگشت → بستن سریع) ·
`MIRROR_CLOSE` (بدون لبه → آینهٔ خروج هایپر)

## کیف مجازی مستقل بیت‌یونیکس (Bitunix Virtual Portfolio)

> قابلیت اجرایی ۲۰۲۶-۱۲-۱۸ (درخواست صریح کاربر). **هیچ سفارش واقعی** — فقط رکورد داخلیِ مجازی.
> ورودی یادگیری = نتایج بستهٔ **همین کیف (bitunix_prices)**؛ نتایج Hyperliquid هرگز وارد نمی‌شوند.

### GET /api/bx/overview
**دو کیف مستقل** (B3 = مغز سوم · ENS = چندمغز/انسایل) + پارامترها + عملکرد هر مغز روی هر کیف
+ وزن‌های فعلی Brain_C + قواعد مغز ۴ (`b4`). هر معامله برچسب کامل دارد: `brain_id` ·
`brain_ids` · `is_multi_brain` · `agreement_type` · `pattern_key` · `evidence`.
```json
{"ok": true, "enabled": true, "wallet": {"balance_usdt": 1000.0, "realized_pnl_usdt": 0.0,
  "fees_paid_usdt": 0.0, "wins": 0, "losses": 0, "flats": 0},
 "per_brain": [{"brain_id": "v1", "n": 0, "wins": 0, "losses": 0, "skipped": 0,
   "gross_pnl": 0, "fees": 0, "net_pnl": 0}],
 "weights": {"price_move": 0.28, "...": "۷ معیار — جمع=۱"},
 "params": {"position_usdt": 50, "leverage": 2, "taker_fee_pct": 0.06,
   "tp_pct": 0.8, "sl_pct": 0.4, "max_hold_sec": 21600, "quote_max_age_sec": 90},
 "quotes": {"BTC": {"price": 0, "age_sec": 0}}}
```

### GET /api/bx/trades?limit=50&status=CLOSED&brain=v1&wallet=B3
ردیف‌های کیف‌ها: ورود/خروج/کارمزد (entry_fee/exit_fee جدا)، سود ناخالص و خالص، نتیجه
(WIN/LOSS/FLAT)، خروج‌ها (TP=لیمیت با maker · SL/MAX_HOLD=taker)، `fill_model`، برچسب
مغز/الگو/توافق. SKIP صادقانه (`NO_BITUNIX_QUOTE` · `STALE_QUOTE` · `B4_CONFLICT` · `B4_WEAK`)
هرگز قیمت جعلی ندارند (`entry_price` = NULL).

**مدل پرشدن (`bx_fill_model`):** `conservative` (پیش‌فرض — اسپرد+لغزش دو سمت + «لمسِ TP ≠
پرشدن» با `bx_fill_confirm_bps`) | `optimistic` | `exact`. نوع جدید پس از تست اضافه می‌شود.

**مغز ۴ (قاعده‌محور):** `b4_min_brains_agree` موافقت چندمغز (+`b4_agreement_bonus`) ·
`b4_conflict_veto` وتوی تعارض · `b4_single_brain_allowed` · `b4_min_confidence` ·
`b4_max_age_sec` — هر تصمیم با دلیل در `evidence` ردیف + رویداد `b4_decision` ثبت می‌شود.

### GET /api/bx/signals
سیگنال‌های **مستقل مغز ۳** (b3_own) + وزن الگوها + تاریخچهٔ اصلاح وزن (هر تغییر با `trade_id` — attribution).

### GET /api/bx/recommendations
توصیه‌های نسخه‌دار مغز ۴ (`rec_uid` · `applies_from_seq` · `model_version` · `weight_version` · شواهد)
+ مشاهدات immutable سیگنال‌های مغز ۳ (اسنپ‌شات HL همان لحظه یا `MISSING` صادقانه).

### GET /api/bx/weights
وزن‌های فعلی Brain_C + تاریخچهٔ تغییر (`log`: علت · قبل · بعد · منبع · تعداد نمونه) + مقایسهٔ قبل/بعد:
```json
{"ok": true, "weights": {"...": "sum=1"},
 "log": [{"ts": 0, "criterion": "price_move", "old_value": 0.28, "new_value": 0.30,
   "reason": "win_minus_loss_diff=+0.21", "source": "bitunix_virtual_outcomes", "sample_n": 34,
   "evidence": "{\"trade_ids\":[...], \"n_win\":18, \"n_loss\":16, \"means_win\":{...}, \"means_loss\":{...}, \"lookahead\":\"none\"}"}],
 "before_after": {"first_change_ts": 0, "before": {"n": 30, "win_rate_pct": 43, "net_pnl": 1.2},
   "after": {"n": 12, "win_rate_pct": 58, "net_pnl": 0.9}}}
```

### قواعد یادگیری وزن (ضد Overfitting — اجباری)
حداقل نمونه `bx_weight_min_samples` (۲۰) · حداقل دستهٔ جدید `bx_weight_min_batch_weight` (۱۲) ·
تفکیک معیار ≥ `bx_weight_min_abs_diff` (۰٫۰۵) · گام حداکثر `bx_weight_max_step_pct` (۱۰٪) ·
نرم‌افزار α=`bx_weight_alpha` (۰٫۲۵) · نرمال‌سازی جمع=۱ · هر تغییر در `bx_weight_log` با علت/قبل/بعد/منبع.

### در `/api/obs/all`
بلوک `"bx"` = overview + recent_trades (۱۰) + weight_log (۱۵) + before_after — برای تب «💰 کیف بیت‌یونیکس» داشبورد.

### تنظیمات (`bx_*` در /api/settings)
`bx_enabled` · `bx_position_usdt` · `bx_leverage` · `bx_taker_fee_pct` · `bx_sl_pct` · `bx_tp_pct` ·
`bx_max_hold_sec` · `bx_b3_max_hold_sec` · `bx_quote_max_age_sec` · `bx_weight_min_samples` ·
`bx_weight_max_step_pct` · `bx_weight_min_batch_weight` · `bx_weight_alpha` · `bx_weight_min_abs_diff` ·
`bx_weight_source` · `bx_fill_model` · `bx_assumed_spread_pct` · `bx_slippage_pct` ·
`bx_maker_fee_pct` · `bx_fill_confirm_bps` · `b4_enabled` · `b4_min_brains_agree` ·
`b4_conflict_veto` · `b4_max_age_sec` · `b4_min_confidence` · `b4_agreement_bonus` · `b4_single_brain_allowed`

### خروج‌های هوشمند (exit_reason)
`TP` (سود) · `TRAILING_STOP` (حد ضرر شناور — محافظت سود) · `SL` (حد ضرر) ·
`PATTERN_FAIL` (بازگشت داخل محدوده — فقط BX_BREAKOUT_COMPRESSION) · `MAX_HOLD` (مهلت).
تنظیمات: `bx_trailing_enabled` (۰/۱)، `bx_trail_activate_pct` (پیش‌فرض ۰.۴)،
`bx_trail_distance_pct` (پیش‌فرض ۰.۳). ستون `best_price` در `bx_trades` بهترین قیمت موافق را نگه می‌دارد.

### GET /api/bx/quotes?symbol=BTC&limit=500
آخرین مظنه‌های **واقعی** بیت‌یونیکس (تاریخچهٔ حافظه‌ای — پایگاه داده نمی‌شود) برای چارت زنده.
خروجی: `quotes` = `[{time, value, mark_price, spread_pct, source}]` (صعودی، حداکثر `limit` نقطه).
مصرف‌کننده: حالت «دادهٔ زنده» در `wallet-demo.html`.

### GET /api/bx/wallet-demo
تست زندهٔ کیف پول با **دادهٔ نمونه** (PAPER DEMO — هرگز ذخیره نمی‌شود): کد واقعی کیف پول
(باز/بستن معامله، TP/SL/مهلت، کارمزد، موجودی، یادگیری وزن) روی یک دیتابیس موقت اجرا می‌شود
که بعد از پاسخ پاک می‌شود؛ `data/*.sqlite3` اصلاً لمس نمی‌شود.

- خروجی: `series` (سری قیمت نمونه)، `markers` (نشانگرهای BUY/SELL)، `trades`، `wallets`
  (B3/ENS با موجودی)، `signals`، `pattern_weights`، `weight_log`، `learning`، `counters`
- مصرف‌کننده: `web/wallet-demo.html` (چارت زوم‌دار TradingView Lightweight)
- معنای داده: همه‌چیز `demo=true` — با دادهٔ زندهٔ `/api/state` قاطی نمی‌شود

## خطاهای قابل تشخیص

خطای API فیلدهای پایدار `error_code` و `error_stage` دارد تا اتصال، خواندن دیتابیس،
درخواست نامعتبر، سرور/API و feed بازار از هم جدا شوند. `error_source` و
`error_location` endpoint را مشخص می‌کنند و `error_next_step` قدم بعدی را می‌گوید.
جزئیات کامل traceback در `hyperflow-desk/logs/server.log` ذخیره می‌شود. اگر داده‌ای
در دسترس نباشد، داشبوردها پیام `اتصال برقرار نیست` را همراه با همین راهنما نشان می‌دهند.

## Controlled (فقط same-origin؛ محافظت CSRF — برای داشبورد، نه اپ خواندنی)
`POST /api/settings` · `POST /api/auto` · `POST /api/trades` · `POST /api/live*` ·
`POST /api/close-all` · `POST /api/shutdown` · … (همان قواعد قبلی داشبورد)

## صفحه‌های frontend (فقط مصرف‌کننده)
- `wallet-demo.html` / `wallet-demo.js` — تست کیف پول با چارت نمونه (داشبورد اصلی، پیش‌فرض پورت ۸۰۸۰)
- `/` → `web/index.html` (داشبورد اصلی)
- `/b3` → `web/b3.html` (sessionهای مغز سوم)
- BrainScope (پورت 8081) → `web/observer.html`

## منبع دادهٔ Bitunix (تأییدشده ۲۰۲۶-۱۲-۱۷)
دادهٔ بیت‌یونیکس فقط از endpointهای **عمومی و فقط-خواندنی** (`fapi.bitunix.com/api/v1/futures/market/*`)
خوانده می‌شود — **بدون API Key**. اگر اپ/سایت شما قیمت‌ها را عمومی منتشر کند،
شرایط استفادهٔ Bitunix را بررسی کنید (اپ خصوصی/خانوادگی مشکلی ندارد).

## یادداشت اپ آینده (اکانت‌ها)
برای اپ موبایل (مثلاً اکانت پسرتان) همین endpointهای read-only کافی‌اند؛ وقتی
اکانت‌ها خواسته شد، یک لایهٔ توکن (مثلاً `Authorization: Bearer …`) جلوی همان
مسیرها اضافه می‌شود — بدون تغییر شکل پاسخ‌ها. تا آن زمان، سرور را فقط روی شبکهٔ
خصوصی (نه اینترنت عمومی) در دسترس قرار دهید.
