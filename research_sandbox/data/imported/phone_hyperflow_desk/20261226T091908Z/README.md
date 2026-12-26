# HyperFlow Desk

اتاق فرمان محلی برای رصد میکروساختار بازارهای دائمی Hyperliquid و مدیریت معاملات PAPER؛ مسیر خصوصی LIVE برای Bitunix Futures فقط در نصب جداگانه و پس از گاردهای صریح فعال می‌شود. داده‌های بازار PAPER/LIVE، معاملات، SQLite و audit در فایل‌های جدا نگه‌داری می‌شوند. هسته Python فقط از کتابخانه استاندارد استفاده می‌کند؛ رابط وب TradingView Lightweight Charts را به‌صورت فایل محلی دارد، بنابراین نصب `pip`، `numpy`، Node.js/`npm`، build step یا CDN لازم نیست.

> **هشدار مهم LIVE:** نصب LIVE جداگانه، `HYPERFLOW_LIVE_UNLOCKED=true`، اعتبارنامه‌های Bitunix و Arm لازم‌اند. کلید LIVE AUTO به‌طور پیش‌فرض و پس از هر restart خاموش است؛ فقط پس از حداقل ۳۰ نمونهٔ بالغ، تست موجودی، reconciliation، Arm و تأیید تایپی `ENABLE LIVE AUTO` در تب اتوترید روشن می‌شود. با روشن‌کردن آن، سیگنال واجدشرایط می‌تواند بدون تأیید جداگانه یک سفارش MARKET واقعی بفرستد. مارجین/اهرم/زیان روزانه/تعداد پوزیشن سقف دارند اما سود یا زیان را تضمین نمی‌کنند؛ لغزش، gap و خطای صرافی ممکن است رخ دهد. داشبورد احراز هویت ندارد؛ آن را در اینترنت یا شبکهٔ نامطمئن منتشر نکنید.
>
> **LBank:** فقط قیمت عمومی/read-only؛ تست موجودی خصوصی و همهٔ سفارش‌ها غیرفعال‌اند. **Bitunix Futures تنها venue مجاز LIVE** برای قیمت اجرا، موجودی و سفارش است.

## اجرا

Python 3.10 یا جدیدتر لازم است. از پوشه ریشه مخزن:

```sh
cd hyperflow-desk && python3 -m core.server
```

به‌طور پیش‌فرض برنامه در حالت PAPER اجرا می‌شود؛ داشبورد محلی `http://127.0.0.1:8080` است. PAPER برای دسترسی پیش‌نمایش/شبکهٔ محلی روی `0.0.0.0` گوش می‌دهد. چون سرور داخلی احراز هویت ندارد، نصب LIVE به‌صورت پیش‌فرض فقط روی `127.0.0.1` bind می‌شود، درخواست‌های تغییردهنده را به Origin/Host هم‌مبدأ loopback محدود می‌کند و اگر `HYPERFLOW_HOST` را به میزبان دیگری تغییر دهید، راه‌اندازی را رد می‌کند. برای پورت دیگر:

```sh
cd hyperflow-desk && PORT=8090 python3 -m core.server
```

در Termux در صورت نبود Python: `pkg install python`؛ سپس همان فرمان اجرا را وارد کنید. نصب وابستگی لازم نیست.

### BrainScope — داشبورد نظارتی مغزها (پورت 8081)

کنار داشبورد اصلی، داشبورد نظارتی-کنترلی «BrainScope» روی همان پروسه و اتصال بالا می‌آید: `http://localhost:8081` (قابل تغییر با `HYPERFLOW_OBSERVER_PORT`). شامل تفکیک عملکرد هر مغز، نمودارهای مقایسه‌ای، قیف سیگنال، اثر انگشت الگوها (جداسازی زیرالگوهای واگرا)، کالیبراسیون، snapshot لحظه کشف سیگنال، هشدارها و پنل کنترل (توقف/ادامه هر مغز). جزئیات: `analysis/hyperflow-desk-user-guide.md` بخش ۱۳.

### توقف کامل پروژه

