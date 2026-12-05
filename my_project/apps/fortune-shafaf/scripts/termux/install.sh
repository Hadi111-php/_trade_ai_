#!/usr/bin/env bash
# =============================================================================
#  فال شفاف — نصب‌کنندهٔ خودکار روی Termux (اندروید)
# -----------------------------------------------------------------------------
#  یک دستور، همه‌چیز را نصب و راه‌اندازی می‌کند:
#     bash scripts/termux/install.sh
#
#  کارهایی که انجام می‌دهد:
#   1. بررسی اینکه روی Termux هستیم (وگرنه لینوکس معمولی هم پشتیبانی می‌شود)
#   2. نصب پکیج‌های لازم با pkg (python، git، curl …)
#   3. ساخت virtualenv و نصب وابستگی‌های سبک‌شده
#   4. ساخت .env با ADMIN_TOKEN تصادفی و DATABASE_URL درست
#   5. seed دیتابیس (۷۸ کارت + ۷ مقاله + ۸ ماژول)
#   6. ثبت سرویس در ~/.shafaf و اسکریپت‌های shafaf / shafaf-stop / shafaf-logs
#   7. (اختیاری) فعال‌سازی اجرای خودکار با termux-boot یا cron/Termux:Tasker
#
#  گزینه‌ها:
#   --no-deps      نصب پکیج‌های سیستم را رد کن (اگر از قبل داری)
#   --force        دوباره همه‌چیز را بساز (venv و .env را پاک می‌کند)
#   --boot         اجرای خودکار پس از روشن شدن گوشی را فعال کن
#   --cron         اجرای خودکار با cron (هر ۵ دقیقه چک کند و بالا بیاورد)
#   --port 8000    پورت پیش‌فرض
# =============================================================================
set -Eeuo pipefail

APP_NAME="فال شفاف"
APP_SLUG="shafaf"
VERSION="0.2"
PORT="${PORT:-8000}"
INSTALL_DEPS=1
FORCE=0
ENABLE_BOOT=0
ENABLE_CRON=0

RED=$'\033[31m'; GREEN=$'\033[32m'; YELLOW=$'\033[33m'; BLUE=$'\033[36m'; DIM=$'\033[2m'; BOLD=$'\033[1m'; NC=$'\033[0m'

log()  { printf '%s▸%s %s\n' "$BLUE" "$NC" "$*"; }
ok()   { printf '%s✓%s %s\n' "$GREEN" "$NC" "$*"; }
warn() { printf '%s!%s %s\n' "$YELLOW" "$NC" "$*"; }
die()  { printf '%s✗%s %s\n' "$RED" "$NC" "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --no-deps) INSTALL_DEPS=0 ;;
    --force)   FORCE=1 ;;
    --boot)    ENABLE_BOOT=1 ;;
    --cron)    ENABLE_CRON=1 ;;
    --port)    PORT="${2:?--port به عدد نیاز دارد}"; shift ;;
    -h|--help)
      sed -n '2,25p' "$0" | sed 's/^# \?//'
      exit 0 ;;
    *) die "گزینهٔ ناشناخته: $1" ;;
  esac
  shift
done

# ---------------------------------------------------------------------------
# ۰) محیط
# ---------------------------------------------------------------------------
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"   # …/fortune-shafaf
BACKEND="$ROOT/backend"
VENV="$ROOT/.venv"
STATE_DIR="$HOME/.shafaf"
LOG_DIR="$STATE_DIR/logs"
ENV_FILE="$ROOT/.env"

IS_TERMUX=0
if [ -n "${TERMUX_VERSION:-}" ] || [ -d /data/data/com.termux ]; then
  IS_TERMUX=1
fi

printf '\n%s┌──────────────────────────────────────────────┐%s\n' "$BOLD" "$NC"
printf '%s│%s  %s — نصب خودکار نسخهٔ %s              %s│%s\n' "$BOLD" "$NC" "$APP_NAME" "$VERSION" "$BOLD" "$NC"
printf '%s└──────────────────────────────────────────────┘%s\n\n' "$BOLD" "$NC"

