# 📱 اجرای «فال شفاف» روی Termux (اندروید)

راهنمای کامل نصب، اجرای خودکار و مدیریت سرویس روی گوشی — بدون Docker، بدون Node، بدون روت.

---

## ⚡ نصب (سه راه — هر کدام کار کرد، همان)

### راه ۱ — یک خط (خودش کلون می‌کند)

```bash
curl -fsSL https://raw.githubusercontent.com/Hadi111-php/_trade_ai_/arena/4eb95eea-trade-ai/my_project/apps/fortune-shafaf/scripts/termux/get.sh | bash
```

### راه ۲ — اگر مخزن را از قبل داری (توصیه‌شده)

```bash
cd ~/_trade_ai_/my_project/apps/fortune-shafaf
bash termux-setup.sh
```

این نسخه **خودش `PATH` را درست می‌کند**، `shafaf` را قابل استفاده می‌کند و
در پایان سرویس را روشن می‌کند. اگر قبلاً خطای `shafaf: command not found` گرفتی،
همین دستور مشکل را حل می‌کند.

### راه ۳ — بدون هیچ نصبی

```bash
cd ~/_trade_ai_/my_project/apps/fortune-shafaf
bash scripts/termux/run.sh start
```

---

## 🩹 «shafaf: command not found» — چرا و چه کنم؟

این خطا یعنی **دستور نصب نشده** یا **مسیرش در PATH نیست**. سه احتمال:

| علت | نشانه | راه‌حل |
|---|---|---|
| نصب وسط کار قطع شد (اینترنت/pip/pkg) | `install.sh` هیچ پیام «نصب تمام شد» نداد | همان دستور نصب را **دوباره** بزن (ادامه می‌دهد) |
| `~/.local/bin` در PATH نیست | فایل هست ولی پیدا نمی‌شود | `export PATH="$HOME/.local/bin:$PATH"` |
| نسخهٔ قدیمی نصب‌کننده | قبل از ۰.۲.۱ نصب کرده‌ای | `git pull` و بعد `bash termux-setup.sh` |

**همیشه این کار می‌کند (بدون PATH):**

```bash
cd ~/_trade_ai_/my_project/apps/fortune-shafaf
./shafaf start          # یا: bash scripts/termux/run.sh start
```

**تشخیص خودکار:**

```bash
cd ~/_trade_ai_/my_project/apps/fortune-shafaf
bash scripts/termux/doctor.sh --fix
```

خروجی نمونه:

```
🩺 خودآزمایی فال شفاف
  ✓ Termux 0.118.0 · aarch64
  ✓ پایتون: Python 3.11.x
  ✗ دستور shafaf در PATH نیست (همان «command not found»)
  ! اما اینجا هست: /data/data/com.termux/files/usr/bin/shafaf
  ! ~/.local/bin در PATH نیست
   1) export PATH="$HOME/.local/bin:$PATH"
   2) bash .../install.sh   # دوباره نصب
```

> در نسخهٔ ۰.۲.۱ نصب‌کننده طوری بازنویسی شد که **اول دستورها را نصب می‌کند** و
> اگر `pkg` یا `pip` شکست بخورد، **بقیهٔ مراحل ادامه می‌دهد**. پس اگر یک بار
> نصب نیمه‌کاره شد، اجرای دوباره همان اسکریپت کافی است.

## 📦 پیش‌نیاز: نصب Termux

- از **F-Droid** نصب کن: <https://f-droid.org/packages/com.termux/>
  (نسخهٔ Google Play قدیمی است و `pkg` را خراب می‌کند.)
- اگر `pkg update` خطای SSL داد:
  ```bash
  termux-change-repo     # آینهٔ اصلی یا Grimler را انتخاب کن
  pkg update && pkg upgrade
  ```

---

## 🧰 چه چیزی نصب می‌شود؟

`install.sh` این کارها را خودکار انجام می‌دهد:

| مرحله | کار |
|---|---|
| ۱ | بررسی Termux / لینوکس + نصب `python`, `git`, `curl` با `pkg` |
| ۲ | ساخت `.venv` و نصب وابستگی‌های **سبک** (`requirements-termux.txt`) |
| ۳ | ساخت `.env` با `ADMIN_TOKEN` تصادفی و `DATABASE_URL` در `~/.shafaf/shafaf.db` |
| ۴ | seed: ۷۸ کارت تاروت + ۷ مقاله + ۸ ماژول پیش‌فرض |
| ۵ | نصب دستورها: `shafaf`, `shafaf-menu`, `shafaf-start`, `shafaf-stop`, `shafaf-logs`, `shafaf-backup` |
| ۶ | (اختیاری) اجرای خودکار پس از بوت با `--boot` یا نگهبان با `--cron` |

