#!/data/data/com.termux/files/usr/bin/bash
# ============================================================
# HyperFlow Desk — ONE-COMMAND ALL-BRAINS PAPER LAUNCHER (Termux)
# Starts ALL 4 workers + BOTH dashboards (100% PAPER, applied_to_live=false):
#   1) Main Dashboard      : http://localhost:8080
#      BrainScope Observer : http://localhost:8081
#      (b3_enabled=True, brain_c_enabled=1, v2_enabled=1, b4_enabled=1, bx_enabled=1)
#   2) 3-Mode Paper Shadow : C_HARVEST + D_HYBRID + 2F_FR_TO + B4 observer
#   3) Brain 1 L2 3-DB     : BTC / ETH / SOL Bitunix Paper (Maker-only, VOL_3.0x, KS1-3)
#   4) Live L2 Collector   : Bitunix + Hyperliquid L2 + OI + real Bitunix funding (10s)
# Stop everything cleanly with Ctrl+C.
# ============================================================
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_DIR="$(dirname "$SCRIPT_DIR")"
LOG_DIR="$APP_DIR/logs"
mkdir -p "$LOG_DIR"

export HYPERFLOW_INSTANCE_MODE="PAPER"
export HYPERFLOW_AUTO_PAPER_DEFAULT="1"
export PYTHONUNBUFFERED="1"
export PORT="${PORT:-8080}"
export HYPERFLOW_OBSERVER_PORT="${HYPERFLOW_OBSERVER_PORT:-8081}"

termux-wake-lock 2>/dev/null || true

SERVER_OUTPUT=""
cleanup() {
    status=$?
    trap - INT TERM EXIT
    echo
    echo "[stop] Shutting down all background workers cleanly..."
    kill "${PID_SHADOW:-}" "${PID_B1:-}" "${PID_L2:-}" 2>/dev/null || true
    if [ -n "$SERVER_OUTPUT" ]; then rm -f "$SERVER_OUTPUT"; fi
    termux-wake-unlock 2>/dev/null || true
    exit "$status"
}
trap cleanup INT TERM EXIT

cd "$APP_DIR"

# Fail fast on a syntax error instead of starting workers around a broken server.
if ! python3 -m py_compile core/*.py; then
    echo "[startup] PY_COMPILE_FAILED stage=python_compile; fix the core/*.py error above" >&2
    exit 1
fi

echo "============================================================"
echo " HyperFlow Desk — ALL BRAINS AUTO-PAPER (applied_to_live=false)"
echo " Main Dashboard      : http://localhost:$PORT"
echo " BrainScope Observer : http://localhost:$HYPERFLOW_OBSERVER_PORT"
echo " Logs                : $LOG_DIR"
echo " Stop                : Ctrl+C"
echo "============================================================"

# Ensure Brain_C is ON in existing SQLite DBs so Bitunix Paper wallet gets live quotes (fixes NO_BITUNIX_QUOTE)
python3 - <<'PYEOF'
import json, os, sqlite3, time
db = os.path.join("data", "hyperflow.sqlite3")
if os.path.exists(db):
    try:
        c = sqlite3.connect(db)
        c.execute(
            "INSERT OR REPLACE INTO settings(key, value_json, updated_at) VALUES(?, ?, ?)",
            ("brain_c_enabled", json.dumps(1), time.time()),
        )
        c.commit()
        row = c.execute("SELECT key, value_json FROM settings WHERE key='brain_c_enabled'").fetchone()
        c.close()
        print(f"[init] verified settings row -> {row} (fixes NO_BITUNIX_QUOTE)")
    except Exception as e:
        print(f"[init] ERROR updating brain_c_enabled: {e}")
PYEOF

# 1) 3-mode parallel Paper shadow runner (C, D, 2F + Brain 4 observer + KS1/KS2/KS3)
python3 tools/run_roll3f_shadow_live.py --live --poll-sec 900 >> "$LOG_DIR/roll3f_shadow.log" 2>&1 &
PID_SHADOW=$!
echo "[1/4] C + D + 2F Paper Shadow (pid=$PID_SHADOW) -> logs/roll3f_shadow.log"

# 2) Brain 1 L2 3-DB Bitunix Paper (BTC/ETH/SOL, Maker-only, VOL_3.0x, KS1/KS2/KS3)
python3 tools/run_brain1_l2_paper.py --venue bitunix --live --poll-sec 60 >> "$LOG_DIR/brain1_l2.log" 2>&1 &
PID_B1=$!
echo "[2/4] Brain 1 L2 3-DB Paper (pid=$PID_B1) -> logs/brain1_l2.log"

# 3) Live L2 + OI + real Bitunix funding collector
python3 tools/termux_collect_missing_data.py --live-l2 --poll-sec 10 >> "$LOG_DIR/l2_collector.log" 2>&1 &
PID_L2=$!
echo "[3/4] Live L2/OI/Funding Collector (pid=$PID_L2) -> logs/l2_collector.log"

# 4) Main HyperFlow Desk server (both dashboards 8080 & 8081)
echo "[4/4] Starting Main Server (8080) + BrainScope (8081)..."

run_server() {
    # Keep each attempt separate so an old traceback can never be mistaken for
    # the current failure.  The last tee prints to the terminal; the first one
    # persists the complete traceback in the durable log.
    SERVER_OUTPUT=$(mktemp)
    python3 -u -m core.server 2>&1 | tee -a "$LOG_DIR/server.log" | tee "$SERVER_OUTPUT"
    code=${PIPESTATUS[0]}
    if grep -q '\[STARTUP ERROR\]' "$SERVER_OUTPUT" || ! grep -q 'HyperFlow Desk running' "$SERVER_OUTPUT"; then
        echo "[server] FATAL_STARTUP stage=startup_or_early_exit log=$LOG_DIR/server.log; not restarting blindly" >&2
        rm -f "$SERVER_OUTPUT"
        SERVER_OUTPUT=""
        exit 1
    fi
    rm -f "$SERVER_OUTPUT"
    SERVER_OUTPUT=""
    return "$code"
}

while true; do
    run_server
    code=$?
    echo "$(date -u '+%Y-%m-%dT%H:%M:%SZ') [server] exit_code=$code log=$LOG_DIR/server.log; restarting in 5s..." >&2
    sleep 5
done
