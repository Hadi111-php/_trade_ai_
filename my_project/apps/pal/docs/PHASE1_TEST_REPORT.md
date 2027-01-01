# گزارش فاز ۱ PAL: Custom Algorithm Registry و Formula DSL

**وضعیت:** انجام شد، تست‌ها پاس شدند. کد اصلی مغزها، دیتابیس مغزها و اتصال زنده تغییر نکرده‌اند.
**شاخه:** `arena/13f0ba93-trade-ai`. این شاخه merge نشده است.

## ۱. دامنه‌ی فاز ۱ (طبق تأیید کاربر)

- Custom Algorithm Registry (ثبت‌دفتر فرمول، append-only، نسخه‌دار)
- Formula DSL Parser امن (بدون `eval` و بدون اجرای کد دلخواه)
- اعتبارسنجی کامل فرمول و نوع داده، تقسیم بر صفر، ممنوعیت lookahead
- تست امنیت و lookahead
- تست روی fixtures مشخص و برچسب‌دار (`SYNTHETIC_STRUCTURAL_FIXTURE`)
- گزارش تست (همین فایل)

**خارج از دامنه (عمداً انجام نشده):** دیتابیس مغزها، منطق مغزها، اتصال زنده، snapshot مغزها (فاز ۴)، ارزیابی آماری روی داده‌ی واقعی، ترید مجازی.

## ۲. ساختار تحویل‌شده

| فایل | نقش |
|---|---|
| `pal/formula/dsl.py` | tokenizer، parser بازگشتی، type checker. فقط توابع whitelist شده |
| `pal/formula/spec.py` | اعتبارسنجی `pal_formula_v1`، hash محتوا، گرید پارامترها |
| `pal/formula/engine.py` | اجرای علّی: grid زمانی، lag ≥ ۰، پنجره‌ی منتهی به i، سه‌ارزشی، شمارش تقسیم بر صفر |
| `pal/formula/selfcheck.py` | فیکسچر **SYNTHETIC** برای تست ساختاری و self-check ثبت |
| `pal/registry.py` | ثبت‌دفتر فایلی: `<root>/<ID>/<version>.json`، فقط نوشتن جدید، فایل read-only |
| `pal/manifest.py` | manifest داده‌ی تاریخی: SHA256، مسیر، بازه، کیفیت، منشأ `UNVERIFIED` |
| `formulas/registry/FML-ZSCORE-MR/1.0.json` | نمونه‌ی واقعی: z-score میانگین‌برگشتی |
| `formulas/registry/FML-BREAKOUT-HL/1.0.json` | نمونه‌ی دوم: شکست کانال (momentum/breakout) |
| `manifests/bybit_1m_manifest.json` | manifest ۱۳ فایل Bybit (UNVERIFIED) |
| `tests/test_formula.py` (38) | DSL، اعتبارسنجی، محاسبه‌ی مستقل z-score، lookahead، گپ، تقسیم بر صفر |
| `tests/test_registry.py` (10) | append-only، conflict، read-only، تشخیص دست‌کاری، path traversal |
| `tests/test_manifest.py` (5) | هش manifest با فایل‌ها، کیفیت، read-only بودن منبع |
| `config/pal.json` + `pal/config.py` | مسیر `formula_registry` از کانفیگ خوانده می‌شود |

## ۳. فرمت فرمول (خلاصه)

فیلدهای الزامی: `formula_id`، `version`، `name`، `author`، `signal_type` (`MEAN_REVERSION`، `MOMENTUM`، `ANOMALY`، `BREAKOUT`)، `inputs`، `parameters` (نوع، کران، پیش‌فرض، گرید)، `definitions` (ترتیبی، بدون forward reference)، `rules` (برچسب + شرط bool)، `default_label`، `invalidation`، `horizons_bars`، `data` (صرافی‌ها، تایم‌فریم، `synthetic: false`)، `entry` (فقط `NEXT_BAR_OPEN`)، `output_schema` (`pal_event_v1`).

برچسب‌های خروجی: `BUY`، `SELL`، `NEUTRAL`، `ANOMALY`، `REVERSAL`، `UNCONFIRMED`. `UNCONFIRMED` برای داده‌ی ناکافی، NaN، گپ و invalidation است و هرگز به‌جای NEUTRAL نمی‌نشیند.

### نمونه‌ی واقعی قابل اضافه‌شدن (z-score، استاندارد)

```
ret      = log(close / lag(close, 1))
ret_prev = lag(ret, 1)
z        = (ret - rmean(ret_prev, window)) / rstd(ret_prev, window)
BUY  when z < -threshold
SELL when z >  threshold
```
`rmean` و `rstd` روی ۱ تا `window` بازده‌ی **قبل** از بار جاری حساب می‌شوند (نوع استاندارد z-score). `rstd` انحراف معیار نمونه (ddof=1) است.

### افزودن فرمول جدید بدون دست‌کاری کد اصلی

```python
from pal.registry import FormulaRegistry
reg = FormulaRegistry("formulas/registry")
reg.register(my_doc)   # اعتبارسنجی، self-check، ثبت read-only
```

## ۴. نتایج تست

