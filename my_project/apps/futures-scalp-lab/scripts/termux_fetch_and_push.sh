#!/data/data/com.termux/files/usr/bin/bash
# Termux: دانلود کندل ۱ساعته BTCUSDT فیوچرز از Bybit و Bitunix، کپی روی حافظه‌ی گوشی،
# و ارسال به گیت برای بررسی. فقط داده‌ی عمومی؛ هیچ کلید API و هیچ سفارشی لازم نیست.
#
# استفاده (داخل پوشهٔ مخزن کلون‌شده):
#   (داده روی گوشی: Download/TradeAI_Data/<زمان اجرا>/)
#   bash my_project/apps/futures-scalp-lab/scripts/termux_fetch_and_push.sh
# گزینه‌ها:
#   --no-push     فقط دانلود و کپی روی گوشی؛ commit/push انجام نمی‌شود
#   --branch NAME شاخه‌ی مقصد (پیش‌فرض: arena/87350144-trade-ai)
#
# قوانین ایمنی:
# - اگر تست یا دانلود یا هر بررسی شکست بخورد، اسکریپت متوقف می‌شود و چیزی commit نمی‌شود.
# - هیچ توکن یا رمز در این فایل نیست. ارسال به گیت از احراز هویتی استفاده می‌کند
#   که خودتان روی Termux تنظیم کرده‌اید (مثلاً gh auth login یا credential helper).

set -euo pipefail

BRANCH="arena/87350144-trade-ai"
DO_PUSH=1
while [[ $# -gt 0 ]]; do
  case "$1" in
    --no-push) DO_PUSH=0; shift ;;
    --branch) [[ $# -ge 2 ]] || { echo "--branch نام می‌خواهد" >&2; exit 2; }; BRANCH="$2"; shift 2 ;;
    *) echo "گزینهٔ ناشناخته: $1" >&2; exit 2 ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
REPO_ROOT="$(git -C "$APP_DIR" rev-parse --show-toplevel)"
RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)"
RAW_OUT="$REPO_ROOT/research_sandbox/data/raw/termux/$RUN_ID"
PHONE_DIR="$HOME/storage/downloads/TradeAI_Data/$RUN_ID"   # = پوشه‌ی Download گوشی (/sdcard/Download)

START="2025-06-18T00:00:00Z"
END="2026-12-17T23:00:00Z"

fail() { echo "❌ $*" >&2; exit 1; }

command -v python3 >/dev/null || fail "python3 نصب نیست: pkg install python"
command -v git >/dev/null || fail "git نصب نیست: pkg install git"

cd "$REPO_ROOT"
CUR_BRANCH="$(git rev-parse --abbrev-ref HEAD)"
if [[ "$CUR_BRANCH" != "$BRANCH" ]]; then
  fail "شاخهٔ فعلی '$CUR_BRANCH' است، نه '$BRANCH'. اول: git fetch origin && git checkout $BRANCH"
fi

echo "== ۱) تست بخش دانلود"
cd "$APP_DIR"
python3 -m unittest tests.test_fetch_futures >/dev/null 2>&1 || fail "تست fetch_futures شکست خورد؛ دانلود انجام نشد"
echo "   OK"

echo "== ۲) دانلود Bybit و Bitunix (1h, BTCUSDT, $START → $END)"
mkdir -p "$RAW_OUT"
if ! python3 -m scalplab.fetch_futures --exchange all --symbol BTCUSDT --interval 1h \
      --start "$START" --end "$END" --out "$RAW_OUT"; then
  rm -rf "$RAW_OUT"
  fail "دانلود ناموفق بود (خطای صرافی یا شبکه). چیزی ذخیره یا ارسال نشد."
fi

echo "== ۳) بررسی manifestها"
python3 - "$RAW_OUT" <<'PY' || { rm -rf "$RAW_OUT"; fail "بررسی manifest ناموفق بود"; }
import glob, hashlib, json, os, sys
out = sys.argv[1]
mans = sorted(glob.glob(os.path.join(out, "*.manifest.json")))
if len(mans) < 2:
    raise SystemExit(f"تعداد manifest کمتر از ۲: {len(mans)}")
def sha(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()
for m in mans:
    d = json.load(open(m, encoding="utf-8"))
    csv_path = m[: -len(".manifest.json")]
    if sha(csv_path) != d["sha256"]:
        raise SystemExit(f"hash CSV نادرست: {csv_path}")
    raw = os.path.join(out, d["raw_file"])
    if sha(raw) != d["raw_sha256"]:
        raise SystemExit(f"hash raw نادرست: {raw}")
    print(f"   {d['exchange']}: {d['candles']} کندل بسته، {d['first_ts']} → {d['last_ts']}, warnings={len(d['warnings'])}")
PY
echo "   OK"

echo "== ۴) کپی روی حافظه‌ی گوشی"
if [[ -d "$HOME/storage/downloads" ]]; then
  mkdir -p "$PHONE_DIR"
  cp -r "$RAW_OUT"/. "$PHONE_DIR"/
  echo "   کپی شد: $PHONE_DIR"
else
  echo "   ⚠️ دسترسی حافظه تنظیم نشده. یک بار اجرا کنید: termux-setup-storage (و Allow را بزنید)"
  echo "      داده فقط در مخزن ذخیره شد: $RAW_OUT"
fi

if [[ "$DO_PUSH" -eq 0 ]]; then
  echo "== ۵) ارسال به گیت: رد شد (--no-push)"
  exit 0
fi

echo "== ۵) ارسال به گیت"
cd "$REPO_ROOT"
git add -- "research_sandbox/data/raw/termux/$RUN_ID"
if git diff --cached --quiet; then
  fail "فایل جدیدی برای commit نیست"
fi
git -c user.name="termux-fetch" -c user.email="termux-fetch@localhost" \
  commit -q -m "data: Termux futures fetch BTCUSDT 1h Bybit+Bitunix ($RUN_ID), manifests included, UNVERIFIED until ingested"
git push -q origin "HEAD:$BRANCH" || fail "push ناموفق بود. احراز هویت گیت را روی Termux بررسی کنید (مثلاً gh auth login). کامیت محلی باقی ماند."
echo "✅ ارسال شد به شاخه $BRANCH"
echo "   پوشه: research_sandbox/data/raw/termux/$RUN_ID"
