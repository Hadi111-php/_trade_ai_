# نصب و اجرای HyperFlow Desk روی Termux (اندروید) 📱

سیستم روی گوشی اندروید با Termux اجرا می‌شود — بدون نیاز به pip، فقط Python استاندارد.

## پیش‌نیازها
1. **Termux** را از [F-Droid](https://f-droid.org/en/packages/com.termux/) نصب کنید (نسخه Google Play قدیمی/خراب است).
2. (برای اجرای خودکار بعد از روشن شدن گوشی) اپ **Termux:Boot** را هم از F-Droid نصب کنید.
3. اینترنت فعال (برای داده زنده بازار).

## نصب خودکار (تک‌دستور)
داخل Termux:

```bash
pkg update -y && pkg install -y python git
git clone --branch arena/c6bdb87e-futures-scalp-lab-v2-2 https://github.com/Hadi111-php/futures-scalp-lab-v2-2-.git ~/futures-scalp-lab
bash ~/futures-scalp-lab/hyperflow-desk/termux/setup-termux.sh
```

اگر مخزن خصوصی بود، توکن GitHub (فقط خواندنی) را بپرسد؛ توکن **فقط برای کلون** استفاده و بلافاصله از تنظیمات git پاک می‌شود.

## اجرا
```bash
bash ~/futures-scalp-lab/hyperflow-desk/termux/start-termux.sh
```
- داشبورد اصلی: `http://localhost:8080` و BrainScope: `http://localhost:8081` (در مرورگر همان گوشی)
- حالت پیش‌فرض **PAPER** (شبیه‌سازی کامل؛ هیچ سفارش واقعی صادر نمی‌شود)
- traceback کامل سرور در `hyperflow-desk/logs/server.log` ذخیره می‌شود؛ خطای startup به‌جای restart کور، با پیام مشخص متوقف می‌شود.
- اسکریپت خودش `termux-wake-lock` می‌گیرد (گوشی نمی‌خوابد) و اگر سرور بیفتد **خودکار دوباره بالا می‌آید**.

## اجرای خودکار بعد از روشن شدن گوشی 🔄
1. اپ **Termux:Boot** را یک‌بار باز کنید (مجوزها را بدهید).
2. اسکریپت بوت توسط `setup-termux.sh` در `~/.termux/boot/start-hyperflow.sh` ساخته شده است.
3. از این پس با هر بار روشن شدن گوشی، سیستم خودکار اجرا می‌شود.

**حتماً:** در تنظیمات اندروید → Apps → Termux → Battery → «Unrestricted»/«No optimization» را انتخاب کنید، وگرنه اندروید Termux را در پس‌زمینه می‌کشد.

## توقف
در پنجره Termux کلید `Ctrl+C` (یا `Ctrl+Z` سپس `kill %1`). برای جلوگیری از اجرای خودکار در بوت بعدی:
```bash
rm ~/.termux/boot/start-hyperflow.sh
```

## به‌روزرسانی
```bash
cd ~/futures-scalp-lab && git pull
bash hyperflow-desk/termux/start-termux.sh
```
داده‌ها (SQLite و لاگ‌ها) با به‌روزرسانی حفظ می‌شوند.

## عیب‌یابی سریع
| مشکل | راه‌حل |
|---|---|
| `python3: command not found` | `pkg install python` |
| داشبورد باز نمی‌شود | `tail -100 ~/futures-scalp-lab/hyperflow-desk/logs/server.log` را بررسی کنید؛ برای BrainScope پورت `8081` و برای اصلی `8080` است |
| **اتصال بازار برقرار نمی‌شود (حتی با VPN)** | `bash ~/futures-scalp-lab/hyperflow-desk/termux/check-network.sh` را اجرا کنید — اگر بخش DNS یا Hyperliquid FAILED بود یعنی **VPN ترافیک Termux را عبور نمی‌دهد** (حالت per-app VPN را بردارید، سرور VPN را عوض کنید، یا VPN را روی همان گوشی با حالت کامل روشن کنید) |
| سیستم در پس‌زمینه می‌میرد | بهینه‌سازی باتری Termux را خاموش کنید + Termux:Boot نصب باشد |
| خطای کلون (private) | یک Personal Access Token با دسترسی repo (خواندنی) بسازید و هنگام درخواست وارد کنید |
| اطمینان از سلامت | `cd ~/futures-scalp-lab/hyperflow-desk && python3 -m core.selftest` → باید `SELFTEST OK — 64/64` بدهد |

## بازگرداندن داده‌ها و «مغز آموزش‌دیده» از نصب قبلی 🧠
**آموزش Brain_V1، تاریخچه معاملات، الگوها و تنظیمات همگی داخل فایل `hyperflow.sqlite3` هستند** — با کپی همان فایل، همه چیز برمی‌گردد (از صفر شروع نمی‌شود).

اگر قبلاً روی همین گوشی/دستگاه اجرا می‌کردید، فایل‌های قدیمی را از محل نصب قبلی پیدا و در نصب جدید کپی کنید:

```bash
# مسیر مقصد (نصب جدید):
mkdir -p ~/futures-scalp-lab/hyperflow-desk/data/logs
# کپی فایل‌های قدیمی (مثال: از ~/hyperflow-desk/data):
# cp /مسیر/نصب/قدیمی/hyperflow.sqlite3 ~/futures-scalp-lab/hyperflow-desk/data/
# cp /مسیر/نصب/قدیمی/logs/hyperflow.jsonl ~/futures-scalp-lab/hyperflow-desk/data/logs/
# سپس سرور را دوباره اجرا کنید — وزن‌های مغز، الگوها، معاملات و تنظیمات برمی‌گردند.
```

- کیف مجازی **۱۰۰۰۰** = دیتابیس تازه (مقدار پیش‌فرض شروع)؛ یعنی فایل داده قبلی هنوز کپی نشده است.
- اگر فایل قدیمی را واقعاً ندارید، سیستم از داده‌های جدید **دوباره آنلاین یاد می‌گیرد** و آمار الگوها بازسازی می‌شود — نیازی به پاک‌کردن دستی چیزی نیست.

## 📚 دانلود دادهٔ تاریخی و پیش‌آموزش مغزها (build 18.9)
> ⚠️ دانلود داده باید روی **دستگاه خودتان** اجرا شود (اینترنت صرافی)؛ چند ساعت طول می‌کشد و **از‌سرگیری‌پذیر** است (هر بار ادامه می‌دهد).

```bash
cd ~/futures-scalp-lab-v2-2-/hyperflow-desk
# ۱) دانلود یک‌سالهٔ کندل ۱ دقیقه (BTC/ETH/SOL/DOGE از هر دو صرافی) — در پس‌زمینه:
nohup python3 -m core.hist_data --symbols BTC,ETH,SOL,DOGE --days 365 --interval 1m > ~/hist-download.log 2>&1 &
tail -f ~/hist-download.log          # خروجی زنده (Ctrl+C فقط log را می‌بندد)
python3 -m core.hist_data --status   # وضعیت پوشش داده
# ⚠️ اگر ConnectionError دیدید: فقط همان فرمان را دوباره بزنید — ادامه می‌دهد (چیزی از دست نمی‌رود؛
#    کد جدید قطعی شبکه را با تلاش مجدد خودکار رد می‌کند و روزهای ناتمام در اجرای بعدی تکرار می‌شوند)

# ۱-ب) وارد کردن دادهٔ کندلی که **از قبل دارید** (CSV/JSON — تشخیص خودکار ستون/زمان/نماد):
python3 -m core.hist_data --import-file /مسیر/فایل/BTCUSDT_1h.csv --import-source bitunix_1h
#    (نماد از نام فایل تشخیص داده می‌شود؛ اگر نه: --import-symbol BTC ؛ چند فایل: با کاما جدا کنید)

# ۲) پیش‌آموزش + گزارش walk-forward (آموزش/آزمون جدا؛ بدون تغییر دیتابیس اصلی):
python3 -m core.hist_replay --symbols BTC --days 90   # اول اجرای آزمایشی سریع (اختیاری)
python3 -m core.hist_replay                            # اجرای کامل (شب‌هنگام؛ پیشرفت چاپ می‌شود)
#    گزارش: ../analysis/hist-training-report.md  و  data/history/replay-report.json

# ۳) فقط وقتی از گزارش مطمئن شدید — اعمال وزن‌های پیشنهادی (با ردیف weight_log):
# python3 -m core.hist_replay --apply
```

**ارسال داده به گیت‌هاب (برای تحلیل نهایی):** دیتابیس‌ها هرگز commit نمی‌شوند؛ به‌صورت **Release** آپلود می‌شوند:
```bash
pkg install gh && gh auth login   # فقط یک‌بار
gzip -k ~/futures-scalp-lab-v2-2-/hyperflow-desk/data/history/history.sqlite3
gh release create hist-data-v1 ~/futures-scalp-lab-v2-2-/hyperflow-desk/data/history/history.sqlite3.gz \
  ~/futures-scalp-lab-v2-2-/hyperflow-desk/data/history/replay-report.json \
  -R Hadi111-php/futures-scalp-lab-v2-2- --title "دادهٔ تاریخی یک‌ساله" --notes "کندل ۱ دقیقه BTC/ETH/SOL/DOGE"
```

## یادآوری ایمنی
- حالت PAPER = شبیه‌سازی؛ سود/زیان واقعی نیست.
- برای LIVE حتماً مستندات راهنمای کاربر (`analysis/hyperflow-desk-user-guide.md` بخش تنظیمات) را بخوانید؛ سقف‌های سخت سمت سرور (۲۰ USDT مارجین، ۵× اهرم، ۲۵ USDT زیان روزانه) قابل دور زدن نیستند.
- مغز سوم (Brain_C) فقط رصد است و هرگز سفارش نمی‌دهد.
