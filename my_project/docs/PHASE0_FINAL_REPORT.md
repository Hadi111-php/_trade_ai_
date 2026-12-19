# گزارش نهایی Phase 0 — HYPERFLOW سه‌مغزی (فقط فیوچرز، Bybit و Bitunix)

تاریخ: 2026-12-19 · شاخه: `arena/87350144-trade-ai` · وضعیت: **Paper only، Live غیرفعال**

این گزارش ۱۴ بخش دارد. هر ادعا با وضعیت مشخص آمده است: VERIFIED، UNVERIFIED، NOT_IMPLEMENTED، یا NOT_VERIFIED.

---

## ۱. معماری

سه مغز، هر کدام با وظیفه‌ی مشخص:

| مغز | صرافی | کیف‌پول | وظیفه | وضعیت |
|---|---|---|---|---|
| ۱ | Bybit (فیوچرز) | مستقل، ۱۰۰۰ USDT | داده‌ی کمکی؛ کیف‌پول و یادگیری خودش | کیف‌پول و یادگیری ساخته شد (Paper) |
| ۲ | Bitunix (فیوچرز) | مستقل، ۱۰۰۰ USDT | تنها تولیدکننده‌ی تصمیم و سیگنال | کیف‌پول و یادگیری ساخته شد (Paper) |
| ۳ | — | ندارد | رابطه‌ی سیگنال‌ها با نتیجه‌ی خالص؛ فقط احتمال | احتمال ساخته شد؛ `PROPOSED`، بدون کنترل مغز ۲ |

لایه‌ها (ماژول‌ها در `research_sandbox/`):
- **داده:** `shared/adapters/` (Bybit، Bitunix)، `shared/candles.py` (اعتبارسنجی، قرنطینه، شکاف)، `shared/ingest.py` (manifest با sha256 و provenance)
- **کیف‌پول:** `shared/wallet.py` (کیف‌پول کاغذی: اندازه‌ی پوزیشن، اهرم، کارمزد، سقف ضرر روزانه)
- **تصمیم و یادگیری:** `evaluation/learn_brains.py` (رگرسیون لجستیک، آستانه، checkpoint)
- **ارزیابی:** `evaluation/run_brains.py` (اجرای قوانین ثابت، تقسیم زمانی، مغز ۳)
- **پیکربندی:** `configs/research.json` (اعتبارسنجی fail-closed در `shared/config.py`)

جدا از این، `my_project/apps/futures-scalp-lab` (موتور قانون‌محور قدیمی) و `my_project/apps/futures-pwa` (داشبورد Bybit) وجود دارند و دست‌نخورده‌اند، جز تغییرات حذف منابع غیرمجاز.

قانون‌های معماری که در کد اعمال شده‌اند:
- فقط فیوچرز (Spot وجود ندارد)
- فقط Bybit و Bitunix به‌عنوان منبع داده (Binance، OKX، CoinGecko، Hyperliquid حذف شده‌اند)
- داده‌ی ساختگی، تصادفی یا placeholder در مسیر تولید وجود ندارد
- هیچ کندلی ساخته، اصلاح یا پر نمی‌شود؛ رکورد مشکوک قرنطینه می‌شود
- سیگنال‌ها فقط از کندل‌های بسته تا همان لحظه ساخته می‌شوند؛ ورود در open کندل بعد

**پایگاه داده (DB) و cache:** پیاده‌سازی نشده. فعلاً فایل CSV، JSON و manifest استفاده می‌شود. ایندکس‌گذاری و cache برای خواندن کم‌تأخیر **NOT_IMPLEMENTED** است.

---

## ۲. نقشه‌ی مهاجرت

