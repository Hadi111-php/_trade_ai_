#!/usr/bin/env bash
# PAL offline research lab runner (Termux / Linux).
# Offline, read-only research only. No network, no API, no WebSocket, no orders.
# Heavy runs (gen2-dev, ingest) start only when you type the command.
set -euo pipefail

PAL_HOME="${PAL_HOME:-$HOME/futures-scalp-pal}"
PY="${PYTHON:-python3}"
CFG="${PAL_CONFIG:-config/local.json}"

die() { echo "ERROR: $*" >&2; exit 2; }

usage() {
  cat <<'USAGE'
usage: ./run_pal.sh <command> [args]

  status                 resolved paths, safety flags, and which inputs exist
  verify-data            sha256 of the manifest source CSVs and of the offline dataset (exit 2 on any mismatch)
  build-dataset          rebuild the offline dataset from the CSVs; kept only if its sha256 matches the plan
  validate               config and source schema check (exit 2 if not ready)
  lab-list               list registered algorithms
  gen2-dev --execute     DEVELOPMENT run on train and validation only (reads offline data; minutes)
  ingest [args]          copy rows from the read-only HyperFlow SQLite source into data/pal.db (explicit command only)
  export-json [--out F]  write one JSON export from committed pointers (default exports/pal_export.json)
  test                   unit tests (light, ~2 s)
  test-termux            Termux-specific checks
USAGE
}

cmd="${1:-help}"
if [ $# -gt 0 ]; then shift; fi

case "$cmd" in
  help|-h|--help) usage; exit 0 ;;
esac

[ -d "$PAL_HOME" ] || die "PAL_HOME not found: $PAL_HOME (run install_termux.sh first)"
cd "$PAL_HOME"
[ -f "$CFG" ] || die "config not found: $PAL_HOME/$CFG (run install_termux.sh, or copy config/local.example.json to config/local.json)"

case "$cmd" in
  status)        exec "$PY" -m pal.termux_tools status --config "$CFG" ;;
  verify-data)   exec "$PY" -m pal.termux_tools verify-data --config "$CFG" ;;
  build-dataset) exec "$PY" -m pal.termux_tools build-dataset --config "$CFG" ;;
  validate)      exec "$PY" -m pal --config "$CFG" validate ;;
  lab-list)      exec "$PY" -m pal --config "$CFG" lab list ;;
  gen2-dev)
    [ "${1:-}" = "--execute" ] || die "gen2-dev reads offline historical data. Pass --execute to confirm."
    exec "$PY" -m pal --config "$CFG" lab gen2 dev --plan config/gen2_dev_run_1_1_0.json --execute ;;
  ingest)        exec "$PY" -m pal --config "$CFG" ingest "$@" ;;
  export-json)
    out="exports/pal_export.json"
    if [ "${1:-}" = "--out" ]; then out="${2:?--out needs a path}"; fi
    exec "$PY" -m pal.termux_tools export-json --config "$CFG" --out "$out" ;;
  test)          exec "$PY" -m unittest discover -s tests ;;
  test-termux)   exec "$PY" -m unittest discover -s tests -p test_termux.py ;;
  *) echo "unknown command: $cmd" >&2; usage >&2; exit 2 ;;
esac
