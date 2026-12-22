# HYPERFLOW — گزارش Phase 0 (حسابرسی و معماری سه مغز)

> وضعیت این سند: **فقط طراحی و حسابرسی**. هیچ کد سیستم اصلی تغییر نکرده، هیچ کدی برای research_sandbox نوشته نشده، و معامله‌ی زنده (LIVE) غیرفعال است.
> برچسب‌ها: `VERIFIED` / `PARTIALLY IMPLEMENTED` / `NOT IMPLEMENTED` / `PROPOSED` / `UNKNOWN`.
> تأیید «از مستندات» به معنای تأیید از کد یا از درخواست زنده نیست؛ دسترسی sandbox به `api.bybit.com`، `api.hyperliquid.xyz` و `fapi.bitunix.com` وجود ندارد (قبلاً TLS/HTTP 000 گرفته شد).

---

## ۱. خلاصه‌ی اجرایی

- هدف اصلی: **Bitunix Futures** تنها بازار پیش‌بینی و ارزیابی است. Bybit (Project B) و Hyperliquid (Project A) فقط منبع اطلاعات کمکی هستند.
- سه مغز: Brain 1 (وزن الگو روی صرافی کمکی)، Brain 2 (تنها تصمیم‌گیرنده و تنها مالک کیف پول Bitunix)، Brain 3 (احتمال روابط بین صرافی‌ها، بدون کیف پول و بدون سیگنال).
- **مهم‌ترین ریسک:** داده‌ی تاریخی Bitunix تا امروز فقط یک پاسخ ۲۰۰ کندلی کاربر است (۱۹۹ کندل پس از حذف یک ردیف معیوب). بدون تاریخچه‌ی کافی Bitunix، هیچ‌کدام از Brain 2 یا Brain 3 قابل آموزش و ارزیابی نیستند.
- **Hyperliquid:** تاریخچه‌ی کندل محدود است (حداکثر ۵۰۰۰ کندل آخر در هر تایم‌فریم)، ولی تاریخچه‌ی فاندینگ بلندتر است.
- **Bitunix funding:** در مستندات endpoint تاریخچه‌ی فاندینگ وجود دارد. بنابراین طبق درخواست شما نباید با نرخ فعلی تقریب زده شود؛ ابتدا باید درخواست زنده (از سمت شما) تأیید کند.

---

## ۲. بخش حسابرسی (الزامی ۱ تا ۹)

### ۲.۱ اجزای موجود
| جزء | وضعیت | یادداشت |
|---|---|---|
| شش الگو در `scalplab/models.py` (`ema_cross`، `rsi_reversion`، `donchian_breakout`، `bb_squeeze`، `macd_flip`، `random_control`) | VERIFIED (وجود دارند) | مستقل از صرافی هستند، ولی بعضی ثابت‌ها هاردکد شده‌اند (مثلاً آستانه‌ی `0.25` در bb_squeeze، `0.55`/`0.4` در confidence) |
| تشخیص رژیم در `scalplab/regimes.py` | VERIFIED | `DEFAULT_REGIME_PARAMS` قابل override است؛ ولی هنوز `EMA 9/21/55`، `ADX 14`، Donchian، Bollinger، Volume Z همه در همین دیکشنری هستند |
| اندیکاتورها در `indicators.py` | VERIFIED | ema، rsi، atr، bollinger، donchian، macd، volume_z |
| Walk-forward / out-of-fold | NOT IMPLEMENTED | `sweep.py` فقط ارزیابی افقی دارد |
| Brain 1 / Brain 2 / Brain 3 (تحقیقاتی) | NOT IMPLEMENTED | فقط طرح |
| سه مغز تولیدی (`TraderBrain` در scalp-lab) | PARTIALLY IMPLEMENTED | یک معامله‌گر قانون‌محور Paper است، نه مغز یادگیرنده |
| مدل‌های یادگیری ماشین، calibration، SHAP | NOT IMPLEMENTED | کتابخانه‌های لازم در `requirements.txt` نیستند |
| Provenance و dataset loader | PARTIALLY IMPLEMENTED | `dataset_provenance.py` و `fetch_futures.py` وجود دارند؛ تست‌های `unittest` در `tests/` همگی OK شدند |
| Paper Wallet مستقل | PARTIALLY IMPLEMENTED | `TraderConfig` ریسک ۱٪ و اهرم ۵ دارد؛ کیف پول مستقل برای Bitunix/Bybit هنوز کامل نیست |