if [ "$IS_TERMUX" -eq 1 ]; then
  ok "Termux شناسایی شد (${TERMUX_VERSION:-نسخهٔ F-Droid})"
else
  warn "Termux تشخیص داده نشد؛ روی لینوکس/دبیان معمولی هم همین اسکریپت کار می‌کند."
fi

PYTHON="python3"

# ---------------------------------------------------------------------------
# ۱) پکیج‌های سیستم
# ---------------------------------------------------------------------------
need_pkg=()
command -v git    >/dev/null 2>&1 || need_pkg+=(git)
command -v curl   >/dev/null 2>&1 || need_pkg+=(curl)
command -v "$PYTHON" >/dev/null 2>&1 || need_pkg+=(python)
"$PYTHON" -c 'import venv' >/dev/null 2>&1 || need_pkg+=(python)

if [ "$INSTALL_DEPS" -eq 1 ] && [ "${#need_pkg[@]}" -gt 0 ]; then
  log "نصب پکیج‌های لازم: ${need_pkg[*]}"
  if [ "$IS_TERMUX" -eq 1 ]; then
    yes | pkg update -y >/dev/null 2>&1 || warn "pkg update هشدار داد (مهم نیست)"
    yes | pkg install -y "${need_pkg[@]}"
  elif command -v apt-get >/dev/null 2>&1; then
    sudo apt-get update -qq && sudo apt-get install -y -qq "${need_pkg[@]}"
  else
    warn "مدیر پکیج ناشناخته؛ لطفاً ${need_pkg[*]} را دستی نصب کن."
  fi
  ok "پکیج‌های سیستم آماده‌اند"
elif [ "${#need_pkg[@]}" -gt 0 ]; then
  warn "این‌ها پیدا نشدند و --no-deps دادی: ${need_pkg[*]}"
fi

"$PYTHON" - <<'PY' || die "پایتون ۳.۱۰+ لازم است."
import sys
raise SystemExit(0 if sys.version_info >= (3, 10) else 1)
PY

# ---------------------------------------------------------------------------
# ۲) virtualenv + وابستگی‌های پایتون
# ---------------------------------------------------------------------------
if [ "$FORCE" -eq 1 ] && [ -d "$VENV" ]; then
  log "پاک کردن virtualenv قبلی (--force)"
  rm -rf "$VENV"
fi

if [ ! -d "$VENV" ]; then
  log "ساخت virtualenv در $VENV"
  "$PYTHON" -m venv "$VENV"
fi
# shellcheck disable=SC1091
source "$VENV/bin/activate"

log "به‌روزرسانی pip"
python -m pip install --quiet --upgrade pip setuptools wheel

REQ="$BACKEND/requirements.txt"
if [ "$IS_TERMUX" -eq 1 ] && [ -f "$BACKEND/requirements-termux.txt" ]; then
  REQ="$BACKEND/requirements-termux.txt"
  log "نصب وابستگی‌ها از requirements-termux.txt (سبک، بدون کامپایل native)"
else
  log "نصب وابستگی‌ها از requirements.txt"
fi

# روی Termux چرخ‌دندهٔ کامپایل C را تا حد امکان کم می‌کنیم
export PIP_NO_CACHE_DIR=1
export PIP_DISABLE_PIP_VERSION_CHECK=1
if [ "$IS_TERMUX" -eq 1 ]; then
  export ANDROID_API_LEVEL="${ANDROID_API_LEVEL:-24}"
fi

python -m pip install --quiet -r "$REQ" || {
  warn "نصب یک‌جا شکست خورد؛ تلاش دوباره با --no-build-isolation"
  python -m pip install --no-build-isolation -r "$REQ"
}
ok "وابستگی‌های پایتون نصب شدند"

# ---------------------------------------------------------------------------
# ۳) فایل .env
# ---------------------------------------------------------------------------
gen_token() {
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex 24
  else
    "$PYTHON" -c 'import secrets; print(secrets.token_hex(24))'
  fi
}