| مجموعه | تعداد | نتیجه |
|---|---|---|
| `test_formula` | 38 | OK |
| `test_registry` | 10 | OK |
| `test_manifest` | 5 | OK |
| `test_pal` (فاز ۲) | 24 | OK |
| `test_store` (فاز ۳) | 9 | OK |
| **جمع** | **86** | **OK** |

اجرا: `cd my_project/apps/pal && python3 -m unittest discover -s tests -p 'test_*.py'`

### نکات مهم تست‌ها
- **محاسبه‌ی مستقل z-score:** مقدار موتور با `statistics.fmean`/`stdev` روی بازده‌های قبلی مقایسه شد (دقت ۱e-9).
- **lookahead:** (الف) `prefix_consistency` در سه نقطه‌ی برش؛ (ب) تغییر تصادفی تمام بارهای بعد از برش، برچسب‌ها و مقادیر قبل از برش را عوض نکرد.
- **گپ:** بار جاافتاده → `MISSING_BAR` و پنجره‌های عبورکننده از گپ NaN می‌شوند.
- **تقسیم بر صفر:** حجم صفر → NaN → `UNCONFIRMED/NAN_INPUT`، شمارش `division_by_zero` > 0.
- **امنیت DSL:** attribute، import، رشته، کروشه، تابع ناشناخته، lag منفی/اعشاری، تقسیم بر صفر لفظی، نوع نادرست، زنجیره‌ی مقایسه، طول و عمق بیش از حد.
- **append-only:** نسخه‌ی موجود overwrite نمی‌شود؛ محتوای متفاوت با همان نسخه رد می‌شود؛ دست‌کاری فایل هنگام load شناسایی می‌شود.

## ۵. اشکال‌های پیدا و رفع‌شده در همین فاز

1. **rolling min/max اشتباه بود:** شرط pop در deque برعکس بود. با تست brute-force پیدا شد و اصلاح شد.
2. **فرمول ذخیره‌شده دوباره validate نمی‌شد:** کلید `type` در definitions نرمال‌شده مجاز نبود. الان مجاز است و باید با نوع استنتاج‌شده یکی باشد.
3. **خطای دست‌کاری فایل** به‌جای `RegistryError` به `FormulaError` بالا می‌آمد. اصلاح شد.
4. **تست‌های خودم:** دو اشتباه در تست (token و یک حالت نوع) و یک گرید ناکافی بود. اصلاح شد و ربطی به کد اصلی نداشت.

## ۶. اجرای واقعی (فقط بررسی فرمت، بدون ارزیابی)

فرمول `FML-ZSCORE-MR` روی فایل واقعی `bybit_BTC_2026-08.csv` (۴۴,۶۴۰ بار، ثانیه‌ای، بدون گپ) اجرا شد:
- زمان اجرا: حدود ۰٫۱۷ ثانیه
- گرید: ۴۴,۶۴۰ بار، گپ: ۰، تقسیم بر صفر: ۰
- برچسب‌ها: NEUTRAL ۴۱٬۷۵۴، BUY ۱٬۳۶۹، SELL ۱٬۴۵۶، UNCONFIRMED ۶۱ (گرم‌شدن پنجره)

این فقط **بررسی مسیر داده‌ی واقعی** است. هیچ معیار سودآوری یا اعتبارسنجی آماری از آن نتیجه نمی‌شود. داده‌ی Bybit هنوز `UNVERIFIED` است.

## ۷. محدودیت‌های باقی‌مانده (شفاف)

- **Output schema `pal_event_v1`** فقط به‌عنوان نام ارجاع شده است. خود schema در فاز ۳ تعریف می‌شود.
- **زمان‌های دریافت و snapshot مغزها** (`recv_ts`، زمان محاسبه‌ی سیگنال، زمان snapshot) هنوز در خروجی نیستند. فاز ۴ و ۳.
- **عدم‌قطعیت زمانی Hyperliquid** هنوز ثبت نشده است. `exchange_ts` خالی است و باید در فاز داده صریحاً `UNAVAILABLE` شود.
- **شبیه‌سازی fill** (قیمت ورود واقعی، کارمزد، slippage) هنوز پیاده نشده است. فقط زمان ورود `NEXT_BAR_OPEN` به‌عنوان قاعده ثبت شده است.
- **داده‌ی Bybit UNVERIFIED** است. هر نتیجه‌ی آماری از آن باید با برچسب منشأ گزارش شود.
- **توابع DSL:** فقط توابع لیست‌شده مجازند (`lag`، `rmean`، `rstd`، `rmin`، `rmax`، `abs`، `log`، `sqrt`، `min`، `max`، `cross_above`، `cross_below`). توابع جدید کد می‌خواهند و باید با تست اضافه شوند. این مورد با الزام «بدون دست‌کاری کد اصلی» فرمول‌ها فرق دارد: فرمول‌ها بدون تغییر کد اضافه می‌شوند، اما توابع پایه فقط با کد جدید.

## ۸. منتظر تأیید

فاز ۲ (فرمول‌ها روی داده‌ی واقعی، ارزیاب، کیف پول مجازی) و فاز ۳ (schema پایگاه داده‌ی افزایشی، با backup قبل از تغییر) منتظر تأیید شماست. طبق دستور شما، بدون تأیید وارد فاز بعد نمی‌شوم.
