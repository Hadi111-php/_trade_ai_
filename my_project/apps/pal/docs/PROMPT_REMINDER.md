# یادآوری پرامپت‌های PAL (مرجع ثبت‌شده)

این فایل خلاصه‌ی کامل الزام‌های کاربر است. هر تغییری در این الزام‌ها باید اینجا هم ثبت شود.

---

## ۱. دستور جدید کاربر (پیام آخر)

- سیستم **ماژولار و پارامتریک اتوترید مجازی** ساخته شود.
- فقط در صورت **موفقیت اتصال** به ترید واقعی، ترید واقعی اضافه شود. (**وضعیت: نیاز به تأیید.** با spec در تضاد است؛ تا تأیید صریح کاربر و تغییر spec، اجرای واقعی پیاده‌سازی نمی‌شود.)
- **هیچ داده‌ی فیک یا دمو نباید وارد شود.** فقط داده‌ی واقعی فیوچرز.
- **مسیر دیتابیس ورود داده باید پارامتر تنظیمات باشد** تا کاربر در ترموکس وصلش کند.
- **مرحله به مرحله** جلو برویم و **گزارش** بدهیم.

## ۲. مأموریت (spec)

- آزمایشگاه تحقیقاتی الگوریتمی مستقل، کنار سیستم چندمغزی موجود.
- **PAL مغز نیست**: هویت مغز، یادگیری یا حافظه ندارد، اختیاری روی مغزها ندارد، تصمیم مغزها را تغییر نمی‌دهد، و قابلیت اجرای معامله ندارد.
- وظایف: مصرف داده‌ی عمومی بازار، اجرای الگوریتم‌های قطعی، تشخیص و طبقه‌بندی رویدادهای غیرعادی، آزمون ترکیب پارامترها، ثبت هر آزمایش، ثبت وضعیت دقیق مغزها در هر رویداد، تولید گزارش قابل تکرار.
- همه چیز **PAPER / SHADOW / RESEARCH ONLY**. بدون سفارش واقعی و بدون کلید API خصوصی.

## ۳. فازها (به ترتیب، بدون جهش)

1. بررسی معماری و گزارش رابط‌ها. مغزها تغییر نکنند؛ اتصال صرافی جدید ساخته نشود اگر داده از قبل موجود است.
2. آداپتورهای فقط‌خواندنی به pipeline موجود + نقشه‌ی قابلیت (فیلد ناموجود = `UNAVAILABLE`).
3. ذخیره‌سازی دیتابیس و رکورد JSON رویداد.
4. **snapshot همزمان مغزها** (فقط‌خواندنی، با زمان‌بندی محدود و ناهمگام؛ در غیر این صورت `SNAPSHOT_UNAVAILABLE`).
5. شش ماژول الگوریتم.
6. آزمایش پارامترها و replay تاریخی.
7. داشبورد.
8. اعتبارسنجی کامل و گزارش حسابرسی.

**نکته‌ی کاربر:** الگوریتم‌ها به مغز وابسته نیستند؛ ترتیب اجرای snapshot بعد از ارزیابی الگوریتم‌ها باشد (تأیید شده).

## ۴. داده‌ها

- **Hyperliquid**: trades، best bid/ask، order book، all mids، OI، funding، candles.
- **Bitunix**: public trades، order book، best bid/ask، mark price، index price، funding، OI (در صورت وجود).
- فیلد ناموجود = `UNAVAILABLE`، هرگز مقدار ساختگی.
- هر رویداد: زمان صرافی، زمان دریافت، زمان پردازش، sequence (در صورت وجود)، symbol، exchange، نوع داده، source.
- همه‌ی زمان‌ها UTC با حفظ زمان اصلی.
- مسیرها و تنظیمات فقط از فایل پیکربندی؛ هرگز hardcode.

## ۵. الگوریتم‌ها (spec)

- **ALG-01 OFI**: عدم‌تعادل عرضه و تقاضا روی دفترسفارش؛ چند پنجره؛ تشخیص imbalance پایدار، ناگهانی، کوتاه‌مدت و بدون حرکت قیمت. تفسیر به‌عنوان اثبات جهت آینده ممنوع.
- **ALG-02 Funding و OI**: funding، تغییرات funding، OI، OI delta، price delta، اختلاف بین صرافی‌ها. چهار حالت قیمت/OI. منبع و زمان مشاهده هر مقدار ثبت شود. فاصله‌ی funding یکسان فرض نشود.
- **ALG-03 نوسان غیرعادی**: rolling vol، ATR، z-score، median/MAD، change-point. برچسب‌ها: Normal، Elevated، Sudden expansion، Extreme anomaly، Contraction.
- **ALG-04 پامپ/دامپ**: تشخیص و طبقه‌بندی رویداد؛ هدف تحقیق است، نه بهره‌برداری. برچسب‌ها: VOLUME_ANOMALY، PRICE_ANOMALY، LIQUIDITY_ANOMALY، VOLATILITY_EXPANSION، POSSIBLE_PUMP_PATTERN، POSSIBLE_DUMP_PATTERN، RAPID_REVERSAL، UNCONFIRMED_EVENT. بدون شواهد مستقل، برچسب «تأییدشده» ممنوع. همراه هر برچسب: شواهد و محدودیت‌ها.
- **ALG-05 lead-lag بین Hyperliquid و Bitunix**: اختلاف قیمت، همبستگی بازده، cross-correlation در lagهای مختلف، کیفیت همگام‌سازی زمان، تأخیر، اختلاف spread و فعالیت. اگر عدم‌قطعیت زمان بزرگ‌تر از lag باشد، ادعا ممنوع.
- **ALG-06 خوشه‌بندی فعالیت زمانی**: trades در بازه، خوشه‌بندی حجم و نوسان، فرکانس به‌روزرسانی دفتر، رفتار نزدیک مرز دقیقه، پنجره‌های غیرعادی تکرارشونده. تأیید دوره‌ای بودن فقط با اعتبارسنجی out-of-sample.