| قبلی | وضعیت جدید |
|---|---|
| چهار مغز (شامل مغز چهارم) | سه مغز. هیچ مغز چهارمی در کد جدید وجود ندارد. |
| `scalplab/` (موتور قانون‌محور، Bybit + CSV) | باقی مانده؛ داده‌ی ساختگی، Binance و OKX حذف شد. نقش: نمونه‌ی قانون‌های MACD و RSI. |
| `net_fishing_engine.py` و لانچرهایش | **حذف شد** (`76cf0c0`) — تأیید شده. هیچ فایل Python یا CI وابسته‌ای باقی نمانده. |
| `futures-pwa` (داشبورد) | Bybit-only؛ حالت Mock حذف شد (`39f2db8`). |
| `synthetic` reports و نتایج قدیمی | بایگانی شد: `my_project/archive/2026-12-19_pre-bybit-bitunix/` |
| منطق meta/recommendation مغز چهارم | بخشی به مغز ۳ منتقل شد (احتمال رابطه‌ها). بقیه حذف شد؛ توضیح در بخش ۸. |

**هشدار باز:** تب «تور ماهیگیری» در PWA (`index.html`، `view.js`) هنوز وجود دارد. وقتی سیگنال نیست، از قیمت پیش‌فرض **۶۴۰۰۰** و ATR ساختگی `price × 0.004` استفاده می‌کند. این مقدار ساختگی است و طبق قانون باید حذف شود. تصمیم شما لازم است (بخش ۱۲).

---

## ۳. تغییر فایل‌ها

- **کل شاخه نسبت به `6017b5a`:** ۱۴۶ فایل، +۴۳۴٬۷۱۵ و −۱٬۳۰۵ خط (بیشترش CSV داده‌ی validated است).
- **تغییرات اصلی:**
  - حذف: `net_fishing_engine.py`، `start-net-fishing.bat/.sh`، حالت‌های `synthetic` و `binance` در scalp-lab، Mock در PWA
  - اضافه: `research_sandbox/` (shared، adapters، evaluation، tests، configs، checkpoints، reports)، `scripts/termux_fetch_and_push.sh`، `my_project/archive/`
  - تغییر: `scalplab/fetch_futures.py` (downloader با manifest)، `server.js` (Bybit-only)، `README` ها
- **commit ها (از جدید به قدیم):** `a87a41e` (config فاندینگ)، `883b788` (کارمزد رسمی و بازآموزی)، `4c93c0b` (تلورانس و یادگیری)، `9fc63b5` (کیف‌پول و مغز ۳)، `517f76a` (ingest Termux)، `81ae45b` و `0b5436b` (اسکریپت Termux)، `0debc1f` و `39f2db8` (Mock و بایگانی)، `3dd4529` (research_sandbox، push زودهنگام)، `76cf0c0` (حذف منابع و net_fishing)، و کامیت‌های قبلی Phase 0.

---

## ۴. پایگاه داده (DB)

- **وضعیت:** NOT_IMPLEMENTED. هیچ DB در پروژه نیست.
- **جایگزین فعلی:** CSV کندل (`validated/`)، قرنطینه (`quarantine/*.jsonl`)، manifest هر ingest (sha256 فایل منبع و خروجی، تعداد ردیف‌ها، شکاف، provenance، زمان دریافت)، checkpoint JSON با hash داده.
- **رویدادهای تغییرناپذیر (audit):** به شکل append-only در فایل نیست؛ هر ingest فایل جدید با tag می‌سازد و نسخه‌ی قبلی بازنویسی نمی‌شود. اما audit log کامل هنوز نیست.
- **لازم برای Phase بعد:** انتخاب DB (مثلاً SQLite برای شروع) و جدول‌های کندل، معامله، رویداد و checkpoint.

---

## ۵. پیکربندی (انتقال‌یافته)

همه‌ی مقادیر کلیدی در `configs/research.json` هستند و با `shared/config.py` اعتبارسنجی می‌شوند:

| بخش | مقدار | وضعیت |
|---|---|---|
| `wallet` | ۱۰۰۰ USDT، اهرم ۵، isolated (cross قابل انتخاب)، ریسک ۱٪، سقف ضرر روزانه ۳٪ | تأیید شده در کد؛ اعتبارسنجی شده |
| `costs.taker_fee_bps` | Bybit ۵٫۵، Bitunix ۶ | از صفحات رسمی VIP0 (بخش ۶) |
| `costs.slippage_bps` | ۵ | فرض؛ اندازه‌گیری نشده |
| `costs.apply_funding` | `false` | NOT_IMPLEMENTED (بخش ۶) |
| `validation.ohlc_tolerance_pct` | ۰٫۰۶ | تصمیم شما؛ مقدار کندل دست‌نخورده است |
| `live_trading.enabled` | `false` | تأیید؛ validator در صورت `true` رد می‌کند |
| `brain3` | `status: PROPOSED` | بدون کنترل مغز ۲ |
| `exchanges` | فقط Bybit و Bitunix | Binance، OKX، CoinGecko، Hyperliquid غیرمجاز |

