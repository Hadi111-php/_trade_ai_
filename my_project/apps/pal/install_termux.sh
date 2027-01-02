#!/usr/bin/env bash
# PAL offline research lab: install for Termux (Android) or any Linux shell.
# Copies the code to $PAL_HOME (default ~/futures-scalp-pal). Never copies data/, experiments/,
# reports/, logs/, archive/ or config/local.json. Runs only a light smoke check, not the test suite.
# Offline and read-only. No network, no orders. Stops with a clear message on any failure.
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PAL_HOME="${PAL_HOME:-$HOME/futures-scalp-pal}"
PY="${PYTHON:-python3}"

die() { echo "INSTALL FAILED: $*" >&2; exit 1; }

echo "PAL install: source=$SRC  target=$PAL_HOME"

command -v "$PY" >/dev/null 2>&1 || die "python3 not found. In Termux run: pkg install python"
"$PY" -c 'import sys, sqlite3
assert sys.version_info >= (3, 10), "Python 3.10+ required, found " + sys.version.split()[0]' \
  || die "Python 3.10+ with the sqlite3 module is required"

"$PY" -m pal.termux_tools install-copy --src "$SRC" --dst "$PAL_HOME" >/dev/null 2>&1 \
  || die "copy failed (run from the PAL folder; PYTHONPATH must not point elsewhere)"

cd "$PAL_HOME"
mkdir -p data logs experiments reports archive

if [ ! -f config/local.json ]; then
  cp config/local.example.json config/local.json
  echo "created config/local.json from config/local.example.json (edit paths there if needed)"
else
  echo "kept existing config/local.json (not overwritten)"
fi

# Light smoke check only: config validation and the algorithm catalog. No experiments are run here.
"$PY" -m pal --config config/local.json lab list >/dev/null 2>&1 \
  || die "smoke check failed: python3 -m pal --config config/local.json lab list"
"$PY" -m pal.termux_tools status --config config/local.json >/dev/null 2>&1 \
  || die "status check failed: config/local.json is invalid (see: ./run_pal.sh status)"

echo "install OK: code and config are ready."

# Data check. Missing or mismatched data is reported as a failure, not hidden.
if ! ./run_pal.sh verify-data; then
  echo "" >&2
  echo "DATA CHECK FAILED. The install is complete, but the offline data is not ready." >&2
  echo "Copy data/bitunix_bybit_1m/ from the repository into:" >&2
  echo "  $PAL_HOME/offline_source/data/bitunix_bybit_1m/" >&2
  echo "Then run: ./run_pal.sh build-dataset   and   ./run_pal.sh verify-data" >&2
  exit 1
fi
echo "data check OK. Next: ./run_pal.sh build-dataset (once), then ./run_pal.sh status"