## ۶. آزمایش پارامترها

- هر الگوریتم پارامترهایش را از طریق کانفیگ نشان دهد (مثال: `window_seconds`، `threshold`).
- پشتیبانی: grid، شناسه‌ی آزمایش، نسخه‌ی کانفیگ، اجرای قابل تکرار، replay تاریخی، out-of-sample، walk-forward.
- انتخاب برنده **فقط بر اساس سودآوری تاریخی ممنوع**؛ باید پایداری، false positive، حساسیت، رفتار داده‌ی ناقص و رژیم‌های مختلف بازار سنجیده شود.
- آزمایش‌های ناموفق هرگز حذف نمی‌شوند.

## ۷. snapshot همزمان مغزها (بخش حیاتی)

- در هر رویداد الگوریتم، یک snapshot فقط‌خواندنی از مغزها گرفته شود.
- ثبت: brain ID، نسخه، وضعیت، تفسیر بازار، سیگنال/توصیه، اطمینان، رژیم، زمان آخرین به‌روزرسانی، تازگی داده، وضعیت پژوهش فعال.
- همراه با: algorithm ID و نسخه، parameter set ID، event ID، زمان رویداد، صرافی، نماد، شرایط بازار.
- snapshot باید **وضعیت در لحظه‌ی رویداد** باشد. بازسازی تاریخی از وضعیت فعلی ممنوع.
- اگر ناموجود بود: `SNAPSHOT_UNAVAILABLE`.
- رویداد اصلی هرگز به انتظار پاسخ مغز معطل نماند.

## ۸. ذخیره‌سازی

- دیتابیس مستقل PAL. می‌تواند داده‌ی موجود را بخواند، ولی هرگز بازنویسی یا حذف نکند.
- جدول‌ها: `pal_algorithms`، `pal_algorithm_versions`، `pal_parameters`، `pal_experiments`، `pal_market_events`، `pal_brain_snapshots`، `pal_event_features`، `pal_event_classifications`، `pal_validation_results`، `pal_data_quality`، `pal_execution_logs`، `pal_error_logs`.
- هر رویداد ID یکتا؛ transaction و index مناسب؛ سابقه‌ها حفظ شوند.

## ۹. رکورد JSON رویداد

- فیلدها: event_id، algorithm_id/version، event_type، symbol، exchange، timestamps (exchange/received/processed)، parameters، features، classification (label، confidence، evidence)، brain_snapshot_id، data_quality (valid، missing_fields، timestamp_uncertainty_ms)، experiment_id.
- مقادیر از مشاهده‌ی واقعی باشند، نه قالب.

## ۱۰. Replay

- با event ID: داده‌ی اصلی، نسخه‌ی الگوریتم، پارامترها، ویژگی‌ها، snapshot مغزها، کیفیت داده، برچسب، و رفتار بعدی بازار قابل بازبینی باشد.
- replay هرگز رویداد اصلی را تغییر ندهد؛ replay ID جدا داشته باشد.
- جلوگیری از lookahead.

## ۱۱. داشبورد (تب جدا در داشبورد موجود)

۱. وضعیت الگوریتم‌ها ۲. تایم‌لاین رویدادها ۳. سلامت داده‌ی Hyperliquid/Bitunix ۴. ناهنجاری نوسان ۵. رویدادهای پامپ/دامپ ۶. OFI ۷. Funding/OI ۸. تحلیل بین صرافی‌ها ۹. نتایج آزمایش پارامترها ۱۰. وضعیت مغزها در زمان رویداد ۱۱. replay تاریخی ۱۲. بازرس JSON رویداد. UTC داخلی، نمایش قابل تبدیل.

## ۱۲. عملکرد و اطمینان

- پردازش ناهمگام، مصرف‌کننده‌ی غیرمسدودکننده، صف محدود، جلوگیری از رویداد تکراری، ایمنی transaction، تشخیص gap، پایش همگام‌سازی ساعت، بازیابی پس از ریستارت، لاگ ساختاریافته، نگه‌داری و آرشیو قابل تنظیم، بدون از دست رفتن بی‌صدا.
- اندازه‌گیری: تأخیر feed تا الگوریتم، پردازش، snapshot، ذخیره‌سازی، کل ثبت رویداد. تأخیر صفر ادعا نشود.

