# Futures Scalp Lab — Bybit Live / Paper First

این نسخه برای **Bybit V5 public market data** ساخته شده است:

- حالت پیش‌فرض: `BYBIT LIVE`
- endpointهای بازار: `v5/market/tickers` و `v5/market/kline` با `category=linear`
- کندل در حال تشکیل به‌صورت پیش‌فرض از امتیازدهی حذف می‌شود تا validation روی کندل بسته‌شده انجام شود.
- در خطای شبکه/محدودیت منطقه‌ای، قیمت قدیمی یا مصنوعی جایگزین نمی‌شود؛ نماد `DATA ERROR` نشان می‌دهد و سفارش Paper جدید ساخته نمی‌شود.
- `Mock Local` و `Mock Server` فقط با انتخاب صریح در Settings برای تست UI هستند.

## اجرا

```bash
npm start
# http://localhost:8787
```

پروکسی سرور فقط درخواست عمومی بازار Bybit را forward می‌کند و هیچ API Secretی لازم ندارد. اگر دامنه پیش‌فرض در شبکه/منطقه مجاز نیست، از دامنه رسمی مجاز برای حساب خودت استفاده کن:

```bash
BYBIT_API_URL=https://api.bytick.com npm start
```

## Paper Trading

Paper به‌صورت پیش‌فرض فعال است و این موارد را ثبت می‌کند:

- fee ورود و fee خروج به‌صورت جداگانه
- round-trip fee تخمینی روی کارت سیگنال
- اسلیپیج ورودی
- gross PnL و net PnL بعد از هر دو fee
- win-rate فقط بر مبنای معاملات بسته‌شده و Net PnL
- Profit Factor، Expectancy، Max Drawdown و میانگین زمان نگهداری
- stop loss، take profit، حداکثر زمان نگهداری و daily loss limit

Fee پیش‌فرض قابل تغییر است؛ مقدار واقعی Taker fee حساب/سطح VIP خودت را در Settings وارد کن. Funding، latency و تفاوت اجرای Backend هنوز در این آزمایشگاه مدل نشده‌اند.

## Adaptive Hunter (اختیاری)

گزینهٔ «Adaptive Hunter» در Settings به‌صورت پیش‌فرض خاموش است و فقط در حالت
`consensus` یک فیلتر امتیازدهی Paper است؛ با رأی دست‌کم دو خبره و هم‌جهتی با
سیگنال پایه، امتیاز نهایی تعدیل می‌شود. وزن خبره‌ها فقط در زمان بسته‌شدن معاملهٔ
Paper و پس از محاسبهٔ PnL خالص شامل هر دو کارمزد به‌روزرسانی می‌شود؛ تا آن زمان
سیگنال/پوزیشن وزن‌ها را تغییر نمی‌دهد. وزن‌ها و audit به‌روزرسانی‌ها در state
محلی Paper ذخیره می‌شوند. گزارش PWA تعداد و Net PnL معاملات بسته‌شدهٔ Base و
Hunter را جداگانه و تعداد به‌روزرسانی وزن‌ها را نشان می‌دهد؛ مقایسهٔ گذشته
تضمین عملکرد نیست و نتایج دو گروه ممکن است در دوره‌های زمانی متفاوت ثبت شده
باشند. Hunter فقط روی Paper اعمال می‌شود؛ مسیر Real موجود در صورت فعال‌سازی
صریح همچنان سیگنال پایه را می‌گیرد. این لایه هیچ سفارشی به صرافی ارسال
نمی‌کند و مسیر سفارش واقعی جدیدی اضافه نشده است.

## مدیریت فایل‌های گوشی و APK اندروید

تب «فایل‌های گوشی و Termux» در مرورگر دو پنل دارد: Termux Home و حافظهٔ
مشترک/Downloads که Android به Termux اجازه داده است ببیند. پوشه با لمس کوتاه
باز می‌شود؛ پوشه را برای انتخاب ۵۲۰ میلی‌ثانیه نگه‌دار. فایل با لمس انتخاب
می‌شود و انتخاب چندتایی ممکن است. کپی/انتقال به پوشهٔ باز پنل مقابل انجام
می‌شود؛ مقصد همنام بازنویسی نمی‌شود.

برای APK مستقل، پروژهٔ Capacitor Android از انتخاب‌گر امن Android استفاده
می‌کند: برای هر پنل پوشه‌ای را انتخاب کن و دسترسی پایدار فقط به همان پوشه‌ها
داده می‌شود. این APK به Termux احتیاج ندارد، اما به‌دلیل sandbox اندروید قادر
به دیدن Home خصوصی Termux یا فایل‌های اپ‌های دیگر نیست. فایل‌های Android/data
و برخی مسیرهای سیستمی نیز توسط Android محدودند. کپی/انتقال فایل و پوشه در چارچوب
مجوز SAF انجام می‌شود.

### ساخت APK آزمایشی

در `my_project/apps/futures-pwa`:

```bash
npm ci
npm run android:apk
```

