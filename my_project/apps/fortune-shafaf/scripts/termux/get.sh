#!/usr/bin/env bash
# =============================================================================
#  «کدکلاون» — فقط یک خط در Termux
# -----------------------------------------------------------------------------
#  این فایل را از گیت‌هاب باز کن و محتوایش را کپی کن، یا اجرا کن:
#
#     curl -fsSL https://raw.githubusercontent.com/Hadi111-php/_trade_ai_/arena/4eb95eea-trade-ai/my_project/apps/fortune-shafaf/scripts/termux/get.sh | bash
#
#  کاری که می‌کند: کلون/به‌روزرسانی مخزن + اجرای نصب‌کننده.
#  اگر مخزن از قبل هست، فقط pull می‌کند و ادامه می‌دهد.
# =============================================================================
set -Eeuo pipefail

REPO="${SHAFAF_REPO:-https://github.com/Hadi111-php/_trade_ai_.git}"
BRANCH="${SHAFAF_BRANCH:-arena/4eb95eea-trade-ai}"
DEST="${SHAFAF_DIR:-$HOME/_trade_ai_}"

G=$'\033[32m'; R=$'\033[31m'; Y=$'\033[33m'; B=$'\033[36m'; D=$'\033[2m'; NC=$'\033[0m'
say() { printf '%s▸%s %s\n' "$B" "$NC" "$*"; }
ok()  { printf '%s✓%s %s\n' "$G" "$NC" "$*"; }
die() { printf '%s✗%s %s\n' "$R" "$NC" "$*" >&2; exit 1; }

printf '\n%s🎲 نصب فال شفاف روی Termux%s\n\n' "$B" "$NC"
printf '%s  اگر وسط کار قطع شد، همین دستور را دوباره بزن — ادامه می‌دهد.%s\n\n' "$D" "$NC"

command -v git >/dev/null 2>&1 || {
  say "نصب گیت…"
  pkg install -y git || die "نصب گیت ناموفق بود. دستی: pkg install git"
}
command -v curl >/dev/null 2>&1 || pkg install -y curl >/dev/null 2>&1 || true

if [ -d "$DEST/.git" ]; then
  say "مخزن از قبل هست → به‌روزرسانی در $DEST"
  git -C "$DEST" fetch --depth 1 origin "$BRANCH"
  git -C "$DEST" checkout -q "$BRANCH" 2>/dev/null || true
  git -C "$DEST" pull --ff-only origin "$BRANCH" || {
    printf '%s!%s pull نشد (تغییرات محلی؟). ادامه با نسخهٔ موجود.\n' "$Y" "$NC"
  }
  ok "مخزن به‌روز است"
else
  say "کلون مخزن (شاخهٔ $BRANCH) در $DEST"
  git clone --depth 1 --branch "$BRANCH" "$REPO" "$DEST" || die "کلون ناموفق بود. اینترنت/آدرس را چک کن."
  ok "کلون شد"
fi

APP="$DEST/my_project/apps/fortune-shafaf"
[ -d "$APP" ] || die "پوشهٔ اپ پیدا نشد: $APP"

say "اجرای نصب‌کننده…"
# termux-setup.sh خودش PATH را درست می‌کند، سرویس را روشن می‌کند و
# آخرش دستور shafaf را قابل استفاده می‌کند.
exec bash "$APP/termux-setup.sh" "$@"
