#!/usr/bin/env bash
# =============================================================================
#  shafaf doctor — تشخیص و رفع مشکلات رایج
#     bash scripts/termux/doctor.sh           (یا: shafaf doctor)
#     bash scripts/termux/doctor.sh --fix     تلاش خودکار برای رفع
# =============================================================================
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
BACKEND="$ROOT/backend"
VENV="$ROOT/.venv"
STATE_DIR="${SHAFAF_STATE_DIR:-$HOME/.shafaf}"
ENV_FILE="$ROOT/.env"
FIX=0
QUIET=0
[ "${1:-}" = "--fix" ] && FIX=1
[ "${1:-}" = "--quiet" ] && QUIET=1

G=$'\033[32m'; R=$'\033[31m'; Y=$'\033[33m'; B=$'\033[36m'; D=$'\033[2m'; BD=$'\033[1m'; NC=$'\033[0m'
PROBLEMS=0
declare -a FIXES=()

say_ok()   { [ "$QUIET" -eq 1 ] || printf '  %s✓%s %s\n' "$G" "$NC" "$*"; }
say_bad()  { PROBLEMS=$((PROBLEMS + 1)); [ "$QUIET" -eq 1 ] || printf '  %s✗%s %s\n' "$R" "$NC" "$*"; }
say_warn() { [ "$QUIET" -eq 1 ] || printf '  %s!%s %s\n' "$Y" "$NC" "$*"; }
add_fix()  { FIXES+=("$1"); }

[ "$QUIET" -eq 1 ] || printf '\n%s🩺 خودآزمایی فال شفاف%s\n\n' "$BD" "$NC"

# ---------------------------------------------------------------------------
# ۱) محیط
# ---------------------------------------------------------------------------
if [ -n "${TERMUX_VERSION:-}" ] || [ -d /data/data/com.termux ]; then
  say_ok "Termux ${TERMUX_VERSION:-?} · اندروید ${ANDROID_VERSION:-?} · $(uname -m)"
else
  say_ok "لینوکس · $(uname -srm)"
fi

PY="${VENV}/bin/python"
[ -x "$PY" ] || PY="$(command -v python3 || true)"
if [ -n "$PY" ]; then say_ok "پایتون: $("$PY" -V 2>&1)"; else say_bad "پایتون پیدا نشد"; add_fix "pkg install python"; fi

# ---------------------------------------------------------------------------
# ۲) دستور shafaf در PATH  ← همان مشکلی که اکثراً رخ می‌دهد
# ---------------------------------------------------------------------------
FOUND_SH="$(command -v shafaf 2>/dev/null || true)"
if [ -n "$FOUND_SH" ]; then
  say_ok "دستور shafaf: $FOUND_SH"
else
  # فایل ساخته شده ولی فقط در PATH نیست؟ این «خرابی» نیست، فقط یک export لازم دارد.
  INSTALLED=""
  for cand in "${PREFIX:-}/bin/shafaf" "$HOME/.local/bin/shafaf" "$ROOT/shafaf"; do
    [ -x "$cand" ] && INSTALLED="$cand" && break
  done
  if [ -n "$INSTALLED" ]; then
    say_warn "دستور shafaf نصب است ($INSTALLED) ولی در PATH نیست"
    case ":$PATH:" in
      *":$HOME/.local/bin:"*)
        say_warn "مسیر ~/.local/bin در PATH هست ولی در انتهای آن است"
        add_fix 'export PATH="$HOME/.local/bin:$PATH"   # سپس ترمینال را ببند و باز کن' ;;
      *)
        add_fix 'export PATH="$HOME/.local/bin:$PATH"   # سپس ترمینال را ببند و باز کن' ;;
    esac
    add_fix "یا همین حالا مستقیم: $INSTALLED start"
  else
    say_bad "دستور shafaf نه نصب است و نه در PATH (همان «command not found»)"
    add_fix "bash $ROOT/scripts/termux/install.sh   # نصب دوباره، دستورها را می‌سازد"
    add_fix "یا بدون نصب: bash $ROOT/scripts/termux/service.sh start"
  fi
fi

# ---------------------------------------------------------------------------
# ۳) وابستگی‌ها
# ---------------------------------------------------------------------------
if [ -n "$PY" ]; then
  MISSING="$("$PY" - <<'PY' 2>/dev/null
mods = [("fastapi","fastapi"),("uvicorn","uvicorn"),("sqlalchemy","sqlalchemy"),
        ("pydantic","pydantic"),("httpx","httpx"),("astronomy","astronomy-engine"),
        ("lunar_python","lunar_python")]
bad = []
for mod, pkg in mods:
    try:
        __import__(mod)
    except Exception:
        bad.append(pkg)
print(" ".join(bad))
PY
)"
  if [ -z "$MISSING" ]; then
    say_ok "همهٔ وابستگی‌های پایتون نصب‌اند"
  else
    say_bad "این بسته‌ها نیستند: $MISSING"
    add_fix "cd $BACKEND && ../.venv/bin/pip install $( [ -f "$BACKEND/requirements-termux.txt" ] && echo '-r requirements-termux.txt' || echo '-r requirements.txt')"
  fi
fi

# ---------------------------------------------------------------------------
# ۴) فایل‌های لازم
# ---------------------------------------------------------------------------
for f in "$BACKEND/app/main.py" "$BACKEND/static/index.html" "$BACKEND/static/bundle.js" "$BACKEND/app/data/tarot_cards.json"; do
  if [ -f "$f" ]; then say_ok "هست: ${f#"$ROOT/"}"
  else say_bad "نیست: ${f#"$ROOT/"}"; add_fix "git pull   # فایل‌ها را کامل کن"; fi