برای توقف کامل سرور، polling بازار و مانیتور runtime، در همان ترمینال `Ctrl+C` بزنید یا در تنظیمات از «توقف کامل سرور و داشبورد» استفاده کنید. دکمهٔ داشبورد LIVE AUTO را خاموش می‌کند، سفارش LIVE جاری را تا پایان تطبیق drain می‌کند و اگر پوزیشن باز یا تطبیق نامطمئن وجود داشته باشد، تأیید جداگانه می‌خواهد؛ در صورت رد/نبود تأیید، سرور می‌ماند ولی LIVE AUTO خاموش است. برای شروع دوباره باید فرمان اجرا را از ترمینال وارد کنید. پس از قطع backend، صفحهٔ مرورگر یک banner واضح قطع اتصال نشان می‌دهد، کنترل‌ها را غیرفعال می‌کند و آخرین داده‌ها را stale می‌داند. توقف برنامه پوزیشن LIVE را نمی‌بندد و مانیتور محلی را متوقف می‌کند؛ TP/SL بومی Bitunix مسئولیتش را ادامه می‌دهد، پس پیش از خاموشی پوزیشن/حفاظت را در Bitunix بررسی کنید.

### محل داده‌ها و جداسازی نصب‌ها

- PAPER پیش‌فرض: `hyperflow-desk/data/hyperflow.sqlite3` و `hyperflow-desk/data/logs/hyperflow.jsonl`.
- LIVE پیش‌فرض: `hyperflow-desk/data/live/hyperflow.sqlite3` و `hyperflow-desk/data/live/logs/hyperflow.jsonl`.
- `HYPERFLOW_DB=/path/to/file.sqlite3` و `HYPERFLOW_AUDIT=/path/to/file.jsonl` مسیرها را تغییر می‌دهند؛ برای هر mode مسیرهای مستقل انتخاب کنید و هیچ‌وقت مسیر SQLite و JSONL را یکی نگذارید یا فایل یک mode را به mode دیگر ندهید.
- `HYPERFLOW_INSTANCE_MODE` فقط `PAPER` یا `LIVE` می‌پذیرد و پیش‌فرض آن `PAPER` است. دیتابیس و audit با sidecar به mode نصب bind می‌شوند. یک فایل bindشده به PAPER در LIVE باز نمی‌شود؛ دیتابیس/لاگ قدیمی و پرشدهٔ بدون marker نیز برای LIVE پذیرفته نمی‌شود. هیچ modeی را با تغییر نام فایل یا متغیر محیطی روی همان داده‌ها جابه‌جا نکنید.
- فایل‌های DB، audit و markerها در Git نادیده گرفته می‌شوند، اما روی دیسک باقی می‌مانند.

## راه‌اندازی امن LIVE Bitunix

LIVE به‌صورت پیش‌فرض قفل است. مراحل زیر فقط مسیر عملیاتی برنامه را توصیف می‌کنند؛ تست‌ها و تغییرات این شاخه هیچ سفارش واقعی یا درخواست خصوصی Bitunix ارسال نکرده‌اند.

