# Futures Scalp Lab — آزمایشگاه سیگنال اسکالپ فیوچرز

نسخه: `2026-08-26.1` · فقط کتابخانهٔ استاندارد پایتون (بدون numpy/pandas) ·
اجرا روی هر PC و همین سندباکس.

> **اصل طلایی:** هیچ عددی «سود واقعی» نیست مگر روی دادهٔ واقعی و out-of-sample
> اجرا شده باشد. خروجی‌های synthetic فقط اعتبارسنجیِ **مکانیزم**‌اند و در گزارش‌ها
> صریحاً برچسب می‌خورند.

---

## ۱) چه می‌سازد؟

- **صدور سیگنال چندمدلی:** پنج خانوادهٔ مدل عمداً متنوع + یک خط پایهٔ تصادفی:
  `ema_cross` (روند)، `rsi_reversion` (بازگشت به میانگین)، `donchian_breakout`
  (مومنتوم)، `bb_squeeze` (نوسان)، `macd_flip` (روند) + `random_control` (کنترل).
- **ثبت کامل هر سیگنال** (`signals_*.jsonl`): run_id، seed، منبع داده، symbol/tf،
  کندل و ts، مدل + خانواده + نسخه، جهت، confidence، دلیل، قیمت ورود، کارمزد، افق،
  و **اسنپ‌شات کامل اندیکاتورها** (ema fast/slow، rsi، atr%، bb_pos/width،
  donchian، macd_hist، vol_z) + همهٔ پارامترها.
- **پیامد هر سیگنال** (`outcomes_*.jsonl`): بازده ناخالص/خالص (پس از کارمزد)،
  hit، MAE/MFE روی مسیر افق.
- **اعتبارسنجی و رتبه‌بندی روش‌ها** (`report_*.json/md`): معیارهای هر مدل، روش‌های
  «توافق k از M» (`consensus_k2..k5`)، کالیبراسیون confidence↔hit، و CI95.

## ۲) اجرا

```bash
cd apps/futures-scalp-lab

# خودآزمایی (علی‌بودن + سلامت کنترل)
python3 -m scalplab selftest

# اجرای مصنوعی چند seed (اعتبارسنجی مکانیزم)
python3 -m scalplab --data synthetic --seeds 42 123 777 --candles 2500 \
    --horizon 8 --fee-bps 4 --run-id demo-syn-1

# بازپخش دادهٔ واقعی (CSV با ستون‌های ts,open,high,low,close,volume)
python3 -m scalplab --data csv --csv data/btc_1m.csv --horizon 8 --run-id btc-replay-1

# زنده (فقط روی PC با اینترنت)
python3 -m scalplab --data binance --symbol BTCUSDT --tf 1m --candles 1000
```

همهٔ پارامترها از CLI/`--config config.json`: `--data --symbol --tf --candles
--seeds --horizon --fee-bps --cooldown --agree-min --out --run-id`.

### Adaptive Hunter (اختیاری؛ فقط امتیازدهی)

```bash
python3 -m scalplab --data synthetic --seed 42 --candles 2500 \
  --horizon 8 --fee-bps 4 --adaptive-hunter --run-id hunter-demo
```

Hunter با وزن‌های آغازین برابر، رأی مدل‌های پایه را امتیازدهی می‌کند. وزن یک مدل
فقط وقتی به‌روزرسانی می‌شود که افق کاملِ پیش‌بینی آن مدل سپری شده باشد؛ بازده
خالصِ شامل کارمزد ورود و خروج مبنای به‌روزرسانی است. در هر کندل ابتدا پیامدهای
رسیده پردازش و سپس سیگنال جدید امتیازدهی می‌شود. گزارش JSON/Markdown زمان
سیگنال، زمان outcome، وزن قبل/بعد و مقایسهٔ expectancy خالص Hunter با بهترین
مدل پایه و `random_control` را درج می‌کند. پایه و random_control بدون تغییر
اجرا می‌شوند؛ Hunter به‌صورت پیش‌فرض خاموش است. این ویژگی فقط در replay/lab
سیگنال می‌سازد و هیچ مسیر سفارش/اجرای واقعی اضافه نمی‌کند.

آستانهٔ هم‌جهتی قابل تنظیم است (۰ تا ۱): `--hunter-min-score 0.55`. آزمون
`selftest` تأخیر یادگیری تا رسیدن outcome، برابری خروجی پایه و کنترل در حالت
روشن/خاموش و علیت اندیکاتورها را بررسی می‌کند.

