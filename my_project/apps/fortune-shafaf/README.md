# 🎲 فال شفاف — Fortune Shafaf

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
pytest -q                       # ۹۳ تست: موتورها + API + گاردریل‌ها + ربات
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
```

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
│   │   ├── schemas.py           # قرارداد API
│   │   ├── core/                # config, db, ai, guardrails, texts
│   │   ├── engines/             # abjad, numerology, tarot, zodiac, chinese, astro, daily
│   │   ├── routers/             # fortune, astrology, education
│   │   ├── data/                # tarot_cards.json + education.py
│   │   └── static/              # PWA بدون بیلد: index.html, app.js, styles.css, sw.js
│   ├── scripts/seed.py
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