1. یک نصب/دایرکتوری دادهٔ جدا برای LIVE راه‌اندازی کنید. از `HYPERFLOW_INSTANCE_MODE=LIVE` و مسیرهای LIVE مستقل استفاده کنید؛ از دیتابیس یا audit PAPER استفاده نکنید. برای شروع قفل‌شده می‌توانید اجرا کنید: `HYPERFLOW_INSTANCE_MODE=LIVE HYPERFLOW_LIVE_UNLOCKED=false python3 -m core.server` (کلیدها باید از محیط امن process برسند، نه از این فرمان).
2. کلیدهای Bitunix را فقط از secret manager یا محیط امن process به `BITUNIX_API_KEY` و `BITUNIX_API_SECRET` بدهید. آن‌ها را در Git، فایل تنظیمات، URL، داشبورد یا لاگ قرار ندهید. از مجوزهای حداقلی لازم استفاده کنید و مجوز برداشت وجه ندهید.
3. برای شروع، `HYPERFLOW_LIVE_UNLOCKED` را تنظیم نکنید یا روی `false` بگذارید. در تنظیمات داشبورد، `execution_venue=bitunix` و margin mode را انتخاب و ذخیره کنید. تغییر تنظیمات LIVE، نصب را disarm و نیاز به تطبیق/تست/arm دوباره ایجاد می‌کند.
4. فقط وقتی آمادهٔ مسیر LIVE هستید، process را متوقف و با `HYPERFLOW_INSTANCE_MODE=LIVE HYPERFLOW_LIVE_UNLOCKED=true python3 -m core.server` دوباره اجرا کنید؛ unlock به‌تنهایی سفارش نمی‌فرستد و نصب همچنان روی loopback می‌ماند. LIVE AUTO هنوز خاموش است و به Balance Test، Arm، حداقل نمونه‌های مدل و opt-in جدا نیاز دارد.
5. در داشبورد **تست موجودی فقط‌خواندنی** را اجرا کنید. این تست فقط balance را می‌خواند؛ leverage/margin را تغییر نمی‌دهد و سفارش، close یا TP/SL ایجاد نمی‌کند. نتیجه حداکثر ۱۲۰ ثانیه تازه محسوب می‌شود و باید position mode معتبر `ONE_WAY` یا `HEDGE` داشته باشد.
6. سپس **تطبیق و تسلیح LIVE دستی** را صریحاً انجام دهید. Arm سفارش باز نمی‌کند؛ پوزیشن‌های کامل Bitunix را با معاملات LIVE محلی، سفارش‌های معلق و شناسه/نماد/سمت/اندازه تطبیق می‌دهد و native TP/SL پوزیشن‌های موجود را می‌خواند یا همگام می‌کند. هر مورد ناشناخته/ناهمخوان، سفارش معلق، balance کهنه یا خطای API باید پیش از arm از سمت اپراتور حل شود.
7. برای ورود **دستی**، checkbox واقعی‌بودن سفارش و پنجرهٔ تأیید مرورگر لازم است. ورود فقط در Bitunix، با قیمت تازه، موجودی تازه، نبود سفارش معلق و reconciliation دوباره انجام می‌شود. Leverage و margin mode قبل از سفارش read-back می‌شوند؛ fill، جزئیات سفارش و position با هم تطبیق داده می‌شوند؛ پس از تأیید، معاملهٔ محلی ثبت و TP/SL بومی Bitunix تأیید می‌شود.
8. پس از ورود دستی موفق، arm مصرف می‌شود؛ برای ورود دستی بعدی دوباره Balance Test و Arm کنید. خروج دستی با همان `positionId` دقیق انجام می‌شود و ناپدیدشدن پوزیشن از پاسخ بعدی صرافی تأیید می‌شود.

### LIVE AUTO در تب اتوترید

LIVE AUTO برای سفارش واقعی است و برای هر معامله پنجرهٔ تأیید نمی‌پرسد؛ فعال‌کردنش opt-in واقعی اپراتور محسوب می‌شود.

1. ابتدا یک نصب LIVE مستقل و قفل‌شده راه بیندازید، کلیدهای Bitunix را فقط از محیط امن process بدهید، Venue را `bitunix` انتخاب کنید و تنظیمات ریسک را ذخیره کنید. اندازهٔ AUTO از margin/leverage/TP/SL همین تنظیمات استفاده می‌کند؛ margin حداکثر `min(settings, live_max_margin, 20 USDT)` و leverage حداکثر `min(floor(settings), live_max_leverage, 5x)` است.
2. Balance Test موفق و تازه، reconciliation و Arm دستی را کامل کنید. مدل باید حداقل ۳۰ نمونهٔ بالغ داشته باشد و فید بازار آنلاین/تازه باشد. این حداقل صرفاً یک گیت عملیاتی است و کیفیت یا سودآوری مدل را ثابت نمی‌کند.
3. در تب «اتوترید» اندازهٔ مؤثر سفارش و آمادگی را ببینید. دکمه را بزنید، هشدار را تأیید و دقیقاً `ENABLE LIVE AUTO` را تایپ کنید. سیگنال‌های همان FlowBrain و گاردهای PAPER استفاده می‌شوند، اما سفارش واجدشرایط در Bitunix به‌صورت MARKET واقعی اجرا می‌شود؛ در هر زمان می‌توانید کلید را خاموش کنید.
4. سقف hard سرور شامل حداکثر ۳ position باز LIVE، مارجین ۲۰ USDT، اهرم ۵× و زیان روزانه ۲۵ USDT است. stop loss تخمینی به‌همراه کارمزد پیش از ورود با بودجه روزانه سنجیده می‌شود. ناموجودشدن داده، Kill-Switch، تغییر تنظیمات، شروع سفارش دستی یا هر خطای/نتیجهٔ نامطمئن، AUTO را fail-closed خاموش می‌کند؛ نتیجهٔ نامطمئن هرگز خودکار retry نمی‌شود و ممکن است balance-test/reconciliation/arm دستی دوباره لازم شود.
5. LIVE AUTO پس از restart خاموش می‌ماند و تنظیمش در SQLite ذخیره نمی‌شود. خاموش‌کردن AUTO پوزیشن باز را نمی‌بندد؛ ریسک جاری را از پوزیشن و TP/SL بومی Bitunix بررسی کنید. هیچ‌کدام از سقف‌ها تضمین زیان نیستند.