## ۱۳. تست‌ها

هر الگوریتم، داده‌ی ناقص، رویداد خارج از ترتیب، پیام تکراری، عدم تطابق زمان، خطای snapshot، ریستارت دیتابیس، replay، تکرارپذیری پارامتر، جلوگیری از lookahead، اختلاف ساعت بین صرافی‌ها.
- fixture ساختگی فقط برای تست ساختاری، و **کاملاً برچسب‌گذاری شده**. نتایج ساختگی با نتایج واقعی مخلوط نشوند.

## ۱۴. خروجی‌های نهایی

`ARCHITECTURE.md`، `SPEC.md`، `DATA_SCHEMA.md`، `ALGORITHM_CATALOG.md`، `CONFIGURATION.md`، `TEST_REPORT.md`، `PERFORMANCE_REPORT.md`، `KNOWN_LIMITATIONS.md`، `CHANGELOG.md`.
گزارش نهایی باید پوشش دهد: جریان‌های داده‌ی استفاده‌شده، عدم اتصال تکراری، الگوریتم‌های پیاده‌شده، فیلدهای ناموجود، کارکرد snapshot همزمان، کارکرد replay، تکرارپذیری JSON، نتایج تست، و باگ‌های باقی‌مانده.

## ۱۵. الحاقیه: شبیه‌ساز پرتفوی و ترید مجازی

- **کیف پول مجازی** برای هر الگوریتم (و هر آزمایش) جدا: موجودی اولیه، موجودی در دسترس، margin رزروشده، سود/زیان تحققیافته و تحققنیافته، کل کارمزد، funding پرداختی و دریافتی، equity خالص، max drawdown. کیف‌ها با هم مخلوط نشوند.
- **چرخه‌ی معامله**: SIGNAL → OPEN → MONITOR → CLOSE → SETTLE → ARCHIVE. شرایط خروج صریح و نسخه‌دار: افق زمانی ثابت، باطل‌شدن سیگنال، مرز ریسک، مرز سود. خروج جزئی فقط با پیکربندی صریح.
- **مدل هزینه‌ی واقع‌گرایانه**: maker/taker fee به تفکیک صرافی، slippage ورود و خروج، funding، هزینه‌ی spread. maker فقط با شواهد. اگر fee ناموجود است، شبیه‌سازی `ESTIMATED` علامت بخورد. محاسبه: Gross PnL، Entry Fees، Exit Fees، Funding، Slippage، Net PnL. هزینه دوبار شمرده نشود.
- **نمودار**: کندل، نشانگر ورود BUY/SELL و خروج، بازه‌ی نگهداری، برچسب PnL، overlay رویدادها، نشانگر snapshot مغزها. قابل بازبینی تاریخی.
- **ژورنال معامله**: trade ID، algorithm ID، experiment ID، نماد، صرافی، جهت، قیمت ورود/خروج، زمان ورود/خروج، اندازه، فرض اهرم، Gross/Fees/Funding/Slippage/Net PnL، دلیل خروج، snapshot ID، وضعیت کیفیت داده.
- **داشبورد عملکرد**: منحنی equity، PnL روزانه و تجمعی، win rate، profit factor، max drawdown، میانگین مدت معامله، میانگین برد/باخت، نسبت کارمزد به سود ناخالص، اثر funding، پوزیشن‌های باز و بسته. مقایسه‌ی الگوریتم‌ها با فرض اولیه‌ی یکسان و مدل هزینه‌ی مستند.
- **یکپارچگی پژوهش**: معامله‌ی تاریخی overwrite نشود؛ معامله‌ی بد پنهان نشود؛ الگوریتم ضعیف حذف نشود؛ نسخه‌ی پارامتر به هر معامله متصل باشد؛ replay و شبیه‌سازی زنده جدا؛ lookahead ممنوع؛ همه‌ی fillهای فرضی `SIMULATED`؛ تمایز fill تخمینی و قیمت قابل اجرای تأییدشده.
- **قاعده‌ی نهایی**: ترید مجازی ابزار اندازه‌گیری است، نه مغز معاملاتی. روی مغزهای موجود اثر ندارد. هیچ ترید یا سفارش واقعی مجاز نیست (با توجه به تعارض بالا، تا تأیید صریح).

---

## ۱۶. قوانین ثابت (در همه‌ی فازها)

- نام شاخه: `arena/13f0ba93-trade-ai`. فعلاً بدون merge؛ merge فقط با تأیید.
- مسیرها فقط از پیکربندی.
- مغزهای موجود تغییر نکنند.
- `hyperflow.sqlite3` باز یا تغییر داده نشود.
- Hyperliquid و Bitunix فقط از `raw_market.sqlite3`؛ اتصال صرافی جدید ساخته نشود.
- زبان گزارش به فارسی؛ کد و مسیر انگلیسی.
- منابع داده: مسیرها و schema در `docs/DATA_SOURCES.md` ثبت شده‌اند.

