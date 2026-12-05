#!/usr/bin/env bash
# =============================================================================
#  فال شفاف — نصب با یک خط در Termux
# -----------------------------------------------------------------------------
#      curl -fsSL https://raw.githubusercontent.com/Hadi111-php/_trade_ai_/arena/4eb95eea-trade-ai/my_project/apps/fortune-shafaf/scripts/termux/get.sh | bash
#
#  کاری که می‌کند: کلون/به‌روزرسانی مخزن + اجرای نصب‌کننده (termux-setup.sh).
#  اگر مخزن از قبل هست، فقط pull می‌کند و ادامه می‌دهد.
#
#  اصل طراحی: هیچ مرحله‌ای باعث «مرگ زودهنگام» نمی‌شود.
#  (قبلاً set -e اینجا بود و یک خطای pkg/git کل نصب را قبل از ساخت shafaf متوقف می‌کرد.)
# =============================================================================
set -uo pipefail

REPO="${SHAFAF_REPO:-https://github.com/Hadi111-php/_trade_ai_.git}"
BRANCH="${SHAFAF_BRANCH:-arena/4eb95eea-trade-ai}"
DEST="${SHAFAF_DIR:-$HOME/_trade_ai_}"

G=$'\033[32m'; R=$'\033[31m'; Y=$'\033[33m'; B=$'\033[36m'; D=$'\033[2m'; NC=$'\033[0m'
say() { printf '%s▸%s %s\n' "$B" "$NC" "$*"; }
ok()  { printf '%s✓%s %s\n' "$G" "$NC" "$*"; }
warn() { printf '%s!%s %s\n' "$Y" "$NC" "$*"; }
die() { printf '%s✗%s %s\n' "$R" "$NC" "$*" >&2; exit 1; }

printf '\n%s🎲 نصب فال شفاف روی Termux%s\n\n' "$B" "$NC"
printf '%s  اگر وسط کار قطع شد، همین دستور را دوباره بزن — ادامه می‌دهد.%s\n\n' "$D" "$NC"

# ---------------------------------------------------------------------------
#  ۱) پیش‌نیازها — اگر نشد، تلاش می‌کنیم ادامه بدهیم نه اینکه بمیریم
# ---------------------------------------------------------------------------
have() { command -v "$1" >/dev/null 2>&1; }

if ! have git; then
  say "نصب گیت…"
  if have pkg; then
    pkg install -y git >/dev/null 2>&1 || warn "pkg install git ناموفق بود"
  fi
fi
if ! have git; then
  die "گیت نصب نشد. یک‌بار دستی بزن:  pkg update && pkg install -y git   بعد همین دستور را تکرار کن."
fi

have curl || { have pkg && pkg install -y curl >/dev/null 2>&1; } || true

# ---------------------------------------------------------------------------
#  ۲) مخزن: کلون یا به‌روزرسانی (هر خطا غیرکشنده است)
# ---------------------------------------------------------------------------
if [ -d "$DEST/.git" ]; then
  say "مخزن از قبل هست → به‌روزرسانی در $DEST"
  git -C "$DEST" fetch --depth 1 origin "$BRANCH" >/dev/null 2>&1 \
    || warn "fetch نشد (اینترنت؟). با نسخهٔ موجود ادامه می‌دهیم."
  git -C "$DEST" checkout -q "$BRANCH" 2>/dev/null || true
  git -C "$DEST" pull --ff-only origin "$BRANCH" >/dev/null 2>&1 \
    || warn "pull نشد (تغییرات محلی؟). با نسخهٔ موجود ادامه می‌دهیم."
  ok "مخزن آماده است"
elif [ -d "$DEST" ] && [ -n "$(ls -A "$DEST" 2>/dev/null)" ]; then
  # پوشه هست ولی مخزن گیت نیست
  warn "$DEST هست ولی مخزن گیت نیست → کلون تازه در کنارش"
  DEST="$DEST-new"
  say "کلون در $DEST"
  git clone --depth 1 --branch "$BRANCH" "$REPO" "$DEST" \
    || die "کلون ناموفق بود. اینترنت یا آدرس $REPO را چک کن."
  ok "کلون شد"
else
  say "کلون مخزن (شاخهٔ $BRANCH) در $DEST"
  git clone --depth 1 --branch "$BRANCH" "$REPO" "$DEST" \
    || die "کلون ناموفق بود. اینترنت یا آدرس $REPO را چک کن."
  ok "کلون شد"
fi

APP="$DEST/my_project/apps/fortune-shafaf"
if [ ! -d "$APP" ]; then
  die "پوشهٔ اپ پیدا نشد: $APP  (شاخهٔ $BRANCH را چک کن)"
fi

# ---------------------------------------------------------------------------
#  ۳) نصب واقعی
# ---------------------------------------------------------------------------
say "اجرای نصب‌کننده…"
# termux-setup.sh خودش PATH را درست می‌کند، سرویس را روشن می‌کند و
# آخرش دستور shafaf را قابل استفاده می‌کند.
exec bash "$APP/termux-setup.sh" "$@"