**حدود سخت سمت سرور:** مارجین هر ورود حداکثر `20 USDT`، اهرم حداکثر `5x`، زیان روزانهٔ LIVE حداکثر `25 USDT` و پوزیشن‌های باز حداکثر ۳ عدد است؛ مقادیر قابل تنظیم را فقط می‌توان پایین‌تر برد. ریسک برنامه‌ریزی‌شدهٔ SL به‌همراه کارمزد تخمینی پیش از ورود با بودجهٔ زیان روزانه سنجیده می‌شود. شکاف قیمت، لغزش، اختلال صرافی یا اجرای SL بدتر از انتظار می‌تواند از برآورد عبور کند؛ هیچ سقفی تضمین زیان نیست.

اگر outcome سفارش یا close نامطمئن شود، برنامه خودکار retry نمی‌کند. latch تطبیق در SQLite پایدار می‌ماند، Arm و LIVE AUTO خاموش می‌شوند و مانیتور پس از restart فقط وضعیت را می‌خواند/تطبیق می‌دهد؛ تا بررسی دستی، تست موجودی تازه و Arm دوباره هیچ close یا entry خودکاری دوباره ارسال نمی‌شود. در چنین حالتی **دوباره Submit نکنید**؛ وضعیت Bitunix و پنل/audit را بررسی کنید.

## تست آفلاین

```sh
cd hyperflow-desk && python3 -m core.selftest
```

این تست هیچ درخواست شبکه‌ای به صرافی نمی‌زند. همهٔ پاسخ‌های Bitunix با opener درون‌حافظه‌ای یا double محلی شبیه‌سازی می‌شوند؛ سرور HTTP تست نیز فقط روی loopback و با fixtureهای پوشهٔ موقت کار می‌کند. هیچ سفارش واقعی یا درخواست private API برای تأیید این پیاده‌سازی ارسال نشده است. تست‌ها جداسازی mode، امضای request، mutation lock، LBank read-only، read-back اهرم/مارجین، سقف LIVE، balance-only، fill/protection/close mock و جلوگیری از retry بعد از restart را هم بررسی می‌کنند. fixtureهای مصنوعی پس از تست حذف می‌شوند و هرگز وارد دیتابیس اجرای اصلی نمی‌شوند.

## ساختار

