#!/data/data/com.termux/files/usr/bin/bash
# نگهبان ضبط‌کننده‌ی دفتر سفارش در Termux: اگر پروسه بسته شد، دوباره اجرا می‌کند.
# استفاده: bash run_recorder_forever.sh <OUT_DIR>
set -u
OUT="${1:?مسیر خروجی را بده}"
HERE="$(cd "$(dirname "$0")" && pwd)"
LOG="$OUT/watchdog.log"
mkdir -p "$OUT"
while true; do
  echo "$(date -u +%FT%TZ) start recorder" >> "$LOG"
  python3 "$HERE/bitunix_depth_recorder.py" --out "$OUT" --symbols BTCUSDT,ETHUSDT,SOLUSDT --interval 5
  code=$?
  echo "$(date -u +%FT%TZ) recorder exited code=$code; restart in 10s" >> "$LOG"
  sleep 10
done