if [ -f "$ENV_FILE" ] && [ "$FORCE" -eq 0 ]; then
  ok ".env از قبل هست؛ دست نمی‌زنیم"
else
  log "ساخت .env با توکن ادمین تصادفی"
  ADMIN_TOKEN="$(gen_token)"
  cat > "$ENV_FILE" <<EOF
# ساخته‌شده توسط scripts/termux/install.sh — $(date -u +%Y-%m-%dT%H:%M:%SZ)
DATABASE_URL=sqlite:///$STATE_DIR/shafaf.db
ADMIN_TOKEN=$ADMIN_TOKEN
COOKIE_SECURE=0
CORS_ORIGINS=*
ALLOW_REGISTRATION=1
REPORT_RETENTION_DAYS=180
# AI اختیاری است؛ برای متن‌های بی‌پایان یکی را پر کن
AI_PROVIDER=
OPENAI_API_KEY=
ANTHROPIC_API_KEY=
TELEGRAM_BOT_TOKEN=
EOF
  chmod 600 "$ENV_FILE"
  ok ".env ساخته شد (chmod 600)"
fi

mkdir -p "$STATE_DIR" "$LOG_DIR"
chmod 700 "$STATE_DIR"

# ---------------------------------------------------------------------------
# ۴) seed
# ---------------------------------------------------------------------------
log "پر کردن دیتابیس (کارت‌ها، مقاله‌ها، ماژول‌ها)"
(
  cd "$BACKEND"
  set -a; . "$ENV_FILE"; set +a
  python scripts/seed.py
) && ok "دیتابیس آماده است"

# ---------------------------------------------------------------------------
# ۵) اسکریپت‌های مدیریت سرویس
# ---------------------------------------------------------------------------
log "نصب اسکریپت‌های مدیریت"

BIN_DIR="${PREFIX:-}/bin"
if [ -z "${PREFIX:-}" ] || [ ! -d "$BIN_DIR" ]; then BIN_DIR="$HOME/.local/bin"; fi
mkdir -p "$BIN_DIR"
ok "اسکریپت‌ها در $BIN_DIR نصب می‌شوند — اگر در PATH نیست، ترمینال را یک بار ببند و باز کن"

# shafaf — روشن/خاموش/وضعیت/ری‌استارت
cat > "$BIN_DIR/shafaf" <<'WRAPPER'
#!/usr/bin/env bash
exec bash "__SHAFAF_ROOT__/scripts/termux/service.sh" "$@"
WRAPPER
sed -i "s|__SHAFAF_ROOT__|$ROOT|g" "$BIN_DIR/shafaf"
chmod +x "$BIN_DIR/shafaf"

# میان‌برهای کوتاه
for pair in "shafaf-start:start" "shafaf-stop:stop" "shafaf-restart:restart" "shafaf-status:status" "shafaf-logs:logs" "shafaf-url:url"; do
  name="${pair%%:*}"; action="${pair##*:}"
  cat > "$BIN_DIR/$name" <<WRAPPER
#!/usr/bin/env bash
exec bash "$ROOT/scripts/termux/service.sh" $action "\$@"
WRAPPER
  chmod +x "$BIN_DIR/$name"
done

# منوی کنترل کامل
cat > "$BIN_DIR/shafaf-menu" <<'WRAPPER'
#!/usr/bin/env bash
exec bash "__SHAFAF_ROOT__/scripts/termux/menu.sh"
WRAPPER
sed -i "s|__SHAFAF_ROOT__|$ROOT|g" "$BIN_DIR/shafaf-menu"
chmod +x "$BIN_DIR/shafaf-menu"

# پشتیبان‌گیری
cat > "$BIN_DIR/shafaf-backup" <<'WRAPPER'
#!/usr/bin/env bash
exec bash "__SHAFAF_ROOT__/scripts/termux/backup.sh" "$@"
WRAPPER
sed -i "s|__SHAFAF_ROOT__|$ROOT|g" "$BIN_DIR/shafaf-backup"
chmod +x "$BIN_DIR/shafaf-backup"