### گزینه‌های نصب

```bash
bash scripts/termux/install.sh --help

  --no-deps      پکیج‌های سیستم را نصب نکن (اگر از قبل داری)
  --force        همه‌چیز را از نو بساز (venv و .env پاک می‌شوند)
  --boot         اجرای خودکار پس از روشن شدن گوشی (termux-boot)
  --cron         نگهبان با cron (هر ۵ دقیقه چک می‌کند)
  --port 8090    پورت دلخواه
```

---

## 🎛️ دستورهای روزمره

| دستور | کار |
|---|---|
| `shafaf start` | روشن کردن سرویس در پس‌زمینه (با `nohup` + `setsid`) |
| `shafaf stop` | خاموش کردن |
| `shafaf restart` | ری‌استارت |
| `shafaf status` | وضعیت + آدرس محلی/شبکه + خلاصهٔ سلامت |
| `shafaf logs -f` | دیدن لاگ زنده |
| `shafaf url` | آدرس‌های قابل باز کردن (لوکال + وای‌فای) |
| `shafaf token` | نمایش توکن ادمین |
| `shafaf ensure` | «اگر خاموش بود، روشن کن» (برای cron) |
| `shafaf doctor` | 🩺 خودآزمایی: PATH، وابستگی‌ها، فایل‌ها، پورت، سلامت |
| `shafaf doctor --fix` | همان + تلاش خودکار برای رفع |
| `shafaf version` | نسخه |
| `shafaf-menu` | منوی تعاملی کامل با ۱۱ گزینه |

### منوی تعاملی

```bash
shafaf-menu
```

```
  1) ▶ اجرا / روشن کردن          7) 🔑 دیدن توکن ادمین
  2) ■ توقف                      8) 🧪 اجرای تست‌ها
  3) ↻ ری‌استارت                 9) 💾 پشتیبان‌گیری
  4) ℹ وضعیت + آدرس             10) 🔄 به‌روزرسانی از گیت
  5) 📜 لاگ زنده                11) 📱 راهنمای اجرای خودکار
  6) 🔗 باز کردن در مرورگر       0) ✕ خروج
```

---

## 🔁 اجرای خودکار

### روش ۱ — پس از روشن شدن گوشی (`termux-boot`)

```bash
bash scripts/termux/install.sh --boot
```

چه می‌کند:
1. `termux-boot` را نصب می‌کند.
2. فایل `~/.termux/boot/10-shafaf.sh` را می‌سازد که `termux-wake-lock` می‌گیرد و سرویس را بالا می‌آورد.
3. **تو باید یک بار** اپ `termux:boot` را از F-Droid نصب و باز کنی تا اسکریپت‌های بوت اجرا شوند.

### روش ۲ — نگهبان با cron (اگر گوشی سرویس را کشت)

```bash
bash scripts/termux/install.sh --cron
```

هر ۵ دقیقه `shafaf ensure` اجرا می‌شود؛ اگر سرویس خوابیده باشد، بلندش می‌کند.
cron را باید یک بار در Termux روشن کنی: `crond`

### روش ۳ — حلقهٔ نگهبان بدون cron

```bash
bash scripts/termux/watchdog.sh --loop
```
(هر ۶۰ ثانیه چک می‌کند؛ در پس‌زمینه: `nohup ... &`)

### روش ۴ — از داخل خود اپ (روی گوشی)

اگر اپ را باز کرده‌ای و می‌خواهی سرویس همیشه بالا بماند، در Termux:

```bash
termux-wake-lock
```

و در اندروید: **Settings → Apps → Termux → Battery → Unrestricted**
(روی شیائومی/سامسونگ: Autostart را هم روشن کن)

### روش ۵ — کار با Tasker / MacroDroid

در Tasker یک پروفایل «Event → Device Boot» بساز و این دستور را در Termux اجرا کن:

```bash
bash ~/_trade_ai_/my_project/apps/fortune-shafaf/scripts/termux/service.sh start --no-open
```

---

## 🌐 دسترسی از گوشی/تبلت دیگر در وای‌فای

سرویس روی `0.0.0.0` گوش می‌دهد، پس آدرس شبکه را از `shafaf status` بردار:

```bash
shafaf url
# http://127.0.0.1:8000
# http://192.168.1.42:8000   ← این را در مرورگر دستگاه دیگر باز کن
```

اگر باز نشد: فایروال اندروید یا «AP isolation» روتر را چک کن.

### دسترسی از اینترنت (اختیاری)

Caddy یا Cloudflare Tunnel روی همان گوشی:

```bash
pkg install cloudflared
cloudflared tunnel --url http://127.0.0.1:8000
```