### ۲.۲ اجزای نیازمند تغییر
- `scalplab/models.py`: ثابت‌های هاردکد باید به پیکربندی منتقل شوند (PROPOSED، فقط در فاز بعد).
- `scalplab/regimes.py`: مسیر پیکربندی تأیید شود (PARTIALLY IMPLEMENTED).
- `scalplab/config.py` و `TraderConfig`: تناقض اهرم (ببینید بخش ۲.۸).
- `scalplab/data.py`: مسیر Binance و Bybit باید از پایپ‌لاین خارج شود (ببینید بخش ۲.۴).

### ۲.۳ اجزای مفقود
- Brain 1، Brain 2 و Brain 3 تحقیقاتی؛ `research_sandbox/` (NOT IMPLEMENTED)
- Adapter لایه‌ی صرافی Bybit / Bitunix / Hyperliquid با رابط یکسان (NOT IMPLEMENTED)
- Walk-forward و out-of-fold (NOT IMPLEMENTED)
- Calibration (Platt / Isotonic) و SHAP (NOT IMPLEMENTED)
- Versioned model interface و artifact (`model.pkl`، `feature_pipeline.json`، `metadata.json`) (NOT IMPLEMENTED)
- Error correlation check (NOT IMPLEMENTED)
- Audit تشخیص نشت زمانی (NOT IMPLEMENTED)
- Database / cache (NOT IMPLEMENTED — در ریپو DB وجود ندارد)

### ۲.۴ کانکتورهای عمومی داده (بررسی از مستندات)

**Bybit (Project B، کمکی) — مستندات بررسی شد**
- کندل: `GET /v5/market/kline` با `category=linear`، حداکثر ۱۰۰۰، ترتیب نزولی، `interval=60` (VERIFIED از مستندات؛ کد `fetch_futures.py` هم همین را دارد).
- فاندینگ تاریخی: `GET /v5/market/funding/history` (VERIFIED از مستندات).
- Open Interest تاریخی: `GET /v5/market/open-interest` با `intervalTime` از `5min` تا `1d`، `limit` تا ۲۰۰، `startTime/endTime`. مقدار `openInterest` مجموع دو طرف است و برای مقایسه‌ی بین صرافی باید `singleOpenInterest` استفاده شود (VERIFIED از مستندات).
- دفتر سفارش: `GET /v5/market/orderbook` فقط نمای فعلی است (VERIFIED؛ تاریخچه ندارد).
- Liquidation تاریخی از REST عمومی: UNKNOWN (در منابع بررسی‌شده فقط stream دیده شد).

**Bitunix (هدف) — مستندات بررسی شد**
- کندل: `GET /api/v1/futures/market/kline`، `limit` حداکثر ۲۰۰، `endTime` انحصاری، کندل بسته (VERIFIED از مستندات؛ قبلاً در پاسخ کاربر هم تأیید شد).
- **تاریخچه‌ی فاندینگ:** `GET /api/v1/futures/market/get_funding_rate_history` با `symbol`، `startTime`، `endTime`، `limit` (حداکثر ۲۰۰، پیش‌فرض ۱۰۰)، فیلدهای `fundingRate`، `fundingTime`، `markPrice`. **در مستندات وجود دارد، ولی هنوز درخواست زنده انجام نشده** (PARTIALLY IMPLEMENTED: docs-verified، live UNKNOWN). توجه: یکی از نسخه‌های مستند پارامتر `starTime` (با تایپ اشتباه) دارد؛ قبل از استفاده باید با درخواست واقعی تأیید شود.
- عمق بازار: `GET /api/v1/futures/market/depth` (فقط نمای فعلی؛ تاریخچه ندارد).
- Open Interest تاریخی و Liquidation تاریخی: در مستندات Bitunix که بررسی شد **پیدا نشد** → UNKNOWN. (نتایج جستجو مربوط به Binance بودند و استفاده نشدند.)
- عمق تاریخچه‌ی کندل Bitunix (چند سال، چند کندل): UNKNOWN تا درخواست زنده.

