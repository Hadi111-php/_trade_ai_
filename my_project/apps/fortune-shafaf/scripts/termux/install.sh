#!/usr/bin/env bash
# =============================================================================
#  فال شفاف — نصب‌کنندهٔ خودکار روی Termux / لینوکس
# -----------------------------------------------------------------------------
#  bash scripts/termux/install.sh            نصب کامل
#  bash scripts/termux/install.sh --no-deps  بدون نصب پکیج‌های سیستم
#  bash scripts/termux/install.sh --force    ساخت مجدد venv و .env
#  bash scripts/termux/install.sh --boot     اجرای خودکار پس از بوت
#  bash scripts/termux/install.sh --cron     نگهبان با cron
#
#  اصل طراحی: اگر یک مرحله شکست خورد، **بقیهٔ مراحل ادامه می‌دهند** و
#  دستورهای shafaf همیشه نصب می‌شوند. در پایان، خودآزمایی (doctor) اجرا می‌شود.
# =============================================================================
set -uo pipefail   # توجه: -e نداریم؛ خطاها مدیریت می‌شوند

APP_NAME="فال شفاف"
VERSION="0.2.1"
PORT="${PORT:-8000}"
INSTALL_DEPS=1
FORCE=0
ENABLE_BOOT=0
ENABLE_CRON=0
FAILURES=()

G=$'\033[32m'; R=$'\033[31m'; Y=$'\033[33m'; B=$'\033[36m'; D=$'\033[2m'; BD=$'\033[1m'; NC=$'\033[0m'
log()  { printf '%s▸%s %s\n' "$B" "$NC" "$*"; }
ok()   { printf '%s✓%s %s\n' "$G" "$NC" "$*"; }
warn() { printf '%s!%s %s\n' "$Y" "$NC" "$*"; }
die()  { printf '%s✗%s %s\n' "$R" "$NC" "$*" >&2; exit 1; }
fail() { FAILURES+=("$*"); printf '%s✗%s %s\n' "$R" "$NC" "$*"; }

# ---------------------------------------------------------------------------
# آرگومان‌ها — آرگومان ناشناخته کشنده نیست (مهمان‌نواز!)
# ---------------------------------------------------------------------------
while [ $# -gt 0 ]; do
  case "$1" in
    --no-deps|--skip-deps) INSTALL_DEPS=0 ;;
    --force|-f)   FORCE=1 ;;
    --boot)       ENABLE_BOOT=1 ;;
    --cron)       ENABLE_CRON=1 ;;
    --port)       PORT="${2:?--port به عدد نیاز دارد}"; shift ;;
    -h|--help)    sed -n '2,18p' "$0" | sed 's/^# \?//'; exit 0 ;;
    start|stop|status|logs|url|menu) ;;   # کسی اشتباهی «| bash start» زده — نادیده بگیر
    *)            warn "آرگومان نادیده گرفته شد: $1" ;;
  esac
  shift
done

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
BACKEND="$ROOT/backend"
VENV="$ROOT/.venv"
STATE_DIR="${SHAFAF_STATE_DIR:-$HOME/.shafaf}"
LOG_DIR="$STATE_DIR/logs"
ENV_FILE="$ROOT/.env"
IS_TERMUX=0
if [ -n "${TERMUX_VERSION:-}" ] || [ -d /data/data/com.termux ]; then IS_TERMUX=1; fi

printf '\n%s┌───────────────────────────────────────────────┐%s\n' "$BD" "$NC"
printf '%s│%s   🎲  %s — نصب نسخهٔ %s          %s│%s\n' "$BD" "$NC" "$APP_NAME" "$VERSION" "$BD" "$NC"
printf '%s└───────────────────────────────────────────────┘%s\n\n' "$BD" "$NC"

if [ "$IS_TERMUX" -eq 1 ]; then ok "Termux شناسایی شد (${TERMUX_VERSION:-?})"; else warn "Termux نیست — روی لینوکس هم همین اسکریپت کار می‌کند"; fi

PYTHON="$(command -v python3 || command -v python || true)"