- `core/hyperliquid_stream.py` — درخواست‌های POST عمومی به `https://api.hyperliquid.xyz/info` با timeout پانزده‌ثانیه‌ای، poll هم‌زمان watchlist و بازیابی با backoff؛ پرش قیمت بیش از ۱٫۵٪ در پنجرهٔ پنج‌ثانیه‌ای تا تأیید تیک دوم رد می‌شود. آخرین funding/OI سالم هر دارایی تا ۳۰ ثانیه فقط در حافظه cache می‌شود و پس از انقضا دادهٔ مشتقات مفقود fail-closed می‌ماند.
- `core/exchanges.py` — آداپتور استاندارد-library برای قیمت عمومی Bitunix و LBank؛ مسیر خصوصی Bitunix پشت unlock محیطی. balance/position/pending/configuration/order/fill/TP-SL/close؛ LBank هیچ مسیر خصوصی Futures ندارد.
- `core/db.py` — SQLite با WAL و ایندکس‌ها، حالت نصب bindشده، داده‌های بازار/سیگنال/معامله، تنظیمات، backup و P&amp;L روزانه.
- `core/flow_brain.py` — Online Logistic Regression خالص پایتون روی imbalance، فشار/ماندگاری دیوارهای تأییدشده (حداقل ۶ ثانیه)، funding و تغییر OI. افق پیش‌بینی و بلوغ هر نمونه ۳۰۰ ثانیه است؛ حرکت‌های تقریباً خنثی از آموزش کنار گذاشته می‌شوند. Bias در `[-0.35, +0.35]` clamp می‌شود و وزن‌ها با `weight_decay=0.9995` فرسوده می‌شوند.
- `core/trade_engine.py` — مدیریت PAPER و اعتبارسنجی/ثبت LIVE پس از تأیید exchange fill، position ID و native protection. در PAPER، SL حداکثر ۰٫۱۵٪ بدتر از stop مدل‌شده پر می‌شود؛ break-even کارمزد-آگاه از حرکت ۰٫۲۰٪ محافظت می‌کند و trailing با شرط حرکت/بازدهٔ لازم (پیش‌فرض ۰٫۳۵٪) فعال می‌شود. جزئیات مدیریت در API/فورنزیک ذخیره‌اند.
- `core/runtime.py`, `core/server.py` — هماهنگ‌کننده، monitor تطبیق LIVE و API/سرور داخلی `http.server`.
- `core/audit.py` — لاگ کامل JSONL append-only؛ رویدادهای حساس `fsync` می‌شوند و فایل بدون rotation رشد می‌کند، پس فضای دیسک را پایش کنید.
- `web/` — داشبورد فارسی، کنترل PAPER/LIVE، وضعیت balance/arm/reconciliation، quote اجرای venue، پوزیشن‌ها و فورنزیک؛ bundle و مجوز TradingView در `web/vendor/` هستند.

## نکات داده و مدیریت ریسک

- جریان اصلی تحلیل از API عمومی Hyperliquid می‌آید و همچنان به‌عنوان فید بازار/Order Book نمایش داده می‌شود. مسیر بازکردن LIVE و مانیتور پوزیشن LIVE از قیمت Bitunix استفاده می‌کنند؛ قیمت پیش‌نمایش UI جایگزین قیمت تازهٔ صرافی در لحظهٔ submit نیست.
- `imbalance_N = (مجموع حجم bid − مجموع حجم ask) / مجموع هر دو` و در بازهٔ `−1` تا `+1` است. دیوار سطحی است با اندازه حداقل ۵ برابر میانگین سمت مربوطه در ۲۰ سطح نخست؛ لغو زیر ۶ ثانیه با `SPOOF_TRAP` مشخص می‌شود، ولی heuristic قصد سفارش‌گذار را اثبات نمی‌کند.
- تغییر OI یک‌دقیقه‌ای با تغییر قیمت mark در همان پنجره سنجیده می‌شود؛ حرکت سریع حداقل ۰٫۲۰٪ همراه با افت OI، `STOP_HUNT` می‌سازد. برای PAPER و LIVE AUTO، LONG/SHORT باید با فشار دفتر سفارشات هم‌جهت باشد و funding/OI همان تیک معتبر باشند.
- PAPER و LIVE از DB/audit جدا استفاده می‌کنند. هر process هر دو AUTO را خاموش شروع می‌کند؛ PAPER AUTO فقط با فعال‌سازی صریح نشست و LIVE AUTO فقط پس از همهٔ گاردها و opt-in صریح نشست فعال می‌شود.
- PAPER تنظیمات پیش‌فرض مارجین `100 USDT`، اهرم `3x`، TP `0.80%`، SL `0.40%`، حداکثر ۳ پوزیشن و هزینهٔ تخمینی `0.035%` هر سمت دارد. شبیه‌سازی PAPER شکاف/لغزش واقعی بازار را کامل بازسازی نمی‌کند؛ fill استاپ در حالت مجازی به ۰٫۱۵٪ بدتر از stop محدود است و این محدودیت برای اجرای LIVE اعمال نمی‌شود.
- Kill-Switch PAPER از P&amp;L روز UTC با مرجع market ticks استفاده می‌کند. LIVE در DB مستقل، realized P&amp;L همان روز و full unrealized P&amp;L پوزیشن‌های LIVE را با هم می‌سنجد و از قیمت Hyperliquid برای مرجع نیمه‌شب حساب LIVE استفاده نمی‌کند. قفل تا روز UTC بعد latch می‌شود؛ بهترشدن موقت P&amp;L آن را در همان روز آزاد نمی‌کند. پوزیشن باز به‌زور بسته نمی‌شود؛ protection بومی Bitunix باید برقرار بماند.
- سرور داخلی احراز هویت ندارد. نصب LIVE در کد فقط روی `127.0.0.1` bind می‌شود؛ از port-forward یا reverse-proxy آن خودداری کنید. PAPER ممکن است روی شبکهٔ محلی قابل دسترس باشد. هیچ credential را در مرورگر، URL یا command history ثبت نکنید.