**Hyperliquid (Project A، کمکی) — مستندات بررسی شد (با منابع ثانویه‌ی تأییدکننده)**
- کندل `candleSnapshot`: حداکثر **۵۰۰۰ کندل آخر** در هر تایم‌فریم. برای 1h حدود ۲۰۸ روز، برای 4h حدود ۸۳۳ روز، برای 15m حدود ۵۲ روز، برای 1m حدود ۳٫۵ روز. **تاریخچه‌ی بلند برای 1h/4h از API ممکن نیست؛ کندل بلندمدت باید از راه دیگری تأمین شود یا محدود بماند** (VERIFIED از مستندات؛ شماره‌ها از منابع ثانویه‌ی بررسی‌شده گرفته شده و باید با مستندات رسمی هم چک شود).
- فاندینگ `fundingHistory`: ساعتی، از ۲۰۲۳ به بعد، ۵۰۰ ردیف در هر درخواست (صفحه‌بندی با startTime) (VERIFIED از مستندات منبع ثانویه؛ تأیید رسمی لازم است).
- Open Interest: در API رسمی فقط مقدار فعلی (`metaAndAssetCtxs`) دیده شد. تاریخچه‌ی OI فقط از منابع ثانویه پیدا شد → UNKNOWN از مستندات رسمی.
- Liquidation بازار: در API رسمی فید مستقیم دیده نشد؛ فیلدی از نوع liquidation روی fill ها است → UNKNOWN.
- دفتر سفارش تاریخی: API رسمی ندارد؛ آرشیو S3 با L2 snapshot ماهانه، بدون تضمین زمان‌بندی، وجود دارد (منبع ثانویه) → UNKNOWN تا بررسی رسمی.
- محدودیت نرخ: ۱٬۲۰۰ وزن در دقیقه per IP.

**جمع‌بندی کانکتورها:** فقط Bybit کندل و فاندینگ و OI تاریخی را از مستندات رسمی دارد؛ Bitunix کندل و فاندینگ تاریخی (docs) را دارد؛ Hyperliquid فاندینگ بلند و کندل کوتاه دارد. OI تاریخی و liquidation تاریخی برای Bitunix پیدا نشد.

### ۲.۵ ساختارهای دیتابیس
- در ریپو دیتابیس وجود ندارد (NOT IMPLEMENTED).
- ذخیره‌سازی فعلی: CSV و Parquet در `data/`، JSON در `results/`، و JSONL logs (`logger.py`).
- فایل‌های `btcusdt_1h_*` مشتق‌شده (train/test/h1/h2/lastyear) **بدون ستون provenance** هستند و بعضی‌شان با هم همپوشانی دارند.
- پیشنهاد (PROPOSED): ذخیره‌ی خام به‌صورت append-only با manifest و sha256، و لایه‌ی indexed با SQLite یا Parquet برای خواندن سریع. این تصمیم در فاز بعد انجام می‌شود.

### ۲.۶ تعریف feature و label فعلی
- **feature:** اسنپ‌شات لحظه‌ی t از `build_snapshot` (ATR%، RSI، Bollinger، Donchian، MACD، Volume Z) و regime. محاسبه فقط از داده‌ی `<= t` (ادعای کد؛ در Phase 0 صحت‌سنجی نشده).
- **label فعلی:** نتیجه‌ی معامله‌ی شبیه‌سازی‌شده‌ی TraderBrain (سود/زیان خالص با کارمزد و slippage). در `sweep.py` افق ارزیابی ثابت است.
- **label جدید پیشنهادی (PROPOSED):** برای Brain 2، نتیجه‌ی خالص پس از کارمزد، فاندینگ و slippage در افق مشخص از زمان تصمیم. برای Brain 1، برچسب فقط از صرافی کمکی. برای Brain 3، پنج برچسب بولی رابطه (ببینید بخش ۴).