# ===========================================================================
#  ۱) پکیج‌های سیستم (خطا کشنده نیست)
# ===========================================================================
if [ -z "$PYTHON" ] && [ "$INSTALL_DEPS" -eq 1 ]; then
  log "پایتون نصب نیست → نصب با pkg/apt"
  if [ "$IS_TERMUX" -eq 1 ] && command -v pkg >/dev/null 2>&1; then
    pkg install -y python >/dev/null 2>&1
  elif command -v apt-get >/dev/null 2>&1; then
    sudo apt-get update -qq && sudo apt-get install -y -qq python3 python3-venv
  fi
  PYTHON="$(command -v python3 || command -v python || true)"
fi

if [ -z "$PYTHON" ]; then
  fail "پایتون پیدا نشد. دستی نصب کن:  pkg install python"
  printf '  بعد دوباره:  bash scripts/termux/install.sh\n'
  exit 1
fi
ok "پایتون: $("$PYTHON" -V 2>&1)"

if [ "$INSTALL_DEPS" -eq 1 ]; then
  missing=()
  command -v git  >/dev/null 2>&1 || missing+=(git)
  command -v curl >/dev/null 2>&1 || missing+=(curl)
  if [ "${#missing[@]}" -gt 0 ]; then
    log "نصب پکیج‌های لازم: ${missing[*]}"
    if [ "$IS_TERMUX" -eq 1 ] && command -v pkg >/dev/null 2>&1; then
      pkg install -y "${missing[@]}" >/dev/null 2>&1 || warn "نصب ${missing[*]} با pkg ناموفق بود (ادامه می‌دهیم)"
    elif command -v apt-get >/dev/null 2>&1; then
      sudo apt-get install -y -qq "${missing[@]}" >/dev/null 2>&1 || warn "نصب ${missing[*]} ناموفق بود"
    fi
    ok "مرحلهٔ پکیج‌های سیستم تمام شد (اگر چیزی نصب نشد، ادامه می‌دهیم)"
  fi
fi

# ===========================================================================
#  ۲) دستورهای shafaf — **اول از همه** نصب می‌شوند تا هرگز گم نشوند
# ===========================================================================
log "نصب دستورهای مدیریت (shafaf، shafaf-menu…)"
BIN_DIRS=()
if [ -n "${PREFIX:-}" ] && [ -d "${PREFIX}/bin" ]; then BIN_DIRS+=("${PREFIX}/bin"); fi
BIN_DIRS+=("$HOME/.local/bin")
mkdir -p "$HOME/.local/bin" 2>/dev/null || true

install_cli() {
  local dir="$1" name="$2" body="$3"
  mkdir -p "$dir" 2>/dev/null || return 1
  printf '%s\n' "$body" > "$dir/$name" 2>/dev/null || return 1
  chmod +x "$dir/$name" 2>/dev/null || return 1
  printf '%s' "$dir/$name" >> "${TMPLIST:-/dev/null}"
}

CLI_CREATED=0
for dir in "${BIN_DIRS[@]}"; do
  {
    printf '#!/usr/bin/env bash\n# ساخته‌شده توسط install.sh\n# اگر این فایل را جابه‌جا کردی، مسیر ROOT را عوض کن.\nROOT=%q\nexec bash "$ROOT/scripts/termux/service.sh" "$@"\n' "$ROOT"
  } > /tmp/.shafaf_wrapper.$$ 2>/dev/null || continue
  if cp /tmp/.shafaf_wrapper.$$ "$dir/shafaf" 2>/dev/null && chmod +x "$dir/shafaf"; then
    CLI_CREATED=1
    # میان‌برهای کوتاه
    for action in start stop restart status logs url ensure token; do
      printf '#!/usr/bin/env bash\nROOT=%q\nexec bash "$ROOT/scripts/termux/service.sh" %s "$@"\n' "$ROOT" "$action" > "$dir/shafaf-$action" 2>/dev/null && chmod +x "$dir/shafaf-$action"
    done
    printf '#!/usr/bin/env bash\nROOT=%q\nexec bash "$ROOT/scripts/termux/menu.sh"\n' "$ROOT" > "$dir/shafaf-menu" 2>/dev/null && chmod +x "$dir/shafaf-menu"
    printf '#!/usr/bin/env bash\nROOT=%q\nexec bash "$ROOT/scripts/termux/backup.sh" "$@"\n' "$ROOT" > "$dir/shafaf-backup" 2>/dev/null && chmod +x "$dir/shafaf-backup"
    printf '#!/usr/bin/env bash\nROOT=%q\nexec bash "$ROOT/scripts/termux/doctor.sh" "$@"\n' "$ROOT" > "$dir/shafaf-doctor" 2>/dev/null && chmod +x "$dir/shafaf-doctor"
  fi
  rm -f /tmp/.shafaf_wrapper.$$