## ۳) تضمین علمی (walk-forward)

- اسنپ‌شات t فقط از دادهٔ `<= t` ساخته می‌شود؛ خودآزمایی «causality» این را با
  مقایسهٔ prefix تأیید می‌کند (PASS).
- پیامد فقط از کندل‌های `> t` محاسبه می‌شود.
- `random_control` همیشه اجرا می‌شود؛ هر روشی که از کنترل بهتر نباشد، بی‌ارزش است.
- کارمزد هر دو طرف (`fee-bps`) در بازده خالص لحاظ می‌شود — درس مهم: روی دادهٔ
  پرنوسانِ کم‌دامنه، کارمزد بیشترِ edge را می‌بلعد.

## ۴) خواندن خروجی نمونهٔ synthetic (demo-syn-1)

روی دادهٔ مصنوعیِ رنج/پرنوسان، **هیچ روشی پس از کارمزد سود مثبت ندارد** — دقیقاً
انتظار علمی. اما «توافق» واقعاً hit-rate را بالا می‌برد:
`consensus_k3` با hit_net≈0.40 و خالص ‎-4.4bps بهتر از تک‌مدل‌ها (≈0.34) و بهتر
از کنترل در خالص است. یعنی: **توافق بین خانواده‌های متنوع، معتبرترین روش
فیلتر سیگنال است** — ولی برای سود واقعی، دادهٔ واقعی و بهینه‌سازی کارمزد لازم است.

## ۵) اتصال به داشبورد

صفحهٔ `/scalp-lab` در `apps/dsa-command-dashboard` آخرین `report_*.json` را از
`../futures-scalp-lab/results` می‌خواند (API: `/api/scalp/status`) و جدول
رتبه‌بندی + کالیبراسیون را با برچسب منبع داده نشان می‌دهد.

## ۶) حالت خودکار (AUTO) — فقط PAPER

```bash
# پیش‌فرض محدود (۳۰۰ کندل) و بی‌خطر:
python3 -m scalplab auto --data synthetic --seed 7 --run-id auto-1

# روی PC با دادهٔ زنده (هر ۵ ثانیه یک کندل بسته):
python3 -m scalplab auto --data binance --symbol BTCUSDT --tf 1m --interval 5

# --live عمداً خطا می‌دهد؛ LIVE پیاده‌سازی نشده است.
```

ایمنی:
- AUTO فقط سیگنال **ثبت و ارزیابی کاغذی** می‌کند؛ هیچ سفارشی نمی‌گذارد.
- پیش‌فرض `--max-ticks` محدود است؛ kill با Ctrl-C؛ هیچ daemon پنهانی نیست.
- `--forever` برای اجرای بلندمدت دستی (همان چیزی که bat ها استفاده می‌کنند).
- تا وقتی روی دادهٔ واقعی و out-of-sample برتری آماریِ پایدار (در برابر
  random_control و پس از کارمزد) ثابت نشده، LIVE توصیه/پیاده‌سازی نمی‌شود.

### راه‌اندازی روی ویندوز (بدون تایپ دستور)
| فایل | کار |
|---|---|
| `start-auto.bat` | دابل‌کلیک → AUTO با دادهٔ زندهٔ Binance (فقط خواندنی/PAPER)، `--forever` |
| `start-auto-offline.bat` | تست آفلاین با دادهٔ مصنوعی (۵۰۰ کندل) |
| `enable-autostart.bat` | افزودن میان‌بر به Startup ویندوز → با لاگین خودکار بالا می‌آید |
| `disable-autostart.bat` | حذف autostart |

برای تغییر نماد/تایم‌فریم، خط `--symbol`/`--tf` داخل `start-auto.bat` را ویرایش کن.
autostart فقط همان AUTOِ PAPER را بالا می‌آورد؛ LIVE هرگز فعال نمی‌شود.

## ۶٫۵) موتور مدیریت ریسک (PAPER TRADE) — پیاده‌سازی شرط‌های تو

فعال‌سازی فقط با `--trade` (پیش‌فرض خاموش). هر رویداد (open/close/reject/halt)
با تمام جزئیات در `trades_*.jsonl` ثبت می‌شود.

