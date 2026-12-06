# راه‌اندازی روی Termux (آندروید)

Termux یک لینوکس کامپила (community) روی گوشی است. موتور پایتون سکالپ‌لب بدون
آینه (pip/numpy) روی آن اجرا می‌شود.

## ۱. نصب Termux

- دانلود از [F-Droid](https://f-droid.org/packages/com.termux/) (Google Play نسخه‌ی قدیمی دارد).
- باز کردن Termux.

## ۲. نصب ابزار

```bash
pkg update && pkg upgrade
pkg install python git
```

## ۳. کلون مخزن

```bash
git clone https://github.com/Hadi111-php/_trade_ai_.git
cd _trade_ai_/my_project/apps/futures-scalp-lab
```

## ۴. خودآزمایی + اجرا

```bash
python3 -m scalplab selftest
python3 -m scalplab trader --data synthetic --symbol BTCUSDT --tf 1m --max-ticks 1500 --run-id trader-demo-1
```

## ۵. اجرای زنده (فقط اگر اینترنت گوشی دسترسی به Binance/Bybit دارد)

```bash
python3 -m scalplab trader --data binance --symbol BTCUSDT --tf 1m --interval 5 --forever
```

## ۶. پنل جابه‌جایی فایل بین Termux و حافظهٔ گوشی

این پنل روی خود گوشی اجرا می‌شود؛ دسترسی فایل از یک سایت/Vercel یا دستگاه دیگر
ممکن نیست. مجوز ذخیره‌سازی را در Termux فعال کن و Node.js را نصب کن:

```bash
termux-setup-storage
# پیام Android را تأیید کن، سپس:
pkg install nodejs
cd ~/_trade_ai_/my_project/apps/futures-pwa
npm install
npm start
```

اگر ریپو را جای دیگری کلون کردی، به‌جای `cd` بالا مسیر واقعی پوشهٔ
`my_project/apps/futures-pwa` را بنویس. سرور در پورت 8787 بالا می‌آید؛ مرورگر
همان گوشی را باز کن و وارد `http://127.0.0.1:8787` شو، سپس تب «فایل‌های گوشی و
Termux» را بزن. پنل Termux Home را در یک سمت و حافظهٔ مشترک/Downloads را در سمت
دیگر نشان می‌دهد. لمس کوتاه پوشه آن را باز می‌کند؛ برای انتخاب پوشه لمس را حدود
نیم‌ثانیه نگه‌دار. فایل با لمس انتخاب می‌شود. سپس «کپی به پنل مقابل» یا «انتقال
به پنل مقابل» را بزن؛ فایل مقصد همنام بازنویسی نمی‌شود.

Termux باید هنگام استفاده از پنل مرورگر در حال اجرا باشد؛ برای توقف، در ترمینال
`Ctrl+C` بزن. Android ممکن است دسترسی پوشه‌های خاص را محدود کند؛ پنل فقط Termux
Home و مسیرهای Storage که مجوزشان داده شده را نمایش می‌دهد. برای نصب APK مستقل
روی گوشی دیگر، لازم نیست Termux نصب شود؛ APK از انتخاب‌گر پوشهٔ Android استفاده
می‌کند و به‌جای Home خصوصی Termux، فقط پوشه‌هایی را می‌بیند که کاربر در خود APK
صریحاً انتخاب کرده است. ساخت و دانلود APK آزمایشی در README مربوط به futures-pwa
توضیح داده شده است.

## ۷. keep-alive background

برای اجرای بلندمدت در پس‌زمینه:

```bash
nohup python3 -m scalplab trader --data binance --symbol BTCUSDT --tf 1m --interval 5 --forever > scalp.log 2>&1 &
```

Stop: `kill %1` یا `pkill -f scalplab`.