**متغیر محیطی (env):** برای کیف‌پول و کلیدها استفاده نشده است. کلید API هم وجود ندارد (داده‌ی عمومی است). متغیرهای `PORT`، `BYBIT_API_URL` و توکن داشبورد از قبل در PWA و scalp-lab هستند.

---

## ۶. وضعیت آداپترها

| صرافی | بخش | وضعیت | دلیل |
|---|---|---|---|
| Bybit | کندل ۱h (`/v5/market/kline`) | **VERIFIED از مستندات؛ داده‌ی واقعی گرفته شد** | Termux: ۱۳٬۱۵۲ کندل، ۰ رد، ۰ شکاف |
| Bybit | کارمزد | **OFFICIAL_PUBLIC_VIP0**: taker 0.055%، maker 0.02% | Help center رسمی (منبع در config) |
| Bybit | funding | **NOT_VERIFIED / NOT_APPLIED** | endpoint از sandbox پاسخ نداد؛ اجرای Termux لازم است |
| Bybit | open interest | NOT_IMPLEMENTED | فقط snippet دیده شد؛ تأیید نشد |
| Bitunix | کندل ۱h (`/api/v1/futures/market/kline`) | **VERIFIED از پاسخ واقعی** | Termux: ۱۳٬۱۵۲ کندل؛ ۸۸ کندل با تلورانس ۰٫۰۶٪ پذیرفته شد |
| Bitunix | کارمزد | **OFFICIAL_PUBLIC_VIP0**: taker 0.06%، maker 0.02% | صفحه‌ی رسمی `bitunix.com/service/handling-fee` (بررسی شد) |
| Bitunix | funding | **پاسخ واقعی دریافت شد، تاریخچه‌ی کامل NOT_APPLIED** | صفحه‌ی اول (۲۰۰ ردیف، فاصله‌ی ۸ ساعت) واقعی بود؛ صفحه‌بندی کامل از sandbox ممکن نیست |
| Bitunix | open interest تاریخی | NOT_SUPPORTED | در مستندات پیدا نشد |
| هر دو | سفارش، حساب، position، cancel، instrument specs | NOT_IMPLEMENTED | در Phase 0 لازم نیست؛ live غیرفعال است |

---

## ۷. تأیید کیف‌پول

کیف‌پول (`shared/wallet.py`) با ۱۱ تست پوشش داده شده:
- اعتبارسنجی پارامترها (اهرم، حالت margin، ریسک، سقف ضرر)
- اندازه‌ی پوزیشن: ریسک = ۱٪ equity، اهرم حداکثر ۵، مارجین ≤ equity
- کارمزد هر دو طرف (ورود و خروج)، خالص = brut − کارمزد
- SL قبل از TP وقتی هر دو در یک کندل باشند
- سقف ضرر روزانه: بعد از ۳٪ ضرر تا روز بعد ورود نمی‌شود
- یک پوزیشن باز در هر لحظه
- استقلال کیف‌پول‌ها (ضرر A روی B اثر ندارد)
- ورود در open کندل بعد، نه close کندل سیگنال (بدون look-ahead)
- بخش‌های پیوسته (شکاف زمانی داده‌ها را پر نمی‌کند)

**مدل‌سازی ناقص‌مانده:** liquidation، funding، slippage پویا، partial fill، و ضرر ناشی از حرکت شکاف بین کندل‌ها.

---

## ۸. روش مغز ۳