APK آزمایشی در `android/app/build/outputs/apk/debug/app-debug.apk` ساخته می‌شود.
همچنین workflow با نام **Android APK** برای PR/push اجرا می‌شود و APK را به‌صورت
Artifact قابل دانلود (۱۴ روز) می‌گذارد. این Debug APK برای نصب مستقیم و تست است؛
برای انتشار عمومی باید APK Release را با کلید امضای اختصاصی امضا کرد. APK قیمت
بازار را مستقیماً از Bybit عمومی می‌خواند؛ دسترسی اینترنت و CORS/شبکهٔ منطقه‌ای
موردنیاز است. قابلیت Real در این برنامه همچنان OFF پیش‌فرض دارد.

## Real Trading

- `Real` همیشه با `OFF` شروع می‌شود.
- فعال‌سازی به عبارت `I ACCEPT RISK` نیاز دارد.
- داده Mock اجازه ارسال واقعی ندارد.
- مقصد payload از Settings قابل انتخاب است: `lbank-futures` یا `bitunix-futures`.
- مسیر داخلی `/api/lbank/order` فقط `DRY_RUN_ONLY` است.
- برای سفارش واقعی باید `realWebhookUrl` را به Backend امن خودت بدهی؛ API Key/Secret و منطق امضای LBank/Bitunix باید فقط روی Backend بماند و Withdraw خاموش باشد.
- PWA مستقیماً به کیف پول یا API Secret وصل نمی‌شود؛ Backend امن تو محل اتصال به حساب خودت است.

در داشبورد، جدول `ورودی دیتای بازار` منبع، قیمت Ticker، زمان آخرین کندل بسته، تعداد کندل و سن داده را نشان می‌دهد؛ نمودار هم با انتخاب نماد تغییر می‌کند و JSON ورودی Parse‌شده را نمایش می‌دهد.

سه پروفایل ریسک `low / medium / high` برای مقایسه نتیجه‌ها وجود دارد. هر معامله با پروفایل خودش tag می‌شود و گزارش روی پروفایل انتخابی فیلتر می‌شود؛ بنابراین می‌توانی Low را چند روز، سپس Medium و High را جداگانه مقایسه کنی. گزارش Paper شامل Win-rate، Net PnL، Fees، Profit Factor، Expectancy و Max Drawdown است.

کلاس‌های اصلی در `src/js` ماژولار و مستقل هستند: `MarketClient`، `MomentumScalpStrategy`، `PaperBroker`، `PerformanceReport`، `PriceChart`، `RealBroker`، `SettingsStore` و `DashboardView`.

## اتصال Command Center محلی (موتور Python روی پورت 8788)

برای اجرای داشبورد فورنزیک/چارت، ابتدا موتور را در یک ترمینال جداگانه روشن کن:

```bash
cd ../futures-scalp-lab
python3 -m scalplab live --symbol BTCUSDT --coin BTC
```

سپس در ترمینال دوم PWA را اجرا کن:

```bash
cd ../futures-pwa
npm ci       # فقط بار اول
npm run dev  # http://localhost:8787
```

در PWA تب **Command Center / Forensics** را باز کن. نشانی پیش‌فرض API برابر `http://127.0.0.1:8788` است؛ اگر لازم بود آن را در نوار بالای صفحه وارد و «اتصال» را بزن. این صفحه heartbeat را هر ۲ ثانیه می‌خواند و پنل تاریخچه/چارت را هنگام بازبودن تب تازه می‌کند. پنل سفارش دستی نمادهای BTCUSDT/ETHUSDT/SOLUSDT، BUY/LONG و SELL/SHORT، اهرم ۱ تا ۵۰ و پیش‌نمایش قیمت TP/SL را دارد. تعویض نماد در موتور وقتی پوزیشن باز هست رد می‌شود. LIVE در موتور Python به‌صورت fail-closed قفل است.

APIهای اصلی Command Center: `GET /api/status`, `GET /api/chart_data`, `GET /api/signals`; کنترل‌ها `POST /api/symbol`, `/api/timeframe`, `/api/auto_trade`, `/api/manual_order`, `/api/close_position` و `/api/close_all` هستند. تایم‌فریم پیش‌فرض `15m` است و انتخاب `1m/5m/15m/1h/4h` از داشبورد در تنظیمات SQLite ماندگار می‌شود؛ تغییر آن هنگام وجود پوزیشن باز رد می‌شود. `size_usdt` مارجین است و ارزش اسمی از ضرب آن در leverage به‌دست می‌آید.

## Pattern Miner & Auto-Optimizer

The **Pattern Miner** tab mines closed SQLite positions joined to their signal forensics and as-of market context. It groups regime, order-book imbalance, funding, RSI, and volatility buckets; reports fee-net win rate, mean net bps, and profit factor, plus timeframe/source comparisons and ATR-based TP/SL research ranges. It does not change risk parameters automatically.

- `GET /api/patterns` returns the cached analysis; `POST /api/patterns/run` recomputes it.
- To analyze an OHLC CSV when there are too few closed trades, send `{"csv_path":"/path/on/the-engine/history.csv"}` to `/api/patterns/run`. Since candle CSVs have no fills or order-book context, that fallback is labeled a causal forward-return proxy and cannot be applied as an automatic filter.
- `POST /api/patterns/filter` with `{"enabled":true}` persists sufficiently sampled losing SQLite buckets. The filter only suppresses new AUTO signals from the live `AdaptiveMlModel`; it does not affect manual PAPER orders, existing positions, or LIVE (which remains locked).

All endpoints remain restricted to loopback/localhost, and the miner uses only Python's standard library.