### ۲.۷ ریسک نشت زمانی (Temporal leakage)
1. **Look-ahead در کندل:** کندل فعال (forming) نباید وارد شود. Bybit و Bitunix هر دو کندل فعال را در پاسخ می‌دهند؛ در نمونه‌ی کاربر یک کندل فعال بود و کنار گذاشته شد.
2. **زمان دریافت در برابر زمان رویداد:** فاندینگ و OI ممکن است با تأخیر منتشر شوند. باید `receipt_ts` ثبت شود.
3. **پنجره‌های walk-forward:** Brain 1 و Brain 3 باید در هر fold دوباره آموزش ببینند و خروجی fold k فقط از مدل آموزش‌دیده روی داده‌ی قبل از k باشد.
4. **همپوشانی داده‌ها:** فایل‌های مشتق‌شده‌ی فعلی همپوشانی دارند؛ قبل از هر آموزش باید حذف یا کنترل شوند.
5. **نرمال‌سازی آماری:** اگر میانگین یا std روی کل دوره محاسبه شود، نشت ایجاد می‌شود. باید rolling یا فقط روی train باشد.
6. **Brain 3 و lead-lag:** تعریف `t+δ` و `Δ` باید دقیقاً بعد از `t` باشد؛ برچسب فقط با داده‌ی قابل دسترس بعد از تصمیم ساخته شود.
7. **تأیید مستقیم:** دستور audit باید در فاز بعد ساخته شود (NOT IMPLEMENTED).

### ۲.۸ تست‌های لازم
- تست نشت زمانی: تغییر داده‌ی آینده نباید فیچر گذشته را تغییر دهد (PROPOSED).
- تست out-of-fold برای Brain 1 و Brain 3 (PROPOSED).
- تست تطابق timestamp و حذف کندل فعال (بخشی موجود: `test_fetch_futures.py`).
- تست برچسب فاندینگ و کارمزد (PROPOSED).
- تست پیکربندی: هیچ مقدار هاردکد در pattern و regime (PROPOSED).
- تست تبعیض‌ناپذیری: Brain 2 نباید وزن Brain 1 را تغییر دهد (PROPOSED).
- وضعیت فعلی: `python3 -m unittest discover -s tests` در `futures-scalp-lab` **OK**؛ `python3 -m scalplab selftest` **PASS**؛ `npm test` در `futures-pwa` **PASS**.

### ۲.۹ ریسک‌های مهاجرت و سازگاری
- **داده‌ی Bybit محلی بدون provenance است:** `btcusdt_1h_bybit.csv` (۴۹٬۹۵۷ ردیف، ۲۰۲۰-۰۳-۲۵ تا ۲۰۲۵-۱۲-۰۵) منبع ثبت‌شده ندارد. قبل از استفاده باید با downloader و manifest دوباره دریافت شود.
- **تناقض اهرم:** `config.py` اهرم **۳.۰** و `TraderConfig` اهرم **۵.۰** دارد. (VERIFIED در کد)
- **داده‌ی شبیه‌سازی‌شده در موتور فعلی:** `TraderConfig` پیش‌فرض `data_mode=synthetic` دارد. (VERIFIED)
- **Binance و CoinGecko در موتور فعلی:** در `data.py`، `auto.py`، `net_fishing_engine.py`، `sweep.py`، `trader_brain.py`، `report.py`، `config.py` و `cloud_signals.py` دیده می‌شوند. (VERIFIED)
- **`requirements.txt` فعلی:** فقط کتابخانه‌ی استاندارد پایتون است. (VERIFIED)
- **مدل‌ها:** هیچ artifact یادگیری ماشین در ریپو نیست. (VERIFIED)

---

## ۳. پاسخ به سؤال‌های باز شما (تصمیم‌ها)