- **ورودی:** سیگنال‌های مغز ۱ و ۲ و بازده‌ی هر دو صرافی روی timestamp های مشترک (۱۳٬۱۵۲ کندل).
- **lead-lag:** همبستگی بازده‌ی log بین دو صرافی در lag های −۲ تا +۲. نتیجه: lag صفر ۰٫۹۹۹۸، و lag های ±۱ و ±۲ نزدیک صفر. یعنی هیچ صرافی جلوتر حرکت نمی‌کند.
- **جدول رابطه:** دسته‌ها (`agree_long`، `agree_short`، `conflict`، `bitunix_only`). احتمال سود بعد از کارمزد فقط روی train با Laplace smoothing. OOS فقط برای گزارش.
- **نتیجه:** هیچ دسته‌ای سودده نیست. احتمال توافق صعودی ۳۵٪، توافق نزولی ۳۷٪ (train). نرخ پایه‌ی OOS: ۳۶٫۶٪. Brier: ۰٫۲۳۲.
- **کنترل:** مغز ۳ فقط `reports/brain3_relationships_v1.json` را می‌نویسد. وزن، آستانه یا تصمیم مغز ۲ را تغییر نمی‌دهد (`controls_brain2: false`).
- **منتقل‌شده از مغز چهارم:** فقط ایده‌ی «احتمال رابطه با نتیجه‌ی خالص». منطق دیگر حذف شد.

---

## ۹. گزارش مهاجرت (reuse / convert / retrain / cannot-migrate)

| دسته | مورد | توضیح |
|---|---|---|
| **Reuse** | `data/btcusdt_1h_bybit.csv` (و مجموعه‌های قدیمی) | UNVERIFIED؛ با آینه‌ی Bybit روی ۳۵٬۱۵۹ کندل مطابقت دارد |
| **Reuse** | کندل Bybit و Bitunix (اجرای Termux) | VERIFIED از پاسخ رسمی و hash؛ UNVERIFIED از نظر تأیید مستقل با داده‌ی بازار |
| **Reuse** | قوانین ثابت MACD/RSI scalp-lab | به‌عنوان baseline نگه داشته شد |
| **Convert** | پیست‌های کاربر (`data/raw/*/user_paste`) | به‌صورت validated با manifest، بخشی از ۱۹۹ ردیف |
| **Convert** | نتایج Bybit 4h آینه‌ی GitHub | validated، UNVERIFIED |
| **Retrain** | مغز ۱ و مغز ۲ | از صفر روی داده‌ی واقعی Termux؛ checkpoint با hash |
| **Retrain** | آستانه‌ی تصمیم | روی validation انتخاب شد |
| **Cannot migrate** | `report_20260830-212132` و `report_demo-syn-1` و `trader_report_trader-demo-1` و `trades_trade-demo-*` | synthetic یا demo؛ بایگانی شدند |
| **Cannot migrate** | `RESULTS_REAL_DATA.md`، `RESULTS_1YEAR_ANALYSIS.md` | منبع داده‌ی نامشخص؛ بایگانی |
| **Cannot migrate** | `net_fishing_engine.py` | حذف شد (تأیید شما) |
| **Cannot migrate** | checkpoint یا وزن قدیمی در مخزن | بازرسی شد؛ هیچ فایل وزنی پیدا نشد |
| **Cannot migrate** | `BTC_OHLCV_15m.csv` | منبع و provenance تأیید نشده؛ فقط به‌عنوان UNVERIFIED نگه داشته شد |

**تقسیم زمانی:** train ۶۰٪، validation ۲۰٪، OOS ۲۰٪ (زمانی و بدون shuffle). داده‌ی Bybit و Bitunix هر دو ۲۰۲۵-۰۶-۱۸ تا ۲۰۲۶-۱۲-۱۷ را پوشش می‌دهند.

**گسست داده:** نسبت به قبل، بازه‌ی ۲ تا ۱۰ دسامبر با اجرای Termux پر شد. اما این داده هنوز UNVERIFIED است.

---

## ۱۰. نتایج تست‌ها