done
# لانچر داخل خود اپ — بدون نیاز به PATH
if cp /tmp/.shafaf_wrapper.$$ "$ROOT/shafaf" 2>/dev/null || true; then :; fi
printf '#!/usr/bin/env bash\nROOT=%q\nexec bash "$ROOT/scripts/termux/service.sh" "$@"\n' "$ROOT" > "$ROOT/shafaf" 2>/dev/null && chmod +x "$ROOT/shafaf"

if [ "$CLI_CREATED" -eq 1 ]; then
  ok "دستورها نصب شدند (${BIN_DIRS[*]})"
else
  warn "نوشتن در مسیرهای عمومی ممکن نشد؛ از لانچر داخلی استفاده کن: ./shafaf start"
fi
command -v hash >/dev/null 2>&1 && hash -r 2>/dev/null || true

# ===========================================================================
#  ۳) virtualenv
# ===========================================================================
if [ "$FORCE" -eq 1 ] && [ -d "$VENV" ]; then
  log "پاک کردن venv قبلی (--force)"; rm -rf "$VENV"
fi

if [ ! -x "$VENV/bin/python" ]; then
  log "ساخت virtualenv…"
  if ! "$PYTHON" -m venv "$VENV" 2>/tmp/.shafaf_venv_err; then
    warn "venv نصب نشد: $(tail -n 2 /tmp/.shafaf_venv_err 2>/dev/null | tr '\n' ' ')"
    if [ "$IS_TERMUX" -eq 1 ] && command -v pkg >/dev/null 2>&1; then
      log "تلاش با  pkg install python-venv…"
      pkg install -y python-venv >/dev/null 2>&1
      "$PYTHON" -m venv "$VENV" 2>/dev/null || true
    fi
  fi
fi

if [ -x "$VENV/bin/python" ]; then
  ok "virtualenv آماده است"
  # shellcheck disable=SC1091
  . "$VENV/bin/activate"
  PY="$VENV/bin/python"
else
  warn "بدون virtualenv ادامه می‌دهیم (نصب در پایتون سیستم)"
  PY="$PYTHON"
fi

# ===========================================================================
#  ۴) وابستگی‌های پایتون (با چند تلاش؛ خطا کشنده نیست)
# ===========================================================================
if [ "$INSTALL_DEPS" -eq 1 ]; then
  REQ="$BACKEND/requirements.txt"
  if [ "$IS_TERMUX" -eq 1 ] && [ -f "$BACKEND/requirements-termux.txt" ]; then
    REQ="$BACKEND/requirements-termux.txt"; log "وابستگی سبک (Termux): $(basename "$REQ")"
  else
    log "وابستگی‌ها: $(basename "$REQ")"
  fi

  export PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
  "$PY" -m pip install --quiet --upgrade pip setuptools wheel >/dev/null 2>&1 || warn "به‌روزرسانی pip ناموفق (مهم نیست)"

  PIP_OK=0
  if "$PY" -m pip install -q -r "$REQ" 2>/tmp/.shafaf_pip_err; then
    PIP_OK=1
  else
    warn "نصب یک‌جا شکست خورد؛ تلاش دوم با --no-build-isolation…"
    if "$PY" -m pip install -q --no-build-isolation -r "$REQ" 2>>/tmp/.shafaf_pip_err; then
      PIP_OK=1
    fi
  fi

  if [ "$PIP_OK" -eq 1 ]; then
    ok "وابستگی‌های پایتون نصب شدند"
  else
    warn "نصب کامل ناموفق بود. بسته‌های اصلی را جداگانه امتحان می‌کنم…"
    for pkg in fastapi uvicorn sqlalchemy pydantic httpx python-multipart astronomy-engine lunar_python; do
      "$PY" -m pip install -q "$pkg" >/dev/null 2>&1 \
        && printf '   %s✓%s %s\n' "$G" "$NC" "$pkg" \
        || { printf '   %s✗%s %s\n' "$R" "$NC" "$pkg"; }
    done
    if "$PY" -c 'import fastapi, uvicorn, sqlalchemy' 2>/dev/null; then
      ok "هستهٔ لازم نصب شد (بقیه اختیاری‌اند)"
    else
      fail "هستهٔ پایتون نصب نشد. خروجی خطا:"
      tail -n 8 /tmp/.shafaf_pip_err 2>/dev/null | sed 's/^/     /'
      printf '     %sراه‌حل: pkg install rust clang make python-dev && دوباره اجرا کن%s\n' "$D" "$NC"
    fi
  fi
