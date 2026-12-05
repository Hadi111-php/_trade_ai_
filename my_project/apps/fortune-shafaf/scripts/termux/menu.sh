#!/usr/bin/env bash
# =============================================================================
#  فال شفاف — منوی کنترل تعاملی برای Termux
#     bash scripts/termux/menu.sh      (یا: shafaf-menu)
# =============================================================================
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SERVICE="$ROOT/scripts/termux/service.sh"
STATE_DIR="${SHAFAF_STATE_DIR:-$HOME/.shafaf}"
ENV_FILE="$ROOT/.env"

G=$'\033[32m'; R=$'\033[31m'; Y=$'\033[33m'; B=$'\033[36m'; D=$'\033[2m'; BD=$'\033[1m'; NC=$'\033[0m'

banner() {
  clear 2>/dev/null || printf '\033[2J'
  printf '\n%s  ┌─────────────────────────────────────────┐%s\n' "$BD" "$NC"
  printf '%s  │%s   🎲  %s — منوی کنترل          %s│%s\n' "$BD" "$NC" "فال شفاف" "$BD" "$NC"
  printf '%s  └─────────────────────────────────────────┘%s\n' "$BD" "$NC"
  # وضعیت سریع
  if bash "$SERVICE" status >/tmp/.shafaf_status 2>&1; then :; fi
  head -n 1 /tmp/.shafaf_status | sed 's/^/  /'
  printf '\n'
  printf '   %s1%s) ▶  اجرا / روشن کردن\n' "$G" "$NC"
  printf '   %s2%s) ■  توقف\n' "$R" "$NC"
  printf '   %s3%s) ↻  ری‌استارت\n' "$Y" "$NC"
  printf '   %s4%s) ℹ  وضعیت کامل + آدرس\n' "$B" "$NC"
  printf '   %s5%s) 📜  دیدن لاگ زنده\n' "$B" "$NC"
  printf '   %s6%s) 🔗  نشان دادن آدرس و باز کردن مرورگر\n' "$B" "$NC"
  printf '   %s7%s) 🔑  دیدن توکن ادمین\n' "$B" "$NC"
  printf '   %s8%s) 🧪  اجرای تست‌ها\n' "$B" "$NC"
  printf '   %s9%s) 💾  پشتیبان‌گیری از دیتابیس\n' "$B" "$NC"
  printf '   %s10%s) 🔄 به‌روزرسانی از گیت\n' "$B" "$NC"
  printf '   %s11%s) 📱 راهنمای اجرای خودکار (بوت/وای‌فای)\n' "$B" "$NC"
  printf '   %s0%s) ✕  خروج\n\n' "$D" "$NC"
}

pause() { printf '\n%sبرای برگشت Enter بزن…%s' "$D" "$NC"; read -r _ || true; }

while true; do
  banner
  printf '  انتخاب تو: '
  read -r choice || exit 0
  case "$choice" in
    1) bash "$SERVICE" start; pause ;;
    2) bash "$SERVICE" stop; pause ;;
    3) bash "$SERVICE" restart; pause ;;
    4) bash "$SERVICE" status; pause ;;
    5)
      printf '\n%sCtrl+C برای بستن لاگ%s\n' "$D" "$NC"
      bash "$SERVICE" logs -f || true
      ;;
    6)
      url="$(bash "$SERVICE" url | head -n 1)"
      printf '\n  %s%s%s\n' "$B" "$url" "$NC"
      if command -v termux-open-url >/dev/null 2>&1; then
        termux-open-url "$url" && printf '  در مرورگر باز شد.\n'
      fi
      pause ;;
    7)
      printf '\n  توکن ادمین: %s%s%s\n' "$Y" "$(bash "$SERVICE" token || echo '?')" "$NC"
      printf '  %s(در پنل: /#/admin → نام کاربری خودت + این توکن)%s\n' "$D" "$NC"
      pause ;;
    8)
      printf '\n'
      if [ -d "$ROOT/.venv" ]; then
        # shellcheck disable=SC1091
        ( source "$ROOT/.venv/bin/activate" && cd "$ROOT/backend" && python -m pytest -q ) || true
      else
        printf '%s  virtualenv نیست؛ اول install.sh را بزن%s\n' "$R" "$NC"
      fi
      pause ;;
    9) bash "$ROOT/scripts/termux/backup.sh"; pause ;;
    10)
      printf '\n'
      cd "$ROOT"
      if [ -d "$ROOT/../../.git" ] || [ -d "$ROOT/.git" ]; then
        git pull --ff-only && printf '\n%s✓ به‌روز شد%s — برای اطمینان کلید ۳ (ری‌استارت) را بزن.\n' "$G" "$NC"
      else
        printf '%s  این پوشه مخزن گیت نیست.%s\n' "$Y" "$NC"
      fi
      pause ;;
    11)
      printf '\n'
      cat <<TXT
  %sاجرای خودکار پس از روشن شدن گوشی:%s
    ۱) pkg install termux-boot
    ۲) اپ termux:boot را از F-Droid نصب کن
    ۳) bash scripts/termux/install.sh --boot

  %sنگهبان با cron (هر ۵ دقیقه چک می‌کند):%s
    bash scripts/termux/install.sh --cron

  %sجلوگیری از کشته شدن توسط اندروید:%s
    termux-wake-lock
    تنظیمات → Battery → Termux → Unrestricted

  %sراهنمای کامل:%s docs/TERMUX_AUTOSTART.md
TXT
      pause ;;
    0|q|exit) printf '\n  خداحافظ 🎲\n\n'; exit 0 ;;
    *) printf '\n%s  گزینهٔ نامعتبر%s\n' "$R" "$NC"; sleep 1 ;;
  esac
done