| پروژه | دستور | نتیجه |
|---|---|---|
| research_sandbox | `python3 -m unittest discover -s tests -t .` | **۵۱ از ۵۱ OK** |
| scalp-lab (selftest) | `python3 -m scalplab selftest` | **PASS** |
| scalp-lab (unit) | `python3 -m unittest discover -s tests` | **۳۸ از ۳۸ OK** |
| futures-pwa | `npm test` | **۲۲ از ۲۲ pass** |
| CI | در مخزن `.github/workflows` وجود ندارد | — |

پوشش تست‌ها (به‌صورت خلاصه):
- اعتبارسنجی آداپتر و پارسر با پاسخ واقعی
- فیلتر فیوچرز، provenance، timestamp، قرنطینه، شکاف
- کیف‌پول، کارمزد، ضرر روزانه، جداسازی کیف‌پول‌ها
- بدون look-ahead در ویژگی‌ها و برچسب‌ها
- hash checkpoint و بارگذاری امن
- تلورانس OHLC (پذیرش، قرنطینه، مقدار دست‌نخورده)
- config اعتبارسنجی (live، منابع، اهرم)

**تست‌های ناکامل:** هیچ‌کدام از تست‌های بالا شکست نخورده‌اند. اما تست‌های نبود duplicate learning، cross-brain contamination و adapter switching در کد هنوز نوشته نشده‌اند (NOT_IMPLEMENTED).

---

## ۱۱. چک‌لیست Live (وضعیت فعلی)

| مورد | وضعیت |
|---|---|
| `live_trading.enabled = false` به‌صورت پیش‌فرض | ✅ |
| validator در صورت `true` خطا می‌دهد | ✅ |
| ثبت تیکت مجوز با audit trail | ❌ NOT_IMPLEMENTED |
| کلید API با کمترین دسترسی و بدون withdraw | ❌ (کلید اصلاً استفاده نشده) |
| Kill switch سراسری (در sandbox) | ❌ NOT_IMPLEMENTED (در PWA یک Kill Switch هست ولی برای sandbox نیست) |
| Dashboard با برچسب «LIVE DISABLED / PAPER ACTIVE» | ❌ NOT_IMPLEMENTED |
| سفارش مجازی هرگز واقعی نشان داده نشود | ⚠️ فقط در کیف‌پول کاغذی؛ برچسب UI هنوز نیست |
| ارسال سفارش به صرافی | ❌ هیچ کد ارسال سفارش در sandbox نیست |

---

## ۱۲. تأیید غیرفعال بودن Live

- `configs/research.json` → `live_trading.enabled: false` (بررسی شد)
- `shared/config.py` مقدار `true` را رد می‌کند (fail-closed)
- هیچ مسیر ارسال سفارش در `research_sandbox/` وجود ندارد
- **Live فعال نشده است.**

**باز:** تب «تور ماهیگیری» در PWA (داده‌ی ساختگی پیش‌فرض ۶۴۰۰۰) — تصمیم شما.

---

## ۱۳. محدودیت‌ها

۱. **داده UNVERIFIED است.** کندل‌ها از endpoint رسمی گرفته شده‌اند اما هنوز در برابر یک منبع مستقل تأیید نشده‌اند.
۲. **کارمزد عمومی VIP0:** حساب شما VIP نیست (تأیید شما). مقدار واقعی ممکن است با منطقه یا تخفیف فرق کند.
۳. **لغزش ۵ bps فرض است.** از order book اندازه‌گیری نشده.
۴. **funding در نتایج لحاظ نشده.** Bitunix را می‌شود با Termux گرفت. Bybit هنوز تأیید نشده.
۵. **تطابق برچسب و خروج:** یادگیری با افق ثابت ۴ کندل برچسب می‌زند، اما کیف‌پول با SL/TP خارج می‌شود. این ناهمخوانی روی نتیجه اثر دارد.
۶. **بازار نزولی در OOS:** میانگین بازده «همیشه LONG» در OOS منفی است. این یعنی OOS در بازار نزولی بوده است، و نتیجه‌ی مثبت در چنین بازاری ارزش بیشتری دارد.
۷. **مدل‌ها ساده‌اند:** رگرسیون لجستیک خطی با ۱۰ ویژگی. ظرفیت یادگیری پیچیده‌تر وجود ندارد.
۸. **liquidation مدل نشده.** در اهرم ۵ با SL ۱٫۵ ATR، احتمال تماس با liquidation کم است، اما صفر نیست.
۹. **نتیجه تضمین سود نیست.**