## ۱۷. تصمیم‌های کاربر و تعارض‌های باز

### تصمیم‌های ثبت‌شده
- صرافی‌ها (به‌روز شد، تصمیم قبلی لغو شد): **Hyperliquid و Bitunix** نگه داشته می‌شوند و **Bybit** به‌عنوان سومین منبع اختیاری تحقیقاتی اضافه می‌شود. Hyperliquid با Bybit جایگزین نمی‌شود.
- ترتیب: ابتدا **ترید مجازی** با کیف پول جدا برای هر الگوریتم. کد ترید واقعی کامل نوشته می‌شود ولی غیرفعال است.
- کلید API شخصی فقط برای ترید واقعی لازم است و برای مجازی لازم نیست.
- کارمزد باید دقیق محاسبه شود (نرخ رسمی با منبع).
- همه‌ی الگوریتم‌ها در خود سیستم پیاده می‌شوند و کاربر می‌تواند الگوریتم خودش را اضافه کند.
- الگوریتم جفتی Bybit ↔ Bitunix یک الگوریتم تحقیقاتی است، نه مغز. هر کدام کیف پول مجازی جدا دارند.

### کارمزد (منبع: صفحات رسمی، بررسی شده در آبان تا دسامبر ۲۰۲۶)
- **Bitunix فیوچرز VIP 0**: maker 0.02%، taker 0.06%. کارمزد روی حجم موقعیت حساب می‌شود و هم هنگام ورود و هم خروج پرداخت می‌شود.
- **Bybit USDT Perpetual VIP 0**: maker 0.02%، taker 0.055%. با کاهش ۱۰٪ با MNT: 0.018% و 0.0495%.
- نرخ‌ها بسته به منطقه و VIP فرق می‌کنند. نرخ دقیق حساب باید از صفحه My Fee Rate خوانده شود.

### تعارض باز
| مورد | spec | دستور جدید |
|---|---|---|
| اتصال به ترید واقعی | بدون LIVE و بدون کلید خصوصی | کد کامل، غیرفعال تا بعد از اعتبارسنجی و تأیید کاربر |

### داده‌ی Bybit
- در `raw_trades` گوشی (تا آخرین بررسی) فقط `bitunix` (44,647 ردیف) و `hyperliquid` (166,530 ردیف) هستند. **Bybit در pipeline موجود نیست.**
- فایل‌های Bybit در repo: `data/bitunix_bybit_1m/bybit_{BTC,ETH,SOL}_2026-*.csv` (۱m، آبان تا آذر ۲۰۲۶).
- spec می‌گوید قبل از اتصال جدید، شکاف گزارش شود.


---

## ۱۸. تصمیم‌های معماری و اجرایی (دستور جدید کاربر)

