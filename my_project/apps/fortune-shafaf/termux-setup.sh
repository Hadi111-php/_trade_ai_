#!/usr/bin/env bash
# =============================================================================
#  termux-setup.sh — نصب «فال شفاف» با یک دستور، از داخل پوشهٔ اپ
#
#     bash termux-setup.sh
#
#  چه فرقی با install.sh دارد؟
#    - PATH را خودش درست می‌کند (خطای «shafaf: command not found» را رفع می‌کند)
#    - لینک shafaf را در چند مسیر می‌گذارد و به ~/.bashrc اضافه می‌کند
#    - در پایان خودش سرویس را روشن می‌کند
#
#  گزینه‌ها:  --no-start   فقط نصب کن، سرویس را روشن نکن
# =============================================================================
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NO_START=0
[ "${1:-}" = "--no-start" ] && NO_START=1

G=$'\033[32m'; R=$'\033[31m'; Y=$'\033[33m'; B=$'\033[36m'; D=$'\033[2m'; BD=$'\033[1m'; NC=$'\033[0m'
say() { printf '%s▸%s %s\n' "$B" "$NC" "$*"; }
ok()  { printf '%s✓%s %s\n' "$G" "$NC" "$*"; }
warn(){ printf '%s!%s %s\n' "$Y" "$NC" "$*"; }

printf '\n%s🎲 نصب فال شفاف — نسخهٔ راحت%s\n\n' "$BD" "$NC"

# ---------------------------------------------------------------------------
# ۱) نصب‌کنندهٔ اصلی
# ---------------------------------------------------------------------------
say "اجرای نصب‌کننده…"
bash "$ROOT/scripts/termux/install.sh" || true   # --no-start مال همین اسکریپت است، نه نصب‌کننده

# ---------------------------------------------------------------------------
# ۲) درست کردن PATH (قلب ماجرا)
# ---------------------------------------------------------------------------
BIN_DIRS=()
[ -n "${PREFIX:-}" ] && [ -d "${PREFIX}/bin" ] && BIN_DIRS+=("$PREFIX/bin")
BIN_DIRS+=("$HOME/.local/bin")
mkdir -p "$HOME/.local/bin" 2>/dev/null || true

# لینک/کپی در همهٔ مسیرهای ممکن
for dir in "${BIN_DIRS[@]}"; do
  for name in shafaf shafaf-menu shafaf-doctor shafaf-backup; do
    src="$dir/$name"
    [ -x "$src" ] && continue
    # اگر وجود ندارد، از نصب‌کننده یا لانچر داخلی بساز
    case "$name" in
      shafaf)         printf '#!/usr/bin/env bash\nROOT=%q\nexec bash "$ROOT/scripts/termux/service.sh" "$@"\n' "$ROOT" > "$dir/$name" ;;
      shafaf-menu)    printf '#!/usr/bin/env bash\nROOT=%q\nexec bash "$ROOT/scripts/termux/menu.sh"\n' "$ROOT" > "$dir/$name" ;;
      shafaf-doctor)  printf '#!/usr/bin/env bash\nROOT=%q\nexec bash "$ROOT/scripts/termux/doctor.sh" "$@"\n' "$ROOT" > "$dir/$name" ;;
      shafaf-backup)  printf '#!/usr/bin/env bash\nROOT=%q\nexec bash "$ROOT/scripts/termux/backup.sh" "$@"\n' "$ROOT" > "$dir/$name" ;;
    esac
    chmod +x "$dir/$name" 2>/dev/null || true
  done
done

# افزودن ~/.local/bin به PATH به‌صورت پایدار
MARK="# >>> shafaf >>>"
if ! grep -qF "$MARK" "$HOME/.bashrc" 2>/dev/null; then
  {
    echo ""
    echo "$MARK"
    echo 'case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) export PATH="$HOME/.local/bin:$PATH" ;; esac'
    echo "# <<< shafaf <<<"
  } >> "$HOME/.bashrc" 2>/dev/null
  ok "به ~/.bashrc اضافه شد (دفعهٔ بعد PATH خودکار درست است)"
fi
case ":$PATH:" in
  *":$HOME/.local/bin:"*) ;;
  *) export PATH="$HOME/.local/bin:$PATH" ;;
esac
hash -r 2>/dev/null || true

# ---------------------------------------------------------------------------
# ۳) بررسی نهایی
# ---------------------------------------------------------------------------
printf '\n'
if command -v shafaf >/dev/null 2>&1; then
  ok "دستور shafaf آماده است: $(command -v shafaf)"
else
  warn "shafaf در PATH نیست — از میان‌بُر استفاده کن:"
  printf '     %sbash %s/scripts/termux/run.sh start%s\n' "$B" "$ROOT" "$NC"
fi

# ---------------------------------------------------------------------------
# ۴) روشن کردن
# ---------------------------------------------------------------------------
if [ "$NO_START" -eq 0 ]; then
  say "روشن کردن سرویس…"
  if bash "$ROOT/scripts/termux/service.sh" start 2>&1; then
    PORT="$(cat "$HOME/.shafaf/port" 2>/dev/null || echo 8000)"
    printf '\n%s┌───────────────────────────────────────────┐%s\n' "$G" "$NC"
    printf '%s│%s  🎉 آماده است: http://127.0.0.1:%s   %s│%s\n' "$G" "$NC" "$PORT" "$G" "$NC"
    printf '%s└───────────────────────────────────────────┘%s\n' "$G" "$NC"
    printf '  %sتوکن ادمین:%s %s\n' "$BD" "$NC" "$(bash "$ROOT/scripts/termux/service.sh" token 2>/dev/null)"
    printf '  %sمنو:%s        shafaf-menu   %s|%s  تشخیص: shafaf doctor\n\n' "$BD" "$NC" "$D" "$NC"
  else
    warn "سرویس بالا نیامد — این را بزن: shafaf doctor"
  fi
fi