else
  warn "--no-deps: از نصب وابستگی‌ها صرف‌نظر شد"
fi

# ===========================================================================
#  ۵) .env
# ===========================================================================
gen_token() {
  if command -v openssl >/dev/null 2>&1; then openssl rand -hex 24
  else "$PY" -c 'import secrets; print(secrets.token_hex(24))' 2>/dev/null || echo "admin-$(date +%s)"; fi
}

if [ -f "$ENV_FILE" ] && [ "$FORCE" -eq 0 ]; then
  # مسیر دیتابیس همیشه باید داخل ~/.shafaf همین کاربر باشد؛
  # اگر .env قدیمی مسیر دیگری بدهد، فقط همان خط اصلاح می‌شود (توکن دست نمی‌خورد).
  _want="sqlite:///$STATE_DIR/shafaf.db"
  _have="$(sed -n 's/^DATABASE_URL=//p' "$ENV_FILE" | head -1)"
  if [ "$_have" != "$_want" ]; then
    warn ".env به مسیر دیگری اشاره می‌کرد ($_have) → اصلاح به مسیر جاری"
    cp "$ENV_FILE" "$ENV_FILE.bak.$(date +%s)" 2>/dev/null || true
    if grep -q '^DATABASE_URL=' "$ENV_FILE"; then
      _tmp="$(mktemp "${TMPDIR:-/tmp}/shafafenv.XXXXXX")"
      sed "s|^DATABASE_URL=.*|DATABASE_URL=$_want|" "$ENV_FILE" > "$_tmp" && cat "$_tmp" > "$ENV_FILE"
      rm -f "$_tmp"
    else
      printf 'DATABASE_URL=%s\n' "$_want" >> "$ENV_FILE"
    fi
    chmod 600 "$ENV_FILE" 2>/dev/null || true
  fi
  ok ".env آماده است"
else
  log "ساخت .env با توکن ادمین تصادفی"
  cat > "$ENV_FILE" <<EOF
# ساخته‌شده توسط scripts/termux/install.sh — $(date -u +%Y-%m-%dT%H:%M:%SZ)
DATABASE_URL=sqlite:///$STATE_DIR/shafaf.db
ADMIN_TOKEN=$(gen_token)
COOKIE_SECURE=0
CORS_ORIGINS=*
ALLOW_REGISTRATION=1
AI_PROVIDER=
OPENAI_API_KEY=
ANTHROPIC_API_KEY=
TELEGRAM_BOT_TOKEN=
EOF
  chmod 600 "$ENV_FILE" 2>/dev/null || true
  ok ".env ساخته شد"
fi
mkdir -p "$STATE_DIR" "$LOG_DIR" 2>/dev/null; chmod 700 "$STATE_DIR" 2>/dev/null || true
printf '%s' "$PORT" > "$STATE_DIR/port" 2>/dev/null || true

# ===========================================================================
#  ۶) seed (اختیاری؛ اگر شکست خورد سرویس باز هم بالا می‌آید)
# ===========================================================================
log "پر کردن دیتابیس…"
if ( cd "$BACKEND" && set -a && . "$ENV_FILE" && set +a && "$PY" scripts/seed.py ) 2>/tmp/.shafaf_seed_err; then
  ok "دیتابیس آماده است"