## APIهای اصلی

- `GET /api/health`, `GET /api/state?symbol=BTC`, `GET /api/history?symbol=BTC`, `GET /api/market-price?venue=bitunix|lbank&symbol=BTC` (قیمت عمومی venue؛ LBank فقط read-only).
- `GET /api/trades`, `GET /api/signals`, `GET /api/patterns`, `GET /api/forensics`, `GET /api/settings`.
- `POST /api/settings` برای ذخیرهٔ patch تنظیمات؛ فیلدهای LIVE با سقف‌های سخت سرور اعتبارسنجی می‌شوند و تغییرهای اجرایی مهم در حضور پوزیشن LIVE رد و/یا نیازمند reconciliation و arm مجدد می‌شوند.
- `POST /api/exchange/test` با `{ "venue": "bitunix" }` فقط balance را می‌خواند؛ LBank private balance test رد می‌شود.
- `POST /api/live/arm` با `{ "venue": "bitunix", "enabled": true|false }`؛ true نیازمند LIVE installation، unlock محیطی، balance تازه، تطبیق position/pending و native TP/SL معتبر است. Arm به‌تنهایی position باز نمی‌کند.
- `POST /api/live/auto` با `{ "enabled": true|false, "confirmation": "ENABLE LIVE AUTO" }` فقط در LIVE، پس از حداقل ۳۰ نمونهٔ بالغ، market feed تازه، balance test تازه و Arm فعال می‌شود؛ false فوراً ورودهای خودکار جدید را متوقف می‌کند و وضعیت LIVE AUTO بعد از restart حفظ نمی‌شود.
- `POST /api/auto` با `{ "enabled": true|false }` فقط PAPER را کنترل می‌کند؛ `POST /api/watchlist` با `{ "symbol": "DOGE" }` نماد فعال Hyperliquid را به فهرست تا ۳۰تایی اضافه و در SQLite ذخیره می‌کند. `POST /api/watchlist/remove` همان نماد را از فهرست و جریان فعال حذف می‌کند، اما سابقهٔ بازار/معاملات را نگه می‌دارد؛ حذف آخرین نماد یا نمادی که پوزیشن باز دارد رد می‌شود.
- `POST /api/shutdown` با `{ "confirm_shutdown": true, "confirm_live_positions": false }` سرور/داشبورد را می‌بندد؛ اگر پوزیشن LIVE باز یا reconciliation/close نامطمئن باشد، برای توقف `confirm_live_positions: true` لازم است. این درخواست هم‌مبدأ است و پیش از پاسخ، سفارش LIVE در حال اجرا را drain می‌کند. راه‌اندازی مجدد فقط از ترمینال ممکن است.
- `POST /api/trades` برای سفارش MANUAL PAPER یا LIVE. LIVE علاوه بر `mode: "LIVE"` به `confirm_live: true`، venue Bitunix، نصب LIVE، arm فعال و همهٔ گاردها نیاز دارد. فقط MARKET order اجرا می‌شود.
- `POST /api/trades/{id}/close`, `POST /api/close-all`؛ برای LIVE هر close به `positionId` ثبت‌شده و read-back بعد از ارسال نیاز دارد. مسیر legacy `POST /api/live` همچنان 423 می‌دهد.
- `GET /api/export`, `GET /api/estimate-export`, `GET /api/audit`, `GET /api/audit/download`, `GET /api/backup` برای export و backup. `GET /api/audit/download?limit=100` فایل JSON با ۱۰۰ رویداد آخر را می‌دهد (حد API: ۱ تا ۱۰۰۰)، در حالی که بدون `limit` دانلود کامل JSONL باقی می‌ماند. `GET /api/compact-export` گزارش JSON کم‌حجم با خلاصهٔ وضعیت، ریسک، معاملات/الگوها و نام/زمان آخرین رویدادها می‌دهد؛ payload لاگ‌ها و snapshotهای حجیم را دربر نمی‌گیرد.
