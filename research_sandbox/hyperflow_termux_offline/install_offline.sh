#!/usr/bin/env bash
# HyperFlow Desk: offline Termux install (copy only; no git, no network, no data moves).
# Copies code (core/, web/, tools/) from the source snapshot into $HYPERFLOW_OFFLINE_HOME/app.
# Never writes to the source. Never copies or changes any .sqlite3 or data/ files.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="${HYPERFLOW_SRC:-$HERE/../data/imported/phone_hyperflow_desk/20261226T091908Z}"
DST="${HYPERFLOW_OFFLINE_HOME:-$HOME/hyperflow-offline}"
PY="${PYTHON:-python3}"

die() { echo "INSTALL FAILED: $*" >&2; exit 1; }

"$PY" -c 'import sys; assert sys.version_info >= (3, 10), sys.version' 2>/dev/null \
  || die "Python 3.10+ is required (Termux: pkg install python)"
"$PY" -c 'import sqlite3' 2>/dev/null || die "sqlite3 module missing"
[ -f "$SRC/core/server.py" ] || die "source snapshot not found: $SRC/core/server.py"

mkdir -p "$DST/app" "$DST/data/logs"
for d in core web tools; do
  [ -d "$SRC/$d" ] || die "source folder missing: $SRC/$d"
  rm -rf "$DST/app/$d"
  cp -r "$SRC/$d" "$DST/app/$d"
done
find "$DST/app" -name '__pycache__' -type d -prune -exec rm -rf {} +

cp "$HERE/run_offline.py" "$HERE/offline_guard.py" "$DST/"
cp -r "$HERE/tests" "$DST/tests"

# Static compile check of the copied server (light; no app startup, no network).
"$PY" -m py_compile "$DST/app/core/server.py" || die "py_compile failed for core/server.py"
find "$DST/app" -name '__pycache__' -type d -prune -exec rm -rf {} +

echo "install OK: $DST"
echo "next: cd \"$DST\" && $PY run_offline.py --check"