else
  warn "seed ناموفق بود (مهم نیست — سرویس خودش جداول را می‌سازد)"
  tail -n 3 /tmp/.shafaf_seed_err 2>/dev/null | sed 's/^/     /'
fi

# ===========================================================================
#  ۷) اجرای خودکار
# ===========================================================================
if [ "$ENABLE_BOOT" -eq 1 ] && [ "$IS_TERMUX" -eq 1 ]; then
  log "فعال‌سازی اجرای خودکار پس از بوت"
  command -v pkg >/dev/null 2>&1 && pkg install -y termux-boot >/dev/null 2>&1
  mkdir -p "$HOME/.termux/boot"
  {
    echo '#!/data/data/com.termux/files/usr/bin/sh'
    echo 'termux-wake-lock 2>/dev/null'
    printf 'exec bash %q start --no-open\n' "$ROOT/scripts/termux/service.sh"
  } > "$HOME/.termux/boot/10-shafaf.sh"
  chmod +x "$HOME/.termux/boot/10-shafaf.sh"
  ok "اسکریپت بوت ساخته شد — اپ termux:boot را یک بار باز کن"
fi

if [ "$ENABLE_CRON" -eq 1 ]; then
  log "فعال‌سازی نگهبان با cron"
  if [ "$IS_TERMUX" -eq 1 ] && ! command -v crond >/dev/null 2>&1; then pkg install -y cronie >/dev/null 2>&1; fi
  ( crontab -l 2>/dev/null | grep -v 'shafaf/watchdog'; \
    echo "*/5 * * * * bash $ROOT/scripts/termux/service.sh ensure >/dev/null 2>&1 # shafaf/watchdog" ) | crontab - 2>/dev/null \
    && ok "نگهبان هر ۵ دقیقه چک می‌کند" || warn "crontab در دسترس نیست"
  [ "$IS_TERMUX" -eq 1 ] && { pgrep crond >/dev/null 2>&1 || crond 2>/dev/null; }
fi

# ===========================================================================
#  ۸) خودآزمایی + جمع‌بندی
# ===========================================================================
printf '\n'
bash "$ROOT/scripts/termux/doctor.sh" --quiet || true

printf '\n%s┌───────────────────────────────────────────────┐%s\n' "$G" "$NC"
printf '%s│%s  ✅ نصب تمام شد — نسخهٔ %s                  %s│%s\n' "$G" "$NC" "$VERSION" "$G" "$NC"
printf '%s└───────────────────────────────────────────────┘%s\n\n' "$G" "$NC"

FOUND_PATH="$(command -v shafaf 2>/dev/null || true)"
if [ -n "$FOUND_PATH" ]; then
  printf '  %sشروع:%s   shafaf start\n' "$BD" "$NC"
else
  printf '  %s⚠ دستور shafaf در PATH نیست — این را بزن:%s\n' "$Y" "$NC"
  printf '     %sexport PATH="$HOME/.local/bin:$PATH"%s\n' "$B" "$NC"
  printf '     %sیا مستقیم:%s  ./shafaf start\n' "$BD" "$NC"
fi
printf '  %sوضعیت:%s   shafaf status   %s|%s   منو: shafaf-menu   %s|%s   تشخیص: shafaf doctor\n' "$BD" "$NC" "$D" "$NC" "$D" "$NC"
printf '  %sآدرس:%s    http://127.0.0.1:%s\n' "$BD" "$NC" "$PORT"
if [ -f "$ENV_FILE" ]; then
  printf '  %sتوکن:%s    %s\n' "$BD" "$NC" "$(grep -E '^ADMIN_TOKEN=' "$ENV_FILE" | cut -d= -f2-)"
fi
printf '  %sدیتابیس:%s %s/shafaf.db\n' "$BD" "$NC" "$STATE_DIR"

if [ "${#FAILURES[@]}" -gt 0 ]; then
  printf '\n%s⚠ این موارد هشدار دادند (سرویس باز هم کار می‌کند):%s\n' "$Y" "$NC"
  for f in "${FAILURES[@]}"; do printf '   • %s\n' "$f"; done
fi
printf '\n  %sمعمای «command not found»؟  shafaf doctor%s\n\n' "$D" "$NC"