| شرط تو | پیاده‌سازی | پرچم |
|---|---|---|
| فعال‌سازی فقط با ارادهٔ من | پیش‌فرض خاموش | `--trade` |
| حجم و ضریب قابل تنظیم | size / leverage | `--size` `--leverage` |
| همزمان ۴ معامله | سقف پوزیشن | `--max-concurrent 4` |
| ۲ ضرر → بستن کل + توقف | circuit breaker | `--cb-losses 2` |
| سود/ضرر شناور (trailing) | stop اولیه + trailing | `--stop-pct` `--trail-pct` |

ویندوز: `start-trade.bat` (دادهٔ زنده، PAPER، موتور ریسک روشن).

**اتصال واقعی به صرافی (LIVE) عمداً در این ریپو نیست.** لایهٔ `live_adapter`
جداست و فقط روی PC تو با کلیدهای API داخل یک فایل لوکال (هرگز در git/چت) ساخته
می‌شود، آن‌هم بعد از عبور از دروازهٔ اعتبارسنجی. تا آن موقع همه‌چیز PAPER است.

## ۶٫۶) اجرای خودکار در WSL / لینوکس (به‌جای bat)

`.bat` فقط مال ویندوزه؛ توی WSL از `wsl-auto.sh` استفاده کن که **خودش دانلود/
آپدیت و اجرا می‌کند**:

```bash
# بار اول (کلون + اجرا؛ اگر private بود یک‌بار اعتبار GitHub می‌خواهد):
bash wsl-auto.sh

# دفعات بعد (آپدیت خودکار + اجرا):
bash wsl-auto.sh

# بدون دانلود، از نسخهٔ موجود (مثلاً پوشهٔ ویندوز):
bash wsl-auto.sh /mnt/c/.../Main_Arena_conn
```

اگر ریپو private است و کلون سخت بود، ساده‌ترین راه اجرای مستقیم از پوشهٔ
ويندوز در WSL است:
```bash
cd /mnt/c/<مسیر>/Main_Arena_conn/apps/futures-scalp-lab
python3 -m scalplab auto --data binance --symbol BTCUSDT --tf 1m --interval 5 \
    --forever --trade --size 100 --leverage 3 --max-concurrent 4 --cb-losses 2
```

## ۶٫۷) استاپ سازگار با تایم‌فریم + سویپ چند تایم‌فریم

- **استاپ/trailing پیش‌فرض ATR‑ای است** (`adaptive=True`): stop = ATR% × `stop_atr_mult`،
  trail = ATR% × `trail_atr_mult`. پس با عوض شدن تایم‌فریم، استاپ با نوسان همان
  تایم‌فریم مقیاس می‌شود (درصد ثابت اشتباه است). برای درصد ثابت: `--no-adaptive`.
- **سویپ** برای پیدا کردن بهترین سناریو (tf × horizon × روش):
```bash
python3 -m scalplab sweep --data synthetic --candles 2000 --tfs 1,5,15 --horizons 4,8,16
# روی VPS با دادهٔ واقعی:
python3 -m scalplab sweep --data binance --tfs 1,5,15 --horizons 4,8,16
```
خروجی `sweep_*.json` + جدول رتبه‌بندی خالصِ پس از کارمزد.

## ۶٫۸) نصب یک‌خطی روی VPS
```bash
bash deploy/install-vps.sh
```
خودش کلون/آپدیت + systemd + اجرا می‌کند. مدل همکاری: من کد می‌زنم اینجا →
تو روی VPS `git pull` + `systemctl restart scalplab`.

## ۶٫۹) تاریخچهٔ Bybit و ارزیابی Out-of-Sample آنلاین

API عمومی V5 فقط خواندنی است و API Key نمی‌خواهد؛ صفحات تا ۱۰۰۰ کندل با
timeout ده‌ثانیه‌ای گرفته می‌شوند. نمونهٔ دانلود ۵۰۰۰ کندل ۱۵دقیقه‌ای:

```bash
python3 -m scalplab fetch_bybit --symbol BTCUSDT --tf 15m --candles 5000
```

CSV در `data/btcusdt_15m_bybit.csv` ذخیره می‌شود. ۷۰٪ نخست warm-up است؛ در
۳۰٪ پایانی ابتدا سیگنال با وزن‌های فعلی صادر می‌شود و سپس برچسب‌های Triple
Barrier بالغ‌شده می‌توانند وزن‌ها را آنلاین به‌روزرسانی کنند:

