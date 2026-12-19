# research_sandbox — HYPERFLOW (سه مغز، فقط فیوچرز)

وضعیت: **فاز ۱ (داده و زیرساخت)**. هیچ مدل آموزش‌دیده یا سیگنال زنده وجود ندارد.
معامله‌ی زنده **غیرفعال** است (`configs/research.json` → `live_trading.enabled=false`، و کد هم آن را می‌پذیرد).

## قواعد
- صرافی‌ها: **Bybit** (کمکی، Project B) و **Bitunix** (هدف). هیچ صرافی یا منبع داده‌ی دیگری پذیرفته نیست.
- فقط فیوچرز. فقط داده‌ی عمومی واقعی؛ بدون کلید API و بدون سفارش.
- داده‌ی ساختگی، تصادفی یا جایگزین وجود ندارد. رکورد مشکوک قرنطینه می‌شود و هرگز اصلاح یا پر نمی‌شود.
- SOL غیرفعال است تا تاریخچه‌ی واقعی Bitunix تأیید شود.

## ساختار
```
configs/research.json   پیکربندی (صرافی، دارایی، تایم‌فریم، کیف پول، الگوها، regime، یادگیری)
shared/config.py        اعتبارسنجی fail-closed (منبع ممنوع، live، SOL، اهرم، نسبت‌ها)
shared/candles.py       کندل، بررسی ساختاری، شکاف (فقط گزارش)، CSV
shared/adapters/        bybit.py و bitunix.py (URL، پارسر، صفحه‌بندی؛ بدون نوشتن داده‌ی ساختگی)
shared/ingest.py        منبع واقعی → اعتبارسنجی → validated/ + quarantine/ + manifest
project-B/              Bybit (کمکی) → Bitunix (هدف)
data/raw/               پاسخ/فایل خام با منبع
validated/              کندل‌های پذیرفته‌شده + manifest (sha256، تعداد، شکاف، provenance)
quarantine/             ردیف‌های ردشده با دلیل (JSONL)
features/ models/ checkpoints/ evaluation/ reports/   (خالی؛ فاز بعد)
tests/                  32 تست (پیکربندی، کندل، پارسر با پاسخ واقعی ذخیره‌شده)
```

## وضعیت داده (provenance)
| مجموعه | تعداد | بازه | وضعیت |
|---|---|---|---|
| Bybit 1h (آینهٔ GitHub) | 43,834 | 2021-12-02 → 2026-12-02 09:00 UTC | UNVERIFIED؛ بدون شکاف؛ ۰ رد |
| Bybit 4h (آینهٔ GitHub) | 10,958 | 2021-12-02 → 2026-12-02 04:00 UTC | UNVERIFIED؛ بدون شکاف؛ ۰ رد |
| Bybit 1h (پیست کاربر) | 199 | 2026-12-10 14:00 → 2026-12-18 20:00 | UNVERIFIED؛ ۱ کندل بازِ نهایی رد شد |
| Bitunix 1h (پیست کاربر) | 199 | 2026-12-10 13:00 → 2026-12-18 20:00 | UNVERIFIED؛ ۱ ردیف با high<open در 2026-12-13 10:00 قرنطینه شد |

- آینهٔ Bybit از مخزن عمومی `kamranhomaei/BTC-DMI-Research` است؛ با فایل محلی `btcusdt_1h_bybit.csv` روی **35,159 کندل مشترک** مقایسه شد و close و volume دقیقاً یکسان بودند. منبع اصلی هنوز توسط ما از API رسمی تأیید نشده، پس UNVERIFIED می‌ماند.
- پیست‌های Bybit و Bitunix در بازهٔ مشترک (198 کندل) تقریباً یکسان‌اند: میانهٔ اختلاف close = 0.005%.
- **شکاف داده:** از `2026-12-02 10:00` تا `2026-12-10 13:00` UTC هیچ داده‌ای در دست نیست. Bitunix قبل از 2026-12-10 در این مجموعه وجود ندارد.
- **Bitunix یک‌ساله هنوز وجود ندارد.** درخواست زنده از sandbox ممکن نیست (فقط github/npm/pypi مجازند).

## دانلود (روی دستگاه شما، مثلاً Termux)
از پوشهٔ `my_project/apps/futures-scalp-lab`:
```
python3 -m scalplab.fetch_futures --exchange all --symbol BTCUSDT --interval 1h \
  --start 2025-06-18T00:00:00Z --end 2026-12-17T23:00:00Z --out <پوشه-خروجی>
```
خروجی: پاسخ خام، CSV کندل‌های بسته و manifest با `fetched_at`. سپس آن را به `research_sandbox` بدهید تا ingest شود:
```
cd research_sandbox
python3 -m shared.ingest csv --exchange bitunix --symbol BTCUSDT --interval 1h \
  --input <csv> --fetched-at <fetched_at از manifest> --note "..."
```
برای 4h، downloader فعلی پشتیبانی نمی‌کند؛ آداپترها آمادهٔ آن هستند و بعد اضافه می‌شود.

## اجرای تست
```
cd research_sandbox && python3 -m unittest discover -s tests -t .
```
نتیجه‌ی فعلی: 32 تست OK.

## باز مانده (فاز بعد، بعد از تأیید)
- ادغام داده‌ی یک‌ساله‌ی Bitunix و پر کردن شکاف 2026-12-02 → 2026-12-10.
- تأیید فاندینگ تاریخی Bitunix با درخواست زنده (مستندات هست، هنوز تأیید نشده).
- الگوها و regime (از `scalplab/models.py` و `regimes.py` با پارامترهای configurable)، Brain 1/2/3، walk-forward، calibration، ارزیابی.
- قرار دادن `load_dataset` در مسیر داده‌ی معامله‌گر تا داده‌ی UNVERIFIED بلاک شود.
