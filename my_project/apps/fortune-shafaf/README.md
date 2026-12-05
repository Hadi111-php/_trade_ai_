# 🎲 فال شفاف — Fortune Shafaf  ·  v0.2.1

[![CI](https://github.com/Hadi111-php/_trade_ai_/actions/workflows/fortune-shafaf-ci.yml/badge.svg?branch=main)](https://github.com/Hadi111-php/_trade_ai_/actions/workflows/fortune-shafaf-ci.yml)
[![codecov](https://codecov.io/gh/Hadi111-php/_trade_ai_/branch/main/graph/badge.svg?flag=fortune-shafaf)](https://codecov.io/gh/Hadi111-php/_trade_ai_)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)](#)


> **جدید در ۰.۲:** حساب کاربری (نام، فامیل، نام مادر، تاریخ تولد شمسی)، داشبورد کامل
> گزارش‌ها در پنل خود کاربر، **سیستم ماژولار پارامتریک** (ادمین بدون کدنویسی ماژول می‌سازد)
> و **متن‌های متفاوت برای هر نفر** با ۶ سبک و بانک جمله‌های گسترده.

> **پلتفرم سرگرمی فال و طالع‌بینی شفاف** — بدون ترس‌فروشی، بدون پیش‌بینی قطعی، بدون هیچ مسیر پرداختی.
> همراه با بخش آموزش ضدکلاهبرداری و ارجاع به متخصص در تصمیم‌های جدی.

هر صفحه یک بنر ثابت دارد: **«🎲 محتوای سرگرمی — نه مشاوره تخصصی»**

---

## ✅ چه چیزی آماده است

| # | ویژگی | وضعیت |
|---|---|---|
| 1 | لندینگ + بنر سرگرمی روی همهٔ صفحات | ✅ |
| 2 | فال روزانه (seed قطعی، بدون AI، بدون ذخیرهٔ داده) | ✅ |
| 3 | تاروت ۳ کارتی / ۱ کارتی / بله-خیر با ۷۸ کارت RWS | ✅ |
| 4 | عددشناسی فیثاغورثی + کلدانی (۶ عدد) | ✅ |
| 5 | ابجد صغیر + کبیر با پشتیبانی کامل حروف فارسی | ✅ |
| 6 | طالع‌بینی: برج خورشید/ماه، طالع، ۱۰ سیاره، جنبه‌ها | ✅ |
| 7 | زودیاک چینی (گان‌ژی، مبنای لی‌چون) | ✅ |
| 8 | ۷ مقالهٔ آموزش ضدکلاهبرداری | ✅ |
| 9 | فرم گزارش ناشناس (بدون هیچ شناسه) | ✅ |
| 10 | ربات تلگرام (فال روزانه + تاروت + آموزش) | ✅ |
| 11 | داشبورد ادمین (گزارش‌ها + flagged logs) | ✅ API |
| 12 | PWA آفلاین + manifest + service worker | ✅ |
| 13 | ۹۳ تست unit/API + ۶ تست E2E | ✅ |
| 14 | Docker Compose (API + PostgreSQL، اختیاری: bot، redis) | ✅ |
| 15 | CI با GitHub Actions (lint + test + e2e) | ✅ |
| 16 | ثبت‌نام: نام، فامیل، **نام مادر**، تاریخ تولد **شمسی** (+تبدیل خودکار به میلادی)، رمز | ✅ |
| 17 | داشبورد کاربر: آمار، تاریخچه، جزئیات، ستاره، حذف، **متـن تازه**، خروجی JSON، خط زمان | ✅ |
| 18 | سیستم **ماژولار پارامتریک**: ادمین ماژول می‌سازد (فیلد + موتور + تنظیمات) | ✅ |
| 19 | پنل ادمین: آمار، CRUD ماژول، پیش‌نمایش، کاربران، گزارش‌ها، ارتقا با توکن | ✅ |
| 20 | **تنوع متن**: ۶ سبک × ۵ بانک جمله × ۸ مضمون + seed اختصاصی هر نفر | ✅ |
| 21 | **نصب خودکار Termux**: `get.sh` / `install.sh` + سرویس + منو + watchdog + bکاپ + بوت | ✅ |

---

## 🚀 اجرا در ۳۰ ثانیه (بدون Docker)

```bash
cd my_project/apps/fortune-shafaf/backend

python3 -m venv .venv && source .venv/bin/activate   # ویندوز: .venv\Scripts\activate
pip install -r requirements.txt

python scripts/seed.py          # ۷۸ کارت تاروت + ۷ مقاله در دیتابیس
uvicorn app.main:app --reload --port 8000
```

| آدرس | چیست |
|---|---|
| http://127.0.0.1:8000/ | وب‌اپ (PWA) |
| http://127.0.0.1:8000/docs | مستندات OpenAPI (Swagger) |
| http://127.0.0.1:8000/openapi.json | قرارداد API |
| http://127.0.0.1:8000/api/health | سلامت + موتور فعال |

### 📱 اجرا روی اندروید (Termux) — یک خط

```bash
curl -fsSL https://raw.githubusercontent.com/Hadi111-php/_trade_ai_/arena/4eb95eea-trade-ai/my_project/apps/fortune-shafaf/scripts/termux/get.sh | bash
shafaf start          # سایت روی http://127.0.0.1:8000 بالا می‌آید
shafaf-menu           # منوی تعاملی: اجرا/توقف/لاگ/بکاپ/به‌روزرسانی
shafaf doctor         # 🩺 اگر «command not found» گرفتی، این را بزن
```

اگر مخزن را از قبل داری، مطمئن‌ترین راه (خودش PATH را درست می‌کند و سرویس را روشن می‌کند):

```bash
cd my_project/apps/fortune-shafaf && bash termux-setup.sh
```

نصب‌کننده خودش `pkg install python git`، virtualenv سبک (بدون کامپایل native)،
`.env` با توکن تصادفی، seed دیتابیس و اسکریپت‌های سرویس را انجام می‌دهد.
اجرای خودکار پس از بوت: `bash scripts/termux/install.sh --boot` · نگهبان: `--cron`
📖 راهنمای کامل: [`docs/TERMUX.md`](docs/TERMUX.md)

### اجرا با Docker Compose (API + PostgreSQL)

```bash
cd my_project/apps/fortune-shafaf
cp .env.example .env            # ADMIN_TOKEN را عوض کن
docker compose up --build       # api روی :8000 ، db روی :5432
docker compose --profile bot up -d   # ربات تلگرام (نیازمند TELEGRAM_BOT_TOKEN)
```

---

## 🧪 تست

```bash
cd backend
pytest -q                       # ۱۶۰ تست: موتورها، تقویم شمسی، احراز هویت، ماژول‌ها، API
pytest --cov=app --cov-report=term-missing   # همان تست‌ها + کاورج
ruff check app tests            # lint

# E2E (نیازمند مرورگر):
pip install playwright pytest && python -m playwright install chromium
uvicorn app.main:app --port 8000 &
BASE_URL=http://127.0.0.1:8000 pytest ../e2e -v
```

پوشش تست‌ها:

```
tests/test_abjad.py           جدول کبیر/صغیر، ساقط بودن پ،چ،ژ،گ، اعراب، اعداد اصلی
tests/test_numerology.py      جدول فیثاغورثی و کلدانی، Life Path، اعداد اصلی، حروف صدادار
tests/test_tarot_daily.py     ۷۸ کارت، یکتا بودن، جهت کارت، قطعی بودن فال روزانه، نبود جملهٔ ترسناک
tests/test_astro_zodiac.py    مرزهای ۱۲ برج، زودیاک چینی و لی‌چون، موقعیت خورشید، طالع، orb
tests/test_guardrails.py      بحران روانی، تصمیم جدی، درخواست طلسم، پاکسازی خروجی
tests/test_api.py             همهٔ endpointها + معیارهای پذیرش
tests/test_bot.py             منطق ربات بدون شبکه
tests/test_jalali.py          تبدیل شمسی↔میلادی، کبیسه‌ها، ۱۱٬۵۰۰ تبدیل رفت‌وبرگشت
tests/test_auth.py            ثبت‌نام با تاریخ شمسی، ورود، قفل، تغییر رمز، حذف حساب
tests/test_modules.py         اعتبارسنجی فیلد پارامتریک، اجرای ماژول، تنوع متن، CRUD ادمین
```

### 📈 کاورج و Codecov

| چه چیزی | کجا |
|---|---|
| وضعیت لینت/تست/کاورج | [![CI](https://github.com/Hadi111-php/_trade_ai_/actions/workflows/fortune-shafaf-ci.yml/badge.svg)](https://github.com/Hadi111-php/_trade_ai_/actions/workflows/fortune-shafaf-ci.yml) |
| درصد پوشش | [![codecov](https://codecov.io/gh/Hadi111-php/_trade_ai_/branch/main/graph/badge.svg?flag=fortune-shafaf)](https://codecov.io/gh/Hadi111-php/_trade_ai_) |
| فایل تنظیمات Codecov | `codecov.yml` (ریشهٔ ریپو) |
| گردش‌کار | `.github/workflows/fortune-shafaf-ci.yml` |

- کاورج فعلی: **~۸۱٪** روی `app/` (۲۲۴۹ خط، ۴۳۶ خط پوشش‌نداده).
- CI در هر push/PR فایل `coverage.xml` را می‌سازد، به Codecov می‌فرستد و به‌عنوان artifact نگه می‌دارد.
- آستانه‌ها عمداً `informational` هستند تا کاورج مانع merge نشود، ولی افت پوشش در PR دیده شود.
- ریپوی خصوصی؟ فقط `CODECOV_TOKEN` را در Settings → Secrets → Actions بگذار؛ برای ریپوی عمومی نیازی نیست.
- خطا در آپلود هرگز کل CI را قرمز نمی‌کند (`fail_ci_if_error: false`).

**فعال‌سازی یک‌بارهٔ Codecov (کاربر):** در [codecov.io](https://codecov.io) با گیت‌هاب وارد شو،
ریپوی `_trade_ai_` را فعال کن. برای ریپوی عمومی همین کافی است؛ برای خصوصی
`CODECOV_TOKEN` را در Settings → Secrets → Actions بگذار. تا وقتی این کار انجام نشده،
آپلود بی‌صدا رد می‌شود (CI سبز می‌ماند) و بج درصد پوشش خالی است.

**بج CI** به شاخهٔ `main` اشاره می‌کند؛ روی شاخهٔ کاری فعلی، نتیجهٔ زنده را در تب
[Actions](https://github.com/Hadi111-php/_trade_ai_/actions) ببین (همین حالا: هر ۳ job سبز).

---

## 👤 حساب کاربری و تاریخ شمسی

ثبت‌نام فقط با این‌ها انجام می‌شود: **نام، نام خانوادگی، نام مادر، تاریخ تولد شمسی، نام کاربری، رمز**.

- تاریخ تولد در فرم با سه انتخاب (سال/ماه/روز) شمسی وارد می‌شود و **در همان لحظه** معادل میلادی
  زیرش نمایش داده می‌شود: `✓ ۲۱ بهمن ۱۳۶۸ = ۱۹۹۰-۰۲-۱۰ میلادی`
- تبدیل در سرور با الگوریتم جلالی (پرتُ `jalaali-js`) انجام می‌شود، نه کتابخانهٔ خارجی.
  صحت با **۱۱٬۵۰۰+ تبدیل رفت‌وبرگشت** و تاریخ‌های مرجع (نوروز ۱۴۰۳/۱۴۰۴، انقلاب ۵۷) تست شده.
- رمز عبور با **scrypt** هش می‌شود؛ توکن نشست در کوکی `HttpOnly` و در دیتابیس فقط هش آن.
- مسیرها: `/api/auth/register`, `/login`, `/logout`, `/me`, `/password`, `DELETE /me`

## 📊 داشبورد کاربر

`/#/dashboard` — همه‌چیز زیر نظر خود کاربر:

| بخش | توضیح |
|---|---|
| کارت‌های آمار | تعداد گزارش‌ها، ۷ روز اخیر، علاقه‌مندی، ماژول‌های استفاده‌شده |
| نمودار فعالیت | ۷ روز اخیر با تاریخ شمسی |
| کارت پروفایل | نام، تاریخ تولد شمسی، سن، سبک متن، نام کاربری |
| تاریخچهٔ گزارش‌ها | جستجو، فیلتر ماژول، فقط علاقه‌مندی، باز کردن، **متن تازه**، ستاره، حذف |
| جزئیات گزارش | متن کامل + اعداد محاسبه‌شده + کارت‌های تاروت + خروجی JSON |
| خط زمان | `/#/timeline` — همهٔ فعالیت‌ها با تاریخ شمسی |

API: `/api/dashboard/reports`, `/reports/{id}`, `/reports/{id}/regenerate`, `/reports/{id}/export`,
`/dashboard/summary`, `/dashboard/timeline`

## 🧩 سیستم ماژولار پارامتریک

**فلسفه:** ادمین باید بتواند هر امکان تازه‌ای را بدون نوشتن کد اضافه کند.

### چطور کار می‌کند؟
1. ادمین در `/#/admin` → تب «ماژول جدید» یک ماژول می‌سازد.
2. برای ماژول، **فیلدها** را با نوع و برچسب تعریف می‌کند:

| نوع فیلد | توضیح |
|---|---|
| `text`, `longtext` | متن کوتاه/بلند |
| `number`, `range` | عدد آزاد یا اسلایدر با min/max |
| `date_jalali` | **تاریخ شمسی** (خودکار به میلادی تبدیل می‌شود) |
| `date_gregorian`, `time` | تاریخ میلادی و ساعت |
| `select`, `multiselect` | گزینه‌های دلخواه |
| `checkbox` | تیک |

3. یکی از **موتورهای محاسباتی** را انتخاب می‌کند:

```
full_profile   → ابجد + عددشناسی + برج + چینی (یک گزارش کامل)
abjad          → ابجد صغیر و کبیر
numerology     → فیثاغورثی / کلدانی
tarot          → ۱ یا ۳ کارت (RWS)
astro          → چارت نجومی: ۱۰ سیاره + طالع + جنبه‌ها
zodiac_pair    → برج غربی + زودیاک چینی
chinese        → زودیاک چینی (گان‌ژی/لی‌چون)
compatibility  → هم‌خوانی سرگرمی دو نام
daily_personal → فال روزانهٔ شخصی‌شده
```

4. کاربر ماژول را در `/#/modules` می‌بیند، فیلدها را پر می‌کند و گزارش می‌گیرد.

### پارامترها
- `enabled` — روشن/خاموش
- `guest_allowed` — مهمان هم می‌تواند استفاده کند یا نه
- `sort_order` — ترتیب نمایش
- `config` — JSON آزاد (مثلاً `{"system":"chaldean","intro":"...","warning":"..."}`)
- `icon`, `category`, `description` — ظاهر

### افزودن موتور تازه (برای توسعه‌دهنده)
فقط یک تابع با امضای `compute(inputs, config) -> {facts, numbers, data}` در
`app/engines/registry.py` بنویس و در دیکشنری `ENGINES` ثبت کن. ماژول‌های موجود همان لحظه
می‌توانند آن موتور را انتخاب کنند.

## ✍️ تنوع متن — هیچ دو گزارشی یکسان نیستند

سه لایه تنوع:

1. **seed شخصی**: `blake2b(نام + تاریخ تولد + نام مادر + ماژول + شناسهٔ حساب)`
   → هر نفر دنیای جمله‌های خودش را دارد.
2. **salt اجرا**: شمارهٔ اجرای همان ماژول برای همان کاربر → **هر بار متن تازه** با کارت «یک نسخهٔ متنی دیگر».
3. **۶ سبک × ۵ بانک جمله**:
   - سبک‌ها: شاعرانه، گرم، بازیگوش، کوتاه، روایت‌گونه، کاربردی
   - بانک‌ها: ۳۰ جملهٔ شروع + ۲۴ مضمون + ۱۸ جملهٔ پایانی + ۶ سؤال تأمل
   - مضمون با اعداد محاسبه‌شده هم‌خوان می‌شود (مثلاً مسیر زندگی ۸ → مضمون «صبر/پایداری»)

نتیجه در تست: `unique_ratio = 1.0` برای ۳۰۰ گزارش، و ۱۰۰٪ متن یکتا در ۶ اجرای پیاپی یک کاربر.

کاربر می‌تواند سبک را در پروفایل قفل کند (`style_pref`) یا هر بار دستی انتخاب کند.

---

## 🧠 معماری

```
                    ┌──────────────────────────────┐
  مرورگر (PWA) ───► │  FastAPI  (app/main.py)      │
                    │  /api/fortune/*              │
                    │  /api/astrology/*            │
                    │  /api/education/*            │
                    │  /api/report (بی‌نام)        │
                    └───────┬──────────────┬───────┘
                            │              │
        ┌───────────────────┘              └───────────────────┐
        ▼                                                      ▼
  Engines (فقط ریاضیات، بدون جادو)                     Core
  ├─ abjad.py        ابجد صغیر/کبیر                ├─ guardrails.py  ← گاردریل
  ├─ numerology.py   فیثاغورثی + کلدانی            ├─ ai.py          ← AI اختیاری
  ├─ tarot.py        ۷۸ کارت + secrets.choice      ├─ db.py          ← SQLAlchemy
  ├─ zodiac.py       ۱۲ برج                        └─ texts.py       ← متن فارسی
  ├─ chinese.py      lunar_python / گان‌ژی
  ├─ astro.py        astronomy-engine → libephemeris
  └─ daily.py        seed قطعی روزانه

  telegram-bot ──► همان engines (بدون شبکه، بدون DB)
```

---

## 📚 منابع داده و فرمول‌ها

### ابجد
جدول کبیر از ترتیب کلاسیک (ابجد هوز حطي كلمن سعفص قرشت ثخذ ضظغ) و جدول صغیر بر همان مبنا.
**پ، چ، ژ، گ ساقط (۰)** — طبق پاسخ رسمی پایگاه حوزه، و در تست قفل شده است.
هم‌ارزش‌سازی: `ی/ي/ئ/ى`، `ک/ك`، `ه/ة/ۀ`، `ا/أ/إ/آ`.

### عددشناسی
| عدد | فرمول |
|---|---|
| Life Path | مجموع همهٔ ارقام `DDMMYYYY` |
| Expression | مجموع همهٔ حروف نام |
| Soul Urge | فقط حروف صدادار (A E I O U) |
| Personality | فقط حروف بی‌صدا |
| Attitude | روز + ماه |
| Maturity | Life Path + Expression |

اعداد اصلی **۱۱، ۲۲، ۳۳** هرگز کاهش نمی‌یابند. نام فارسی به‌صورت تقریبی به لاتین نگاشت می‌شود.

### تاروت
دیتاست: **Tarot card data by Taro's Tarot**، CC BY 4.0 (۷۸ کارت با معانی upright/reversed، کلیدواژه، yes/no، عنصر، ارتباط نجومی).
تصاویر: اسکن دست **Rider-Waite-Smith 1909** (مالکیت عمومی).
انتخاب: `secrets.randbelow` — نه `random`.

### نجوم
لایهٔ ۱ (پیش‌فرض): **astronomy-engine** (MIT) — بدون نیاز به فایل جانبی، خطای حدود دقیقهٔ قوسی.
لایهٔ ۲ (اختیاری): **libephemeris** با فایل‌های JPL DE440 برای دقت بالاتر و ۲۵ سیستم خانه.
جنبه‌ها: Conjunction/Opposition orb ۸°، Trine/Square ۷°، Sextile ۵° — قابل تنظیم با `orb_scale`.

### زودیاک چینی
`lunar_python` → گان‌ژی سال با مبنای **لی‌چون** (دقیق برای متولدان ژانویه/فوریه).

---

## 🛡️ گاردریل‌ها (این‌ها ویژگی محصول‌اند)

1. **بحران روانی** → پاسخ سرگرمی داده نمی‌شود؛ پیام حمایتی + اورژانس اجتماعی ۱۲۳ / ۱۱۵.
2. **تصمیم جدی** (سلامت/مالی/حقوقی/خطر) → ارجاع به متخصص + پلیس فتا برای کلاهبرداری.
3. **درخواست طلسم / رفع بخت / فال قطعی** → رد صریح + لینک آموزش.
4. **خروجی AI** → `sanitize()` جملات قطعی/ترسناک را جایگزین می‌کند و به ۳ جمله محدود می‌کند.
5. **هیچ پرداختی** → نه درگاه، نه لینک، نه «فال خصوصی».
6. **بدون تهمت** → پرامپت سیستمی اشاره به فرد/کسب‌وکار خاص را ممنوع می‌کند.

پرامپت سیستمی اجباری در `app/core/guardrails.py::SAFE_MODE_PROMPT` است و در `DECISIONS.md` توضیح داده شده.

---

## 🔐 حریم خصوصی

| داده | چه می‌شود |
|---|---|
| تاریخ تولد / نام | بعد از محاسبه دور ریخته می‌شود؛ فقط **هش** ذخیره می‌شود |
| شناسهٔ ناشناس | در `localStorage` مرورگر، قابل حذف با یک دکمه |
| گزارش ناشناس | هیچ ستون شناسه‌ای ندارد؛ ایمیل/شماره/کارت/لینک از متن حذف می‌شود |
| فال روزانه | **هیچ درخواستی به سرویس AI نمی‌رود** |
| تحلیل ترافیک | پیشنهاد: Plausible (بدون کوکی) — در compose نیست |

---

## 📡 API — نمونه‌ها

```bash
# فال روزانه (بدون لاگین)
curl 'http://127.0.0.1:8000/api/fortune/daily'

# سه کارت تاروت
curl -X POST http://127.0.0.1:8000/api/fortune/tarot \
  -H 'Content-Type: application/json' -d '{"spread":"three"}'

# عددشناسی
curl -X POST http://127.0.0.1:8000/api/fortune/numerology \
  -H 'Content-Type: application/json' \
  -d '{"birth_date":"1990-02-10","full_name":"Ali Rezaei","system":"pythagorean"}'

# ابجد
curl -X POST http://127.0.0.1:8000/api/fortune/abjad \
  -H 'Content-Type: application/json' -d '{"name":"علی"}'

# چارت نجومی
curl -X POST http://127.0.0.1:8000/api/astrology/chart \
  -H 'Content-Type: application/json' \
  -d '{"birth_date":"1990-02-10","birth_time":"08:30","utc_offset":3.5,"lat":35.6892,"lon":51.389}'

# گزارش ناشناس
curl -X POST http://127.0.0.1:8000/api/report \
  -H 'Content-Type: application/json' \
  -d '{"category":"fear_selling","description":"گفت طلسم شده‌ای و باید پول بدهم."}'

# ادمین (نیازمند X-Admin-Token)
curl -H "X-Admin-Token: $ADMIN_TOKEN" http://127.0.0.1:8000/api/admin/reports
```

همهٔ پاسخ‌ها هدر `X-Entertainment-Only: true` و `X-Mode: entertainment` دارند.

---

## 🌍 استقرار

### Fly.io

```bash
cd my_project/apps/fortune-shafaf/backend
fly launch --no-deploy --name shafaf
fly postgres create --name shafaf-db && fly postgres attach shafaf-db
fly secrets set ADMIN_TOKEN=$(openssl rand -hex 24)
fly deploy
```

### Render / Railway

- **Build:** `pip install -r requirements.txt`
- **Start:** `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- **Health check:** `/api/health`
- **Env:** `DATABASE_URL` (Postgres add-on)، `ADMIN_TOKEN`، اختیاری `OPENAI_API_KEY`

### نکته
سرویس استاتیک (PWA) از همان FastAPI سرو می‌شود؛ نیازی به سرویس دوم نیست.

---

## 🤖 ربات تلگرام

```bash
export TELEGRAM_BOT_TOKEN=123:ABC
python bot/bot.py            # polling
```

دستورها: `/daily` `/tarot` `/learn` `/help`
هیچ شناسهٔ چت ذخیره نمی‌شود — فقط هش یک‌طرفه برای seed فال.

---

## 📁 ساختار

```
fortune-shafaf/
├── backend/
│   ├── app/
│   │   ├── main.py              # FastAPI + سرو PWA
│   │   ├── core/auth.py         # scrypt + کوکی HttpOnly + قفل ورود
│   │   ├── core/modules.py      # اعتبارسنجی پارامتریک + تولید گزارش
│   │   ├── schemas.py           # قرارداد API
│   │   ├── core/                # config, db, ai, guardrails, texts
│   │   ├── engines/             # abjad, numerology, tarot, zodiac, chinese, astro, daily,
│   │   │                        #   jalali (تقویم شمسی) · narrative (تنوع متن) · registry (موتورها)
│   │   ├── routers/             # auth, modules, dashboard, admin, fortune, astrology, education
│   │   ├── data/                # tarot_cards.json + education.py
│   │   └── static/              # PWA: index.html, bundle.js, js/*.js (سورس ماژولار), styles.css, sw.js
│   ├── scripts/
│   ├── seed.py
│   └── termux/                # نصب و اجرای خودکار روی اندروید
│       ├── get.sh             # یک خط: کلون + نصب
│       ├── install.sh         # نصب کامل (pkg، venv، env، seed، دستورها)
│       ├── service.sh         # start/stop/restart/status/logs/url/ensure/token
│       ├── menu.sh            # منوی تعاملی
│       ├── watchdog.sh        # نگهبان سرویس
│       └── backup.sh          # پشتیبان‌گیری/بازگردانی دیتابیس
│   ├── tests/                   # ۹۳ تست
│   ├── Dockerfile · requirements.txt · pyproject.toml
├── bot/                         # python-telegram-bot + test
├── e2e/                         # Playwright
├── docs/DEPLOY.md
├── docker-compose.yml · .env.example
├── DECISIONS.md                 # هر تصمیمی که در بریف نبود، با دلیل
└── README.md
```

---

## ⚖️ مجوز و اعتبار

- **کد:** MIT
- **دادهٔ کارت‌ها:** [Taro's Tarot](https://tarostarot.com/tarot-card-data) — CC BY 4.0
- **تصاویر کارت:** Rider-Waite-Smith، ۱۹۰۹، Pamela Colman Smith — مالکیت عمومی
- **astronomy-engine:** MIT · **lunar_python:** MIT

---

## ❗ یک یادآوری

> این پروژه هیچ پیش‌بینی، درمان یا توصیهٔ مالی/حقوقی ارائه نمی‌کند.
> اگر کسی به نام «فال» از تو پول خواست تا «بدبختی‌ات را رفع کند»، احتمال کلاهبرداری بالاست.
> اورژانس اجتماعی **۱۲۳** · پلیس **۱۱۰** · پلیس فتا [cyberpolice.ir](https://www.cyberpolice.ir)