| # | موضوع | تصمیم | وضعیت |
|---|---|---|---|
| 1 | شش الگو | همان شش الگوی `models.py` بدون بازتعریف، روی همه‌ی صرافی‌ها؛ پارامترها configurable | PROPOSED (ثابت‌های هاردکد باید منتقل شوند) |
| 2 | دارایی‌ها | BTC و ETH فعال؛ SOL غیرفعال تا وجود داده‌ی واقعی Bitunix SOL؛ افزودن SOL فقط با config | PROPOSED |
| 3 | تایم‌فریم | فاز ۱: 1h و 4h؛ فاز ۲: احتمالاً 15m و 5m؛ 1m فقط ضبط زنده | PROPOSED |
| 4 | کتابخانه‌ها | `numpy`، `pandas`، `scipy`، `scikit-learn`، `pyarrow`، `shap`؛ اختیاری: `lightgbm`/`xgboost`، `optuna`؛ فقط در `research_sandbox/requirements.txt` | PROPOSED |
| 5 | Order book | فقط با ضبط زنده؛ فاز ۱ بدون order book؛ فاز ۲ در صورت پیاده‌سازی ضبط زنده | PROPOSED |
| 6 | فاندینگ Bitunix | تاریخچه در مستندات وجود دارد؛ ابتدا درخواست زنده؛ اگر تأیید نشد، Brain 2 بدون فاندینگ آموزش ببیند؛ **هیچ تقریبی با نرخ فعلی** | PROPOSED؛ live UNKNOWN |
| 7 | مسیر | `research_sandbox/` در همین برنچ، بدون تغییر سیستم اصلی | PROPOSED |
| 8 | تناقض اهرم | پارامتر configurable با پیش‌فرض **۵** (مطابق مشخصات کیف پول کاغذی)؛ `config.py` باید به همان پارامتر ارجاع دهد | PROPOSED (هنوز اعمال نشده) |

**توجه:** قبل از این سند، در مشخصات کاری ما `leverage 5` برای هر دو کیف پول گفته شده بود. تناقض `config.py` هنوز در کد حل نشده است.

---

## ۴. طراحی سه مغز (PROPOSED)

- **Brain 1 (کمکی):** وزن شش الگو برای هر دارایی + ویژگی‌های خام صرافی کمکی + metadata کیفیت داده. بدون کیف پول، بدون سیگنال خرید/فروش، بدون کنترل مستقیم روی Brain 2. فقط روی داده‌ی صرافی کمکی آموزش می‌بیند.
- **Brain 2 (Bitunix):** تنها تولیدکننده‌ی سیگنال نهایی و تنها مالک کیف پول Bitunix (paper). ورودی‌ها: شش الگو روی Bitunix، ویژگی‌های Bitunix، خروجی Brain 1، و احتمالات Brain 3. هدف: خالص PnL پس از کارمزد، فاندینگ و slippage. کالیبراسیون Platt یا Isotonic. **چهار پیکربندی مستقل A/B/C/D** با همان هدف، timestamp، افق و کارمزد.
- **Brain 3 (رابطه):** پنج احتمال (Lead A→B، Lead B→A، Simultaneous، Inverse، No relationship)، confidence = `1 - normalized_entropy`، تعداد نمونه، قابلیت اعتماد تاریخی، و symbol/timeframe/horizon. بدون کیف پول، بدون سیگنال، بدون veto، بدون کنترل وزن یا آستانه‌ی Brain 2، و بدون حلقه‌ی بازخورد با Brain 2.

### ۴.۱ تأیید ۲۰ مورد (وضعیت: PROPOSED، نه پیاده‌سازی‌شده)
1. Project A: Hyperliquid کمکی، Bitunix هدف — **PROPOSED** (طبق مشخصات)
2. Project B: Bybit کمکی، Bitunix هدف — **PROPOSED**
3. Bitunix هدف در هر دو پروژه — **PROPOSED**
4. Brain 1 بدون کیف پول و بدون سیگنال — **PROPOSED**
5. Brain 3 بدون کیف پول، بدون سیگنال، خروجی احتمال — **PROPOSED**
6. Brain 2 تنها تولیدکننده‌ی سیگنال و تنها مالک کیف پول — **PROPOSED**
7. شش الگو و regime روی همه‌ی صرافی‌ها — **PROPOSED** (کد الگوها موجود، ولی ثابت‌ها هنوز هاردکد)
8. CoinGecko، Binance، `net_fishing_engine.py` و داده‌ی شبیه‌سازی‌شده از research_sandbox **حذف** می‌شوند — **PROPOSED** (در sandbox هنوز ساخته نشده؛ موتور فعلی همچنان دارد و دست‌نخورده می‌ماند)
9. تناقض اهرم حل شود — **PROPOSED** (هنوز حل نشده)
10. SOL غیرفعال تا داده‌ی واقعی Bitunix SOL — **PROPOSED**
11. Order book فقط فاز ۲ — **PROPOSED**
12. فاندینگ Bitunix تقریب زده نمی‌شود — **PROPOSED**
13. هر سه مغز از داده + الگو یاد می‌گیرند (نه فقط الگو و نه فقط داده) — **PROPOSED**