1. **تعریف الگوریتم‌ها:** فرمول‌های استاندارد و قابل استناد برای الگوریتم‌های پایه. معماری طوری که کاربر بعداً فرمول جدید اضافه کند. **هیچ فرمولی در کد اصلی هاردکد نشود.** یک **Custom Algorithm Registry** ساخته شود. هر الگوریتم شامل: نام، ID، نسخه، فرمول ریاضی، متغیرهای ورودی، پارامترها، بازه‌ی پارامترها، شرط سیگنال، شرط ابطال، افق‌های ارزیابی، منابع داده‌ی لازم، و schema خروجی.
2. **Formula DSL امن:** اجرای مستقیم Python یا JavaScript دلخواه کاربر ممنوع. فرمول‌ها قبل از اجرا اعتبارسنجی و نسخه‌بندی شوند و در محیط آزمایشی بررسی شوند.
3. **ترتیب اجرای الگوریتم‌ها:** ALG-03 (نوسان)، ALG-01 (OFI)، ALG-04 (پامپ/دامپ)، ALG-02 (Funding/OI)، ALG-05 (lead-lag)، ALG-06 (خوشه‌بندی زمانی).
4. **پنجره‌های اولیه:** 10s، 30s، 60s، 180s، 300s، 900s. آستانه‌ها باید قابل تنظیم و کالیبره‌شده با آزمایش باشند. هیچ آستانه‌ی ثابتی جهان‌شمول فرض نشود. همه‌ی ترکیب‌های پارامتر مقایسه و **هیچ آزمایشی حذف نشود**.
5. **معماری صرافی‌ها:** سه منبع مستقل: Hyperliquid، Bitunix و Bybit (اختیاری). مدل داده برای سه منبع طراحی شود. فیلدها و معنای زمان هیچ‌کدام یکسان فرض نشود. adapterهای نرمال‌شده ساخته شوند و raw data اصلی حفظ شود.
6. **Bybit:** فعلاً **اتصال زنده فعال نشود**. ابتدا فایل‌های تاریخی ۱m در repo بررسی شوند. اگر یکپارچگی تأیید شد، برای آزمایش‌های تاریخی استفاده شوند. اتصال زنده تصمیم جداگانه است. اتصال تکراری ساخته نشود.
7. **مقایسه‌ی صرافی‌ها:** Hyperliquid در برابر Bitunix، Bybit در برابر Bitunix، و Hyperliquid در برابر Bybit. قبل از محاسبه‌ی lead-lag، کیفیت داده‌ی در دسترس و عدم‌قطعیت زمان اندازه‌گیری شود.
8. **پشتیبانی فرمول‌های شخصی (اجباری):** ثبت فرمول جدید، اعتبارسنجی، ویرایش پارامترها، نسخه‌بندی، replay تاریخی، ارزیابی پرتفوی مجازی، مقایسه‌ی الگوریتم‌ها، و JSON مستقل برای هر رویداد. **این یک brain جدید نیست.**
9. **Formula Playground (الزام اجباری داشبورد):** فضای بصری جدا در داشبورد PAL که کاربر بدون تغییر کد اصلی بتواند الگوریتم ریاضی بسازد، ویرایش کند، تست کند، نسخه‌بندی کند و مقایسه کند.
   - **ویرایشگر:** نام، توضیح، فرمول، انتخاب متغیر ورودی، ویرایشگر پارامتر و بازه، شرط سیگنال، شرط ابطال، افق ارزیابی، داده‌ی صرافی لازم.
   - **پارامترها:** ورودی عددی، اسلایدر، بازه، و ترکیب‌های چندگانه. هر تغییر یک پیکربندی آزمایشی قابل تکرار می‌سازد.
   - **تست تاریخی:** انتخاب صرافی، نماد، بازه‌ی تاریخی، تایم‌فریم، نسخه‌ی الگوریتم و پیکربندی پارامتر. بدون lookahead.
   - **نتایج بصری:** نمودار کندلی، نشانگر BUY و SELL، زمان سیگنال، نقاط ورود و خروج مجازی، منحنی equity کیف پول، PnL خالص پس از هزینه، drawdown، win rate، نرخ تشخیص کاذب، عملکرد به تفکیک رژیم بازار.
   - **مقایسه:** چند فرمول و پیکربندی روی داده‌ی یکسان، کنار هم. **هرگز رتبه‌بندی فقط بر اساس سود ناخالص.**
   - **ذخیره و نسخه:** هر فرمول: ID یکتا، نسخه، زمان ایجاد، نویسنده، تعریف فرمول، پیکربندی پارامتر، نتایج تست، ارجاع به آزمایش‌های تاریخی. **نسخه‌ی قبلی هرگز overwrite نشود.**
   - **جداسازی پژوهش:** Formula Playground فقط داده‌ی مشترک بازار و snapshot مغزها را می‌خواند. نمی‌تواند وضعیت مغزها را تغییر دهد، سفارش بفرستد یا رفتار مغزها را عوض کند.
   - **تجربه‌ی کاربر:** ساخت فرمول، انتخاب متغیر، تنظیم پارامتر، اجرای آزمایش، دیدن BUY/SELL روی نمودار، دیدن نتیجه‌ی کیف پول، مقایسه با الگوریتم‌های موجود، ذخیره و بازگشت به آزمایش.
   - **وضعیت:** PAL کامل نیست مگر Formula Playground پیاده و تست شده باشد.

### وضعیت فعلی
- فعلاً فقط **گزارش معماری و بررسی داده** (بدون تغییر در سیستم اصلی). منتظر تأیید کاربر.
- فایل‌های Bybit ۱m بررسی شد (نتیجه‌ها در پیام گزارش).

---

## ۱۹. تأییدها و قواعد ثبت‌شده (مرحله‌ی فاز ۱)

- **Bybit:** منشأ فایل‌های تاریخی `UNVERIFIED` است. SHA256، مسیر، بازه و منشأ در `manifests/bybit_1m_manifest.json` ثبت است. فقط برای پژوهش تاریخی و نه معادل داده‌ی تأییدشده‌ی صرافی.
- **Formula DSL:** خروجی‌های `BUY`، `SELL`، `NEUTRAL`، `ANOMALY`، `REVERSAL`، `UNCONFIRMED`. چند شرط ترکیبی، فرمول چندمرحله‌ای، بررسی نوع، تقسیم بر صفر، ممنوعیت lookahead، نسخه‌بندی. نوع سیگنال هر فرمول الزامی است (`MEAN_REVERSION`، `MOMENTUM`، `ANOMALY`، `BREAKOUT`).
- **z-score استاندارد:** `z = (ret - rolling_mean) / rolling_std` با پنجره‌ی قبل از بار جاری.
- **زمان‌بندی:** زمان بسته‌شدن کندل، دریافت، محاسبه‌ی سیگنال و snapshot مغزها جدا ذخیره شوند. ورود فرضی `NEXT_BAR_OPEN` است و هرگز روی close همان بار سیگنال نیست.
- **Hyperliquid:** عدم‌قطعیت زمانی باید صریح ثبت شود (`exchange_ts` خالی است؛ `UNAVAILABLE`).
- **پایگاه داده:** تغییرات فقط افزایشی و قابل بازگشت، با backup قبل از تغییر schema. داده‌ی مغزها و `hyperflow.sqlite3` دست‌نخورده.
- **فاز ۱ تأیید شد و انجام شد** (commit `80da220`). گزارش: `docs/PHASE1_TEST_REPORT.md`. فازهای ۲ و ۳ در بخش ۲۰ تأیید شدند.