# ---------------------------------------------------------------------------
# ۶) اجرای خودکار (اختیاری)
# ---------------------------------------------------------------------------
if [ "$ENABLE_BOOT" -eq 1 ]; then
  log "فعال‌سازی اجرای خودکار پس از بوت (termux-boot)"
  if [ "$IS_TERMUX" -eq 1 ]; then
    pkg install -y termux-boot >/dev/null 2>&1 || warn "نصب termux-boot ناموفق بود"
    BOOT_DIR="$HOME/.termux/boot"
    mkdir -p "$BOOT_DIR"
    {
      echo '#!/data/data/com.termux/files/usr/bin/sh'
      echo "termux-wake-lock"
      echo "exec bash $ROOT/scripts/termux/service.sh start --no-open"
    } > "$BOOT_DIR/10-shafaf.sh"
    chmod +x "$BOOT_DIR/10-shafaf.sh"
    ok "اسکریپت بوت در $BOOT_DIR/10-shafaf.sh ساخته شد"
    warn "یک بار اپ termux:boot را از F-Droid نصب و باز کن تا فعال شود."
  else
    warn "termux-boot فقط روی Termux معنا دارد؛ از systemd استفاده کن (docs/TERMUX_AUTOSTART.md)."
  fi
fi

if [ "$ENABLE_CRON" -eq 1 ]; then
  log "فعال‌سازی نگهبان با cron"
  if [ "$IS_TERMUX" -eq 1 ] && ! command -v crond >/dev/null 2>&1; then
    pkg install -y cronie >/dev/null 2>&1 || warn "نصب cronie ناموفق بود"
  fi
  ( crontab -l 2>/dev/null | grep -v 'shafaf/watchdog' ; \
    echo "*/5 * * * * bash $ROOT/scripts/termux/service.sh ensure >/dev/null 2>&1 # shafaf/watchdog" ) | crontab -
  if [ "$IS_TERMUX" -eq 1 ]; then
    command -v crond >/dev/null 2>&1 && (pgrep crond >/dev/null || crond) || warn "crond اجرا نشد"
  fi
  ok "نگهبان هر ۵ دقیقه بررسی می‌کند سرویس بالاست یا نه"
fi

# ---------------------------------------------------------------------------
# ۷) جمع‌بندی
# ---------------------------------------------------------------------------
cd "$ROOT"
URL="http://127.0.0.1:$PORT"
printf '\n%s┌──────────────────────────────────────────────┐%s\n' "$GREEN" "$NC"
printf '%s│%s  نصب با موفقیت تمام شد!                    %s│%s\n' "$GREEN" "$NC" "$GREEN" "$NC"
printf '%s└──────────────────────────────────────────────┘%s\n\n' "$GREEN" "$NC"
printf '  %sشروع:%s        shafaf start   %s(یا: shafaf-menu)%s\n' "$BOLD" "$NC" "$DIM" "$NC"
printf '  %sوضعیت:%s        shafaf status\n' "$BOLD" "$NC"
printf '  %sتوقف:%s         shafaf stop\n' "$BOLD" "$NC"
printf '  %sلاگ‌ها:%s       shafaf logs -f\n' "$BOLD" "$NC"
printf '  %sآدرس:%s         %s\n' "$BOLD" "$NC" "$URL"
printf '  %sتوکن ادمین:%s   در فایل %s\n' "$BOLD" "$NC" "$ENV_FILE"
printf '  %sدیتابیس:%s      %s/shafaf.db\n' "$BOLD" "$NC" "$STATE_DIR"
printf '\n  %sنکته:%s اولین بار که shafaf start بزنی، سرویس در پس‌زمینه بالا می‌آید\n' "$YELLOW" "$NC"
printf '  و با shafaf url آدرس قابل باز کردن روی گوشی را می‌بینی.\n\n'

if [ "$IS_TERMUX" -eq 1 ]; then
  warn "برای اینکه اندروید سرویس را نکشد: termux-wake-lock را فعال نگه دار و"
  printf '     در تنظیمات اندروید → Battery → Termux را «بدون محدودیت» کن.\n\n'
fi