done

if [ -f "$ENV_FILE" ]; then
  set -a; . "$ENV_FILE" 2>/dev/null; set +a
  say_ok ".env موجود است"
  perms="$(stat -c '%a' "$ENV_FILE" 2>/dev/null || stat -f '%Lp' "$ENV_FILE" 2>/dev/null || echo '?')"
  [ "$perms" = "600" ] || say_warn ".env مجوز $perms دارد (بهتر است 600) → chmod 600 .env"
else
  say_warn ".env نیست — با تنظیمات پیش‌فرض اجرا می‌شود"
  add_fix "bash $ROOT/scripts/termux/install.sh   # .env می‌سازد"
fi

# ---------------------------------------------------------------------------
# ۵) پورت و دیتابیس
# ---------------------------------------------------------------------------
PORT="${PORT:-$(cat "$STATE_DIR/port" 2>/dev/null || echo 8000)}"
say_ok "پورت: $PORT"
DB_PATH="${DATABASE_URL:-sqlite:///$STATE_DIR/shafaf.db}"; DB_PATH="${DB_PATH#sqlite:///}"
DB_PATH="${DB_PATH#sqlite://}"
if [ -f "$DB_PATH" ]; then
  say_ok "دیتابیس: $(du -h "$DB_PATH" | cut -f1) → $DB_PATH"
elif [ -f "$STATE_DIR/shafaf.db" ]; then
  say_ok "دیتابیس: $(du -h "$STATE_DIR/shafaf.db" | cut -f1) → $STATE_DIR/shafaf.db"
else
  say_warn "دیتابیس ساخته نشده — اولین اجرا خودش می‌سازد"
fi
[ -d "$STATE_DIR" ] || add_fix "mkdir -p $STATE_DIR"

# ---------------------------------------------------------------------------
# ۶) سرویس
# ---------------------------------------------------------------------------
if command -v curl >/dev/null 2>&1 && curl -fsS --max-time 3 "http://127.0.0.1:$PORT/api/health" >/tmp/.shafaf_health 2>/dev/null; then
  say_ok "سرویس پاسخ می‌دهد: $(head -c 120 /tmp/.shafaf_health)"
elif [ -n "$PY" ] && "$PY" - "$PORT" >/tmp/.shafaf_health 2>/dev/null <<'PYEOF'
import sys, urllib.request
port = sys.argv[1]
print(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3).read(200).decode())
PYEOF
then
  say_ok "سرویس پاسخ می‌دهد: $(head -c 120 /tmp/.shafaf_health)"
else
  say_warn "سرویس هم‌اکنون پاسخ نمی‌دهد (اگر روشن نیست طبیعی است)"
  [ -f "$STATE_DIR/logs/shafaf.log" ] && say_warn "آخرین خطای لاگ: $(grep -iE 'error|traceback|exception' "$STATE_DIR/logs/shafaf.log" 2>/dev/null | tail -n 1 | cut -c1-120)"
  add_fix "bash $ROOT/scripts/termux/service.sh start"
fi

# ---------------------------------------------------------------------------
# ۷) بیلد فرانت (فقط اگر Node باشد و باندل نباشد)
# ---------------------------------------------------------------------------
if [ ! -f "$BACKEND/static/bundle.js" ] && command -v node >/dev/null 2>&1; then
  say_warn "bundle.js نیست — ساخت با esbuild"
  bash "$BACKEND/static/build.sh" >/dev/null 2>&1 && say_ok "bundle.js ساخته شد"
fi

# ---------------------------------------------------------------------------
# جمع‌بندی
# ---------------------------------------------------------------------------
if [ "$PROBLEMS" -eq 0 ]; then
  [ "$QUIET" -eq 1 ] || printf '\n  %sهمه‌چیز سالم است ✅%s\n\n' "$G" "$NC"
  exit 0
fi

if [ "$QUIET" -eq 1 ]; then
  # حالت ساکت (برای CI): فقط کد خروج مهم است
  [ "$FIX" -eq 1 ] || exit 1
else
  printf '\n%s  %s مشکل پیدا شد. راه‌حل‌ها:%s\n' "$Y" "$PROBLEMS" "$NC"
  for i in "${!FIXES[@]}"; do printf '   %s) %s\n' "$((i + 1))" "${FIXES[$i]}"; done
  printf '\n'
fi

if [ "$FIX" -eq 1 ]; then
  printf '%s▸ تلاش برای رفع خودکار…%s\n' "$B" "$NC"
  # ۱) PATH
  case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) export PATH="$HOME/.local/bin:$PATH" ;; esac
  # ۲) بازسازی CLI
  bash "$ROOT/scripts/termux/install.sh" --no-deps >/tmp/.shafaf_repair 2>&1 && printf '  %s✓ دستورها بازسازی شدند%s\n' "$G" "$NC"
  # ۳) نصب وابستگی‌های گم‌شده
  if [ -n "${MISSING:-}" ] && [ -x "$VENV/bin/pip" ]; then
    # shellcheck disable=SC2086
    "$VENV/bin/pip" install -q $MISSING && printf '  %s✓ بسته‌های گم‌شده نصب شدند%s\n' "$G" "$NC"
  fi
  printf '\n  حالا امتحان کن:  %sshafaf start%s\n\n' "$BD" "$NC"
fi
exit 1