---

## ۲۰. تأیید فازهای ۲ و ۳ spec و تسک چارت تحلیل تکنیکال

### تأیید
- **فاز ۲ spec (adapter فقط‌خواندنی و نقشه‌ی قابلیت) و فاز ۳ spec (ذخیره‌سازی `pal.db` و رکورد JSON رویداد):** تأیید و انجام شده (commit های `a2f5765`، `d08b1b3`، `fce4190`). ingest روی تلفن باید بعد از آرشیو `pal.db` قدیمی تکرار شود.
- **موتور پژوهش (walk-forward، کیف پول مجازی، مدل هزینه، ثبت write-once):** بخشی از فاز ۶ spec است. کد در `pal/research/` و گزارش در `docs/RESEARCH_ENGINE_REPORT.md` است. **منتظر بازبینی و تأیید کاربر.** فاز ۴ (snapshot) بعد از ارزیابی الگوریتم‌ها می‌آید.

### تسک: Technical Analysis & Signal Visualization (PAPER / SHADOW)
- **ترتیب:** ابتدا فقط گزارش معماری (۷ بخش: قابلیت چارت فعلی، منابع داده، فیلدهای ناموجود، معماری پیشنهادی، تغییرات دیتابیس، UI، برنامه‌ی تست). **پیاده‌سازی بعد از تأیید کاربر.**
- **طبق یادآوری کاربر:** «بعد از راه‌اندازی سیستم، در انتها این چارت را برایم کد بزن». یعنی کدنویسی چارت آخرین مرحله است.
- **نمودار:** نماد BTC، ETH، SOL. صرافی Bitunix / Hyperliquid / Bybit (فقط اگر داده‌ی معتبر موجود باشد). تایم‌فریم 1m، 3m، 5m، 15m، 1h، 4h. بازه‌ی تاریخی دلخواه. کندل، حجم پایین، زمان دقیق هر کندل، zoom، pan، crosshair.
- **داده:** فقط داده‌ی موجود. WebSocket جدید نساز و داده‌ی تکراری دریافت نکن.
- **اندیکاتورها** (تنظیمات مستقل، روشن/خاموش، نمایش مقدار فعلی):
  - Trend: EMA 20/50/200، Supertrend، Ichimoku Cloud
  - Momentum: RSI(14)، MACD(12,26,9)، Stochastic RSI
  - Volatility: Bollinger(20,2)، ATR(14)، Keltner
  - Volume: VWAP، OBV، Volume Profile (فقط با داده‌ی کافی)
  - Trend strength: ADX(14)
- **موتور سیگنال:** خروجی‌ها `POTENTIAL_BUY_ZONE`، `POTENTIAL_SELL_ZONE`، `TREND_CONTINUATION`، `POSSIBLE_REVERSAL`، `OVERBOUGHT`، `OVERSOLD`، `LOW_CONFIDENCE`، `NEUTRAL`. RSI به تنهایی سیگنال نمی‌دهد. شرایط قابل تنظیم.
- **Confluence:** Trend/Momentum/Volume/Volatility/Support-Resistance Agreement، Directional Bias، Confluence Score، Confidence Level، Supporting / Conflicting / Missing Data، Explanation. **امتیاز توافق ≠ احتمال موفقیت.** وزن‌ها بدون آزمایش معتبر ثابت فرض نمی‌شوند.
- **نمایش روی نمودار:** BUY/SELL احتمالی، حمایت و مقاومت، تقاطع EMA، واگرایی RSI و MACD، شکست محدوده، تغییر وضعیت Supertrend، حجم غیرعادی، نوسان بالا. کلیک روی هر علامت = جزئیات و دلایل.
- **Signal Validation:** افق‌های 1، 3، 5، 15، 30 دقیقه. ثبت زمان سیگنال، قیمت و زمان مرجع، قیمت‌های بعدی، بیشترین حرکت موافق و مخالف، نتیجه در هر افق، کیفیت timestamp. **ورود فرضی از اولین قیمت قابل‌دسترس پس از سیگنال** (نه کندل هنوز بسته‌نشده).
- **Comparison dashboard:** توافق اندیکاتورها، ترکیب‌های متناقض، عملکرد در روند صعودی/نزولی/خنثی، اندیکاتورهای دیرهنگام، پایداری خارج از نمونه. **نتایج ناموفق حذف نشوند.**
- **یکپارچگی:** بخشی از PAL، نه مغز جدید. فقط snapshot خواندنی از مغزها در صورت نیاز. نتایج مستقل. نسخه‌دار. Export به JSON و CSV.
- **Formula Playground:** اندیکاتورها و ترکیب‌هایشان در Formula Registry قابل استفاده باشند (مثلاً `RSI + MACD + EMA + VWAP`). بدون کد دلخواه کاربر، فقط Formula DSL امن.
- **فنی:** Non-blocking، بدون اتصال تکراری، UTC، بدون lookahead، بدون repaint، داده‌ی ناموجود صریح، محاسبه‌ی قابل تکرار، تست واحد برای هر اندیکاتور، تست replay تاریخی، گزارش کارایی و کیفیت داده.
- **قوانین ثابت:** PAPER / SHADOW، بدون سفارش واقعی، بدون اجرای زنده، بدون تغییر مغزها، بدون حذف آزمایش‌ها، بدون migration مخرب، بدون تغییر زیرساخت بدون تأیید.