یا با Caddy یک دامنه و HTTPS:

```bash
pkg install caddy
caddy reverse-proxy --from shafaf.example.com --to 127.0.0.1:8000
```

> ⚠️ اگر روی اینترنت باز می‌کنی، حتماً `COOKIE_SECURE=1` را در `.env` بگذار و `ADMIN_TOKEN` را عوض کن.

---

## 💾 پشتیبان‌گیری و بازگردانی

```bash
shafaf-backup                 # نسخهٔ پشتیبان در ~/.shafaf/backups (۱۰ نسخهٔ آخر نگه داشته می‌شود)
shafaf-backup --list          # فهرست
shafaf-backup --restore FILE  # بازگردانی
```

انتقال به کامپیوتر:

```bash
termux-setup-storage
cp ~/.shafaf/backups/*.gz /sdcard/Download/
```

---

## 🔄 به‌روزرسانی

```bash
shafaf-menu      # گزینهٔ ۱۰
# یا:
cd ~/_trade_ai_ && git pull --ff-only
shafaf restart
```

---

## 🧪 تست‌ها روی گوشی

```bash
cd ~/_trade_ai_/my_project/apps/fortune-shafaf/backend
source ../.venv/bin/activate
pip install pytest
cd .. && cd backend && python -m pytest -q
```

(روی گوشی تست e2e با Playwright اجرا نمی‌شود؛ آن مخصوص CI است.)

---

## 🩺 عیب‌یابی

| مشکل | علت | راه‌حل |
|---|---|---|
| `pkg update` خطای SSL | آینهٔ قدیمی | `termux-change-repo` |
| `pip install` روی cryptography گیر می‌کند | کامپایل Rust | از `requirements-termux.txt` استفاده کن (خودکار) |
| سرویس بعد از بستن ترمینال می‌خوابد | اندروید kill می‌کند | `termux-wake-lock` + Battery: Unrestricted |
| `Address already in use` | پورت اشغال | `PORT=8090 shafaf start` |
| `shafaf: command not found` | PATH یا نصب نیمه‌کاره | `bash termux-setup.sh` یا `./shafaf start` (بخش بالا) |
| نصب در `pkg install` گیر می‌کند | آینه/شبکه | `--no-deps` بزن و بقیه را دستی: `pkg install python git curl` |
| صفحه سفید در مرورگر | `bundle.js` نیست | `bash backend/static/build.sh` (نیازمند Node) یا `git pull` |
| `ModuleNotFoundError: astronomy` | نصب ناقص | `source .venv/bin/activate && pip install astronomy-engine` |
| لاگ را کجا ببینم | — | `shafaf logs -f` یا `~/.shafaf/logs/shafaf.log` |

### مسیرهای مهم

```
~/.shafaf/shafaf.db          ← دیتابیس
~/.shafaf/logs/shafaf.log    ← لاگ سرویس
~/.shafaf/port               ← پورت ذخیره‌شده
~/.shafaf/shafaf.pid         ← PID سرویس
~/_trade_ai_/my_project/apps/fortune-shafaf/.env   ← تنظیمات و توکن ادمین
```

---

## 🔐 امنیت روی گوشی

1. `ADMIN_TOKEN` را از `.env` بردار و در پنل (`/#/admin`) استفاده کن.
2. اگر فقط روی خودِ گوشی استفاده می‌کنی، هیچ درگاهی را در روتر باز نکن.
3. برای دسترسی از اینترنت: حتماً `COOKIE_SECURE=1` + HTTPS (Caddy/Cloudflare).
4. `chmod 600 .env` (خودکار انجام شده است).
5. هرگز `.env` یا `shafaf.db` را در گیت/چت نفرست.

---

## 🔁 CI اسکریپت‌های ترموکس

هر push که به پوشهٔ این اپ بخورد، job «اسکریپت‌های ترموکس» در
`.github/workflows/fortune-shafaf-ci.yml` اجرا می‌شود و این‌ها را واقعاً تست می‌کند:

1. `bash -n` روی همهٔ اسکریپت‌ها (شامل `termux-setup.sh` و `run.sh`)
2. `shellcheck -S error` (خطاهای واقعی، نه هشدارهای سلیقه‌ای)
3. **نصب کامل در یک محیط تمیز** با `HOME` و `PREFIX` قلابی و `TERMUX_VERSION=0.118.0`،
   بعد بررسی اینکه wrapper ساخته شده و `doctor.sh` بدون خطا تمام می‌شود

یعنی اگر روزی نصب‌کننده دوباره نصفه‌کاره شود، CI قبل از رسیدن به گوشی تو قرمز می‌شود.
