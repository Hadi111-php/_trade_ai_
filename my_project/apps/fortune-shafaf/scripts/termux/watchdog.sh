#!/usr/bin/env bash
# =============================================================================
#  نگهبان (watchdog) — سرویس را همیشه بالا نگه می‌دارد
# -----------------------------------------------------------------------------
#  دو حالت:
#    bash scripts/termux/watchdog.sh          # یک بار بررسی و در صورت خوابیدن، بالا آوردن
#    bash scripts/termux/watchdog.sh --loop   # حلقهٔ دائمی (هر ۶۰ ثانیه)
#
#  برای cron کافی است از `service.sh ensure` استفاده کنی (سبک‌تر است).
#  این فایل برای مواقعی است که cron نداری.
# =============================================================================
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SERVICE="$ROOT/scripts/termux/service.sh"
INTERVAL="${SHAFAF_WATCH_INTERVAL:-60}"
STATE_DIR="${SHAFAF_STATE_DIR:-$HOME/.shafaf}"
LOG="$STATE_DIR/logs/watchdog.log"

mkdir -p "$STATE_DIR/logs"

log() { printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "$LOG"; }

check_once() {
  if bash "$SERVICE" ensure; then
    log "ok"
  else
    log "سرویس بالا نیامد — لاگ سرویس را ببین"
    return 1
  fi
}

case "${1:-}" in
  --loop|-l)
    printf 'نگهبان روشن شد (هر %s ثانیه). لاگ: %s\n' "$INTERVAL" "$LOG"
    printf 'برای توقف: Ctrl+C\n\n'
    trap 'printf "\nنگهبان خاموش شد.\n"; exit 0' INT TERM
    while true; do
      check_once || true
      sleep "$INTERVAL"
    done
    ;;
  *)
    check_once
    ;;
esac