---

## ۱۴. وضعیت commit و push

- **شاخه:** `arena/87350144-trade-ai`، push شده. working tree تمیز است.
- **آخرین commit:** `a87a41e`.
- **push زودهنگام:** `research_sandbox` در `3dd4529` قبل از تأیید Phase 0 push شد. این کد اکنون **تأیید می‌شود** و حفظ می‌شود، طبق تصمیم شما.
- **حذف `net_fishing_engine`:** در `76cf0c0` کامیت شده. قبل از حذف بررسی شد که هیچ ماژول Python یا CI وابسته‌ای نبود. تست‌ها بعد از حذف پاس می‌شوند.

---

## نتیجه‌ی مدل‌ها (Phase 0 — برای تصمیم بعدی)

**اصلاح مهم نسبت به خلاصه‌ی قبلی:** مغز ۱ یادگیری‌شده در OOS میانگین خالص **−۰٫۲۲٪** هر معامله دارد، که **کمی بهتر** از baseline «همیشه LONG» (−۰٫۲۸٪) است. مغز ۲ یادگیری‌شده **−۰٫۳۹٪** دارد که **بدتر** از baseline (−۰٫۲۹٪) است.

| مغز | کیف‌پول کل | OOS کیف‌پول | PF | برد | میانگین OOS هر معامله | baseline همیشه LONG (OOS) |
|---|---|---|---|---|---|---|
| ۱ یادگیری‌شده | −۹٫۳٪ | −۲٫۲٪ | ۰٫۷۷ | ۴۸٫۳٪ | −۰٫۲۲٪ | −۰٫۲۸٪ |
| ۲ یادگیری‌شده | −۵٫۹٪ | −۲٫۸٪ | ۰٫۷۷ | ۴۸٫۱٪ | −۰٫۳۹٪ | −۰٫۲۹٪ |
| ۱ قانون MACD ثابت | −۸۵٫۴٪ | −۸٫۱٪ | ۰٫۵۶ | ۳۶٫۱٪ | — | — |
| ۲ قانون MACD ثابت | −۸۷٫۰٪ | −۷٫۹٪ | ۰٫۵۵ | ۳۵٫۴٪ | — | — |

**خلاصه برای تصمیم:**
- **هر دو مغز در OOS زیان‌ده‌اند.** هیچ‌کدام سودده نیستند.
- **مغز ۱ یادگیری‌شده کمی از baseline بهتر است** اما هنوز منفی است. مغز ۲ یادگیری‌شده از baseline بدتر است.
- **مدل‌ها آماده‌ی معامله‌ی واقعی نیستند.**
- **Phase بعدی باید مشخص شود:**
  - **(الف) کاهش زیان (محقق‌شده):** بهینه‌سازی حداقل‌سازی ضرر، فیلتر کردن معاملات بد، و کاهش کارمزد با حد (limit) به‌جای market. قابل اندازه‌گیری با داده‌ی موجود.
  - **(ب) سوددهی (محقق‌نشده):** نیاز به فرضیه‌ی جدید، داده‌ی بیشتر (funding، order book)، و مدل پیچیده‌تر. نتیجه‌ی آن نامشخص است.

**نتیجه‌ی funding:** اعمال نشد. دلیل: endpoint Bitunix پاسخ واقعی داد، اما صفحه‌بندی کامل تاریخچه از sandbox ممکن نیست. endpoint Bybit پاسخ نداد. `apply_funding` تا تصمیم بعدی `false` مانده است.

---

## تصمیم‌های معوق (نیاز به تأیید شما)

1. **تب «تور ماهیگیری» در PWA** با قیمت پیش‌فرض ۶۴۰۰۰ (داده‌ی ساختگی): حذف شود؟
2. **funding:** اجرای fetch روی Termux (توسعه‌ی `fetch_futures.py` برای funding) یا بعداً؟
3. **Phase بعدی:** (الف) کاهش زیان یا (ب) سوددهی؟