---

## ۵. محدودیت‌ها و UNKNOWN ها

- OI تاریخی و liquidation تاریخی برای **Bitunix**: UNKNOWN (در مستندات پیدا نشد).
- liquidation تاریخی برای **Bybit** از REST: UNKNOWN.
- عمق تاریخچه‌ی کندل **Bitunix**: UNKNOWN تا درخواست زنده.
- فاندینگ تاریخی **Bitunix**: docs-verified، live UNKNOWN.
- دفتر سفارش تاریخی: برای هیچ صرافی API رسمی تاریخی پیدا نشد → فقط ضبط زنده (فاز ۲).
- Hyperliquid کندل بلند: با API ممکن نیست (سقف ۵۰۰۰ کندل).
- sandbox به هیچ‌کدام از میزبان‌های صرافی دسترسی ندارد؛ **همه‌ی دانلودها را شما از دستگاه خودتان انجام می‌دهید.**
- نمونه‌ی Bitunix فعلاً کوچک است (۱۹۹ کندل)؛ نتیجه‌ی آماری از آن معتبر نیست.

---

## ۶. برنامه‌ی پیشنهادی فازها (PROPOSED)

1. **فاز ۰ (این سند):** حسابرسی و معماری. منتظر تأیید شما.
2. **فاز ۱:** داده. دانلود دوباره‌ی Bitunix، Bybit و Hyperliquid با manifest و provenance؛ قرنطینه‌ی داده‌ی نامعتبر؛ ساخت `research_sandbox/` و adapter واحد؛ رفع تناقض اهرم؛ حذف مسیرهای داده‌ی شبیه‌سازی‌شده از sandbox.
3. **فاز ۲:** Brain 1 و Brain 3 با walk-forward و out-of-fold، سپس Brain 2 با چهار پیکربندی A/B/C/D، calibration، SHAP، error correlation، و ارزیابی.
4. **فاز ۳:** ضبط زنده‌ی order book و OI برای Bitunix (در صورت تأیید)، ارزیابی paper، و گزارش نهایی.

هیچ مرحله‌ای بدون تأیید شما شروع نمی‌شود. معامله‌ی زنده تا تأیید صریح و ثبت تیکت غیرفعال می‌ماند.

---

## ۷. ارزیابی مورد نیاز (در فاز آینده)

- خالص PnL پس از کارمزد، فاندینگ و slippage؛ win rate؛ profit factor؛ max drawdown؛ Sharpe.
- معیارهای پذیرش (همه configurable): Sharpe > 1.0؛ حداقل ۱۰۰ معامله در هر fold؛ ≥ ۴ از ۵ fold مثبت؛ افت cross-asset < ۳۰٪؛ افزایش cross-exchange > ۵٪؛ |ρ| خطای Brain 1 و Brain 2 < ۰٫۷؛ بدون نشت زمانی؛ ablation معنادار.
- گزارش جداگانه برای: هر دارایی، هر تایم‌فریم، هر رژیم، زمان اختلاف Bitunix و کمکی، و confidence بالا/پایین Brain 3.
- نتایج train تاریخی، walk-forward و out-of-sample جداگانه گزارش می‌شوند.

---

## ۸. وضعیت شاخه و کامیت

- شاخه: `arena/87350144-trade-ai`.
- این سند فقط مستندات است؛ کد تغییر نکرده و معامله‌ی زنده فعال نشده.