```bash
python3 -m scalplab oos --source bybit --symbol BTCUSDT --tf 15m \\
    --candles 5000 --train-ratio 0.70 --horizon 12 --fee-bps 4
```

برای یک CSV موجود: `--source csv --csv data/btcusdt_15m_bybit.csv`.
مدل Adaptive ML سه مجموعه‌وزن مستقل (`bull` / `bear` / `range`) دارد؛ رژیم
هر کندل با تشخیص‌گر علی `regimes.py` تعیین می‌شود و برچسب تأخیری فقط همان
مجموعه را آموزش می‌دهد. ویژگی‌های روند شامل فاصلهٔ نرمال‌شده از میانگین‌های
۲۴ و ۹۶ کندلی و نسبت ATR کوتاه/بلند است؛ پنج فیچر رأی کلاسیک حذف شده‌اند.
پیش‌فرض نرخ یادگیری ۰٫۰۱۵ است و پیش از هر آپدیت، وزن‌های رژیم ۰٫۹۹۲ برابر
می‌شوند. در bull فقط Long و در bear فقط Short مجاز است؛ در range مدل همچنان
یاد می‌گیرد ولی سیگنال معاملاتی نمی‌دهد. برچسب آنلاین Triple Barrier از دو
مانع متقارن ۱٫۲×ATR استفاده می‌کند و برچسب مثبت فقط وقتی پذیرفته می‌شود که
حرکت هدف هزینهٔ رفت‌وبرگشت را پوشش دهد.

خروجی شامل جدول فقط-test، معیارهای Adaptive ML برحسب رژیم، بازه‌های زمانی،
اجرای OOS برای هر مدل یک پوزیشن کاغذی را مدیریت می‌کند: SL اولیه ۱٫۵ ATR،
انتقال استاپ به سربه‌سر پس از ۱ ATR، trailing پس از ۱٫۵ ATR با فاصلهٔ ۰٫۸ ATR،
خروج روی سیگنال معکوس و سقف نگهداری ۱۲ کندل. گزارش `results/oos_*.json` جزئیات
خروج‌ها را دارد؛ وزن نهایی پس از walk-forward در `ml_weights.json` ذخیره می‌شود.

### Baseline جفت‌ارزی ETH/BTC (بدون ML)

```bash
python3 -m scalplab pairs \\
    --eth-csv data/ethusdt_1h_bybit.csv \\
    --btc-csv data/btcusdt_1h_bybit.csv \\
    --window 168 --warmup-ratio 0.30
```

سیگنال close هر کندل فقط از ۱۶۸ کندل قبلی برای beta و مرجع z-score استفاده
می‌کند و هر دو leg در open کندل بعدی پر می‌شوند. خروجی هزینهٔ round-trip را
با ۱۰ و ۱۶ bps گزارش می‌کند؛ Random Control زمان و جهت ورود را با همان تعداد
معامله و ۲۰ seed تصادفی می‌کند. یک کنترل مکمل هم جهت را روی زمان‌های ورود
Baseline shuffle می‌کند تا اثر جهت از زمان ورود جدا شود. گزارش JSON در `results/` ذخیره می‌شود.

## ۷) مسیر بعدی (روی PC تو)

1. اجرای `--data binance` یا CSV واقعی برای out-of-sample.
2. افزودن مدل خارجی (Ollama/LLM sentiment) به registry به‌عنوان یک خانوادهٔ دیگر.
3. meta-learner کوچک: ورودی = اسنپ‌شات ثبت‌شده، خروجی = احتمال hit (از jsonlها).

## هستهٔ Command Center (فاز ۱)

اجرای موتور محلی (منبع بازار عمومی Hyperliquid، دیتابیس SQLite/WAL و API روی پورت 8788):

```bash
python3 -m scalplab live --symbol BTCUSDT --coin BTC
```