---

## ۲۱. تعریف پروژه: Relative & Relationship-Based Learning (RRL) و Brain Observatory

**وضعیت:** تعریف ثبت‌شده. **هیچ پیاده‌سازی شروع نشده است.** ابتدا باید (الف) بررسی pipeline فیچر موجود، (ب) تعریف فیچرها و طرح آزمایش، و (ج) طراحی داشبورد و نقشه‌ی منابع داده تأیید شوند.

**قواعد ثابت:** PAPER / SHADOW ONLY. بدون سفارش واقعی و بدون اجرای زنده. مغزهای موجود تغییر، آموزش مجدد، غیرفعال یا جایگزین نمی‌شوند. هیچ مغز دائمی جدیدی ساخته نمی‌شود. تاریخچه، الگوها و آزمایش‌های ضعیف حذف نمی‌شوند.

### بخش الف: Research Proposal — Relative & Relationship-Based Learning

**Objective**

Investigate whether the existing brains' weak performance is partly caused by learning from absolute price values rather than normalized features and relationships between market variables.

This is a research-only experiment. Do not modify, replace, retrain, or disable existing production brains.

**1. Build Three Comparable Experimental Feature Sets**

A. PRICE_BASED — Use the current price-oriented feature representation as the baseline.

B. RATIO_BASED — Build normalized features, including:
- Percentage returns over multiple horizons
- Price distance from EMA as a percentage
- Candle range / ATR
- Current volume / rolling average volume
- Current volatility / rolling volatility baseline
- Relative spread and relative order-book depth
- Normalized OI and funding changes

C. RELATIONSHIP_BASED — Build features describing relationships between market variables:
- Price return versus volume change
- Price return versus OI change
- Buy pressure versus sell pressure
- Bid depth versus ask depth
- Short-term volatility versus long-term volatility
- BTC returns versus ETH and SOL returns
- Funding changes versus price and volatility changes
- Hyperliquid versus Bitunix relative price and order-flow differences

Use ratios, differences, correlations, normalized deviations, and other statistically appropriate representations. Do not force every relationship into a simple division.

**2. Temporal Features** — First differences; rate of change; acceleration; rolling z-scores; rolling median/MAD deviations; persistence and decay; lagged relationships; cross-correlation with strict timestamp controls.

**3. Data Integrity**
- Use only information available at prediction time.
- Prevent lookahead and label leakage.
- Preserve exchange, receive, processing, and snapshot timestamps.
- Normalize units and sampling intervals.
- Handle zero denominators and missing values explicitly.
- Record feature provenance and calculation versions.
- Do not infer missing data.

**4. Controlled Experiment** — Run A, B, and C under identical symbols, historical periods, training and validation splits, prediction horizons, market regimes, and fee, spread, slippage and funding assumptions. Use chronological walk-forward validation and a final untouched out-of-sample period.

Also test a fourth experimental set:

D. HYBRID_BASED = selected raw, normalized, and relationship features together.

**5. Evaluation** — Measure: prediction accuracy and calibration; precision and recall where applicable; false-positive rate; net simulated PnL after all costs; profit factor; maximum drawdown; stability across market regimes; feature sensitivity; generalization across BTC, ETH and SOL; performance degradation under changing volatility.

Do not select a feature set based on one profitable historical interval.

**6. Feature Ablation** — Remove one group at a time; compare with the complete feature set; detect redundant and highly correlated features; preserve negative and inconclusive results.

**7. Architecture and Safety** — Implement as an independent PAL research experiment. Do not create a new permanent brain. Do not change existing brain behavior or weights. Do not delete historical patterns or experiments. Store immutable experiment versions and complete feature definitions. PAPER / SHADOW ONLY. No real orders or live execution.

**8. Deliverables**
1. Feature dictionary
2. Mathematical definitions
3. Data-quality report
4. Experiment configuration
5. A/B/C/D comparison report
6. Walk-forward and out-of-sample results
7. Feature ablation report
8. Limitations and recommendations

**First inspect** the existing feature pipeline and report which features are already normalized. Avoid duplicate features. **Do not begin implementation until the proposed feature definitions and experiment design are approved.**

### بخش ب: ADDENDUM — Brain Performance & Health Dashboard (Brain Observatory)

Add a dedicated Brain Observatory section to the existing dashboard.

**1. Individual Brain Status** — A separate card for every existing brain, including: brain name and ID; current operational status ACTIVE / SHADOW / PAUSED / ERROR; current market regime; current direction or analytical bias; latest signal and timestamp; confidence score; last successful evaluation; data freshness; learning/training status, if applicable; current version and model version.

