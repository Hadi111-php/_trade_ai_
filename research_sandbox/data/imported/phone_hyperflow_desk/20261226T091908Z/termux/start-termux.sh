#!/data/data/com.termux/files/usr/bin/bash
# ============================================================
# HyperFlow Desk — Termux start (keep-alive runner)
# Holds a wake-lock and restarts the server automatically if it
# ever exits. Default mode is PAPER (fully simulated, no real
# exchange orders). Stop with Ctrl+C (or kill the process).
# ============================================================
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_DIR="$(dirname "$SCRIPT_DIR")"          # .../hyperflow-desk
export HYPERFLOW_INSTANCE_MODE="${HYPERFLOW_INSTANCE_MODE:-PAPER}"
export PORT="${PORT:-8080}"
export HYPERFLOW_OBSERVER_PORT="${HYPERFLOW_OBSERVER_PORT:-8081}"
export PYTHONUNBUFFERED="1"

LOG_DIR="$APP_DIR/logs"
mkdir -p "$LOG_DIR"

# Keep the phone awake while the system runs.
termux-wake-lock 2>/dev/null || true
SERVER_OUTPUT=""
cleanup() {
    status=$?
    trap - INT TERM EXIT
    if [ -n "$SERVER_OUTPUT" ]; then rm -f "$SERVER_OUTPUT"; fi
    termux-wake-unlock 2>/dev/null || true
    exit "$status"
}
trap cleanup INT TERM EXIT

echo "== HyperFlow Desk starting (mode: $HYPERFLOW_INSTANCE_MODE) =="
echo "== Main dashboard: http://localhost:$PORT =="
echo "== BrainScope:    http://localhost:$HYPERFLOW_OBSERVER_PORT =="
echo "== Log:           $LOG_DIR/server.log =="

cd "$APP_DIR"
if ! python3 -m py_compile core/*.py; then
    echo "[startup] PY_COMPILE_FAILED stage=python_compile; fix the core/*.py error above" >&2
    exit 1
fi

run_server() {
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
