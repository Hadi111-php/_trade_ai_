#!/data/data/com.termux/files/usr/bin/bash
set -eu

if [ -z "${PREFIX:-}" ] || [ ! -d "$PREFIX/bin" ]; then
    echo "این نصب‌کننده فقط داخل Termux اجرا می‌شود." >&2
    exit 2
fi

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
install -m 755 "$SCRIPT_DIR/tpfiles.py" "$PREFIX/bin/tpfiles"
echo "نصب شد. برای اجرا بنویس: tpfiles"