APIهای `GET /api/status`، `GET /api/chart_data?symbol=BTCUSDT&limit=300`، `GET /api/signals` و `POST /api/manual_order`, `/api/close_position`, `/api/close_all`, `/api/symbol`, `/api/timeframe`, `/api/auto_trade` در دسترس‌اند. تایم‌فریم پیش‌فرض `15m` است؛ مقدار انتخاب‌شده در SQLite ماندگار می‌شود و از انتخاب‌گر داشبورد (`1m/5m/15m/1h/4h`) قابل تغییر است. برای تغییر زنده باید پوزیشن بازی بسته باشد. پنل دستی PAPER از BTCUSDT/ETHUSDT/SOLUSDT و اهرم ۱ تا ۵۰ پشتیبانی می‌کند؛ تعویض نماد تا زمانی که پوزیشن بازی وجود داشته باشد رد می‌شود. `size_usdt` مارجین است و ارزش اسمی برابر `size_usdt × leverage` است. دیتابیس پیش‌فرض `data/command_center.db` است.

**LIVE عمداً fail-closed است:** ثابت `LIVE_TRADING_UNLOCKED` پیش‌فرض `False` است و هیچ مسیری برای ارسال سفارش واقعی به‌صورت پیش‌فرض پیکربندی نشده. قفل کد، متغیر صریح `SCALPLAB_LIVE_TRADING_UNLOCKED=1`، کلیدهای محلی و یک آداپتور اختصاصیِ ممیزی‌شده لازم‌اند؛ در نسخهٔ فعلی درخواست LIVE رد می‌شود و سفارشی به صرافی ارسال نمی‌شود. پیش از فعال‌سازی LIVE باید آداپتور امضاشده و Kill-Switch روزانهٔ متناسب با صرافی اضافه و جداگانه بازبینی شود.

### اجرای هم‌زمان موتور و داشبورد

روی Termux، پس از نصب Python و Node.js، هر دو سرویس را با لانچر ریپو اجرا کن:

```bash
bash my_project/apps/futures-scalp-lab/start-command-center.sh start
```

لانچر برای اجرای `live` تایم‌فریم را هاردکد نمی‌کند؛ تنظیم ذخیره‌شده در SQLite، و در اولین اجرا مقدار پیش‌فرض `15m` از `config.py` خوانده می‌شود. برای توقف/وضعیت از `stop` و `status` استفاده کن. روی PC می‌توانی موتور و PWA را مثل دستورهای زیر در دو ترمینال اجرا کنی:

```bash
cd my_project/apps/futures-scalp-lab && python3 -m scalplab live --symbol BTCUSDT --coin BTC
cd my_project/apps/futures-pwa && npm run dev
```

سپس `http://localhost:8787` را باز و تب **Command Center / Forensics** را انتخاب کن؛ API موتور روی `http://127.0.0.1:8788` است. اگر PWA و موتور روی دو دستگاه جدا اجرا شوند، آدرس loopback مناسب نیست؛ در این پیاده‌سازی اتصال عمداً local-only است.

## کاوشگر الگوها و بهینه‌ساز پژوهشی

در تب **Pattern Miner**، معاملات بسته‌شدهٔ SQLite با فورنزیک سیگنال و وضعیت بازارِ هم‌زمان گروه‌بندی می‌شوند: رژیم، عدم‌تعادل دفتر سفارش، funding، محدودهٔ RSI و نوسان. نرخ برد و میانگین bps از PnL واقعی ثبت‌شده پس از کارمزد محاسبه می‌شود؛ مقایسهٔ تایم‌فریم و AUTO/MANUAL و محدوده‌های پیشنهادی TP/SL بر مبنای ATR نیز نمایش داده می‌شود. پیشنهادها ریسک را خودکار تغییر نمی‌دهند.

`GET /api/patterns` تحلیل ذخیره‌شده را می‌دهد و `POST /api/patterns/run` آن را دوباره محاسبه می‌کند. در صورت کمبود معاملهٔ بسته، مسیر یک CSV کندل را در بدنهٔ درخواست run به شکل `{"csv_path":"/path/on/device/history.csv"}` ارسال کن. CSV فاقد اجرای واقعی و دفتر سفارش است؛ بنابراین خروجی آن به‌عنوان پروکسی بازده آینده مشخص می‌شود و قابل اعمال به فیلتر نیست. `POST /api/patterns/filter` با `{"enabled":true}` تله‌های SQLite دارای نمونهٔ کافی را فقط برای سیگنال‌های خودکار تازهٔ Adaptive ML مسدود می‌کند؛ سفارش دستی PAPER و پوزیشن‌های موجود را تغییر نمی‌دهد. تحلیل‌گر فقط از کتابخانهٔ استاندارد Python استفاده می‌کند و API همچنان loopback-only است.