**2. Performance Metrics Per Brain** — Independently for each brain: total signals; validated signals; win rate with sample count; gross PnL; fees and funding; net simulated PnL; profit factor; maximum drawdown; average favorable movement; average adverse movement; false-positive rate; signal-to-outcome conversion; performance by BTC / ETH / SOL; performance by market regime; performance across prediction horizons.

Do not calculate or display a metric when the sample size is insufficient. Show `NOT_ENOUGH_DATA` instead.

**3. Learning Quality** — Number of training samples; number of finalized labels; pending labels; feature distribution changes; prediction calibration; recent model updates; data-quality problems; possible model drift; learning errors.

Distinguish between a brain that is inactive, a brain that has insufficient data, and a brain that is genuinely underperforming.

**4. Brain Comparison** — Comparison table and historical performance charts. Allow comparison by time period, symbol, market regime, prediction horizon, net performance after costs, signal quality, and stability. Do not rank brains using raw win rate alone.

**5. Brain Interaction & Contribution** — Which brains agree; which disagree; which provide useful confirmation; which generate conflicting signals; whether a brain's contribution improves or reduces the quality of combined decisions. Use timestamped snapshots to reconstruct the exact brain states at each event. **Never use current brain state to reconstruct historical decisions.**

**6. Historical Preservation (STRICT)** — Never delete a brain. Never delete a weak or unprofitable pattern. Preserve all historical metrics and versions. Underperforming brains may be labeled `UNDERPERFORMING` or `CONTEXT_DEPENDENT`. Any pause or quarantine must be reversible and recorded.

**7. Integration with RRL Experiments** — Show experimental A/B/C/D feature-set results separately from existing brain performance. Do not mix experimental results with established brain results. The dashboard must clearly distinguish: existing brain performance; experimental model performance; historical results; shadow results; simulated results.

**8. Implementation** — First inspect the existing dashboard and data architecture. Reuse existing databases and feeds where possible. Do not create duplicate market connections or modify brain behavior. **Provide a design proposal and data-source mapping before implementation.**

### ترتیب اجرای پیشنهادی (منتظر تأیید)
1. بررسی pipeline فیچر موجود و فهرست فیچرهای نرمال‌شده/تکراری (فقط گزارش).
2. Feature dictionary، تعاریف ریاضی، و طرح آزمایش A/B/C/D با walk-forward و OOS نهایی.
3. Data-quality report روی داده‌ی واقعی موجود (بدون داده‌ی ساختگی).
4. طراحی Brain Observatory و نقشه‌ی منابع داده (بدون پیاده‌سازی).
5. پس از تأیید: پیاده‌سازی مرحله‌ای، ابتدا فیچرها و تست‌ها، سپس داشبورد.

هیچ‌کدام از این مراحل بدون تأیید کاربر شروع نمی‌شود. ترتیب فازهای spec (بخش ۳) همچنان معتبر است: فاز ۴ (snapshot مغزها) بعد از ارزیابی الگوریتم‌ها.

## ۲۲. اصلاح معماری: PAL آزمایشگاه الگوریتمی است (دستور جدید کاربر)
- PAL مجموعه‌ی مغزهای از پیش‌تعریف‌شده یا موتور ML نیست؛ آزمایشگاه الگوریتمی مستقل و توسعه‌پذیر است.
- هسته: Registry، SDK، Execution Engine، Data Sync، Feature/Relationship Engine، Experiment Engine، Backtest، Metrics، Versioning، Reporting. پیاده‌سازی در `pal/lab/`.
- مغزها الگوریتم‌های مستقل‌اند (ریاضی، آماری، rule، adaptive، ML). هر الگوریتم با رکورد قرارداد (فیلدهای الزامی) ثبت و نسخه‌بندی می‌شود.
- زمان‌ها جدا: exchange، receive، available، decision، execution. lead-lag و هر رابطه‌ی زمانی فقط با `available_ts` خوانده می‌شود.
- هیچ الگوریتمی به دلیل نتیجه‌ی ضعیف حذف نشد؛ همه‌ی اجراها (از جمله شکست‌خورده و رد‌شده) در `experiments/lab/` نگه داشته شد.
- اجرا فقط روی SYNTHETIC. `lab.real_data_enabled=false`؛ داده‌ی REAL رد می‌شود. hyperliquid کنار گذاشته شده؛ سه‌صرافی فقط با منبع سوم مجاز.
- مستندات: `docs/LAB_ARCHITECTURE.md`. نتایج synthetic (۷ الگوریتم، ۳ seed، planted در برابر null) در `reports/lab/replication_*.md`: هیچ الگوریتمی net مثبت پایدار نشان نداد؛ gross planted حدود ۱۰ bps بیشتر از null بود، اما هزینه‌ی هج‌شده حدود ۴۴ bps است.
- تصمیم‌های فنی داخل محدوده: SDK ها کد بازبینی‌شده‌اند (نه کد از فایل)؛ فرمول کاربر همچنان از DSL امن. ارزیابی نسخه‌ی v2 (هج) است؛ v1 حفظ شد.
