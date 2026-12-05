#!/usr/bin/env bash
# =============================================================================
#  پشتیبان‌گیری و بازگردانی دیتابیس فال شفاف (SQLite)
#     bash scripts/termux/backup.sh              # ساخت نسخهٔ پشتیبان
#     bash scripts/termux/backup.sh --list       # فهرست پشتیبان‌ها
#     bash scripts/termux/backup.sh --restore X  # بازگردانی از فایل X
# =============================================================================
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
STATE_DIR="${SHAFAF_STATE_DIR:-$HOME/.shafaf}"
DB="$STATE_DIR/shafaf.db"
BACKUP_DIR="$STATE_DIR/backups"
KEEP=10

G=$'\033[32m'; R=$'\033[31m'; Y=$'\033[33m'; B=$'\033[36m'; D=$'\033[2m'; NC=$'\033[0m'

mkdir -p "$BACKUP_DIR"

case "${1:-}" in
  --list|-l)
    printf '%sپشتیبان‌های موجود در %s:%s\n\n' "$B" "$BACKUP_DIR" "$NC"
    found=0
    for f in "$BACKUP_DIR"/shafaf-*; do
      [ -e "$f" ] || continue
      found=1
      printf '  %-44s %7s  %s\n' "$(basename "$f")" "$(du -h "$f" | cut -f1)" "$(date -r "$f" '+%Y-%m-%d %H:%M' 2>/dev/null || echo '')"
    done
    [ "$found" -eq 1 ] || printf '  (خالی)\n'
    exit 0 ;;

  --restore|-r)
    src="${2:-}"
    [ -f "$src" ] || { printf '%s✗ فایل پیدا نشد: %s%s\n' "$R" "$src" "$NC"; exit 1; }
    cp "$DB" "$BACKUP_DIR/pre-restore-$(date +%Y%m%d-%H%M%S).db" 2>/dev/null || true
    cp "$src" "$DB"
    printf '%s✓ بازگردانی شد از %s%s\n' "$G" "$(basename "$src")" "$NC"
    printf '  برای اعمال: shafaf restart\n'
    exit 0 ;;
esac

[ -f "$DB" ] || { printf '%s✗ دیتابیس پیدا نشد: %s%s\n' "$R" "$DB" "$NC"; exit 1; }

STAMP="$(date +%Y%m%d-%H%M%S)"
OUT="$BACKUP_DIR/shafaf-$STAMP.db"

# SQLite در حال اجرا هم قابل کپی امن است، ولی اگر ابزار sqlite3 بود از .backup استفاده می‌کنیم
if command -v sqlite3 >/dev/null 2>&1; then
  sqlite3 "$DB" ".backup '$OUT'"
else
  cp "$DB" "$OUT"
fi
gzip -f "$OUT" 2>/dev/null || true
OUT_FINAL="$OUT"
[ -f "$OUT.gz" ] && OUT_FINAL="$OUT.gz"

printf '%s✓ پشتیبان ساخته شد:%s %s (%s)\n' "$G" "$NC" "$(basename "$OUT_FINAL")" "$(du -h "$OUT_FINAL" | cut -f1)"

# نگه‌داشتن فقط KEEP نسخهٔ آخر
count=$(ls -1t "$BACKUP_DIR"/shafaf-* 2>/dev/null | wc -l | tr -d ' ')
if [ "$count" -gt "$KEEP" ]; then
  ls -1t "$BACKUP_DIR"/shafaf-* | tail -n +$((KEEP + 1)) | while read -r old; do
    rm -f "$old"
  done
  printf '%s  نسخه‌های قدیمی‌تر از %s مورد پاک شدند%s\n' "$D" "$KEEP" "$NC"
fi

printf '  مسیر: %s\n' "$BACKUP_DIR"
printf '  %sبرای انتقال به PC: termux-setup-storage سپس cp به /sdcard%s\n' "$D" "$NC"
