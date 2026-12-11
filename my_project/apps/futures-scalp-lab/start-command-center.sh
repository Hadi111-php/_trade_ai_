#!/data/data/com.termux/files/usr/bin/bash
set -eu

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"
PWA_DIR="$REPO_ROOT/my_project/apps/futures-pwa"
STATE="${SCALPLAB_STATE_DIR:-$HOME/.local/state/scalp-center}"
mkdir -p "$STATE"

start_one() {
  name="$1"
  directory="$2"
  shift 2
  pidfile="$STATE/$name.pid"
  if [ -f "$pidfile" ] && kill -0 "$(cat "$pidfile")" 2>/dev/null; then
    echo "$name از قبل روشن است (PID $(cat "$pidfile"))."
    return
  fi
  (
    cd "$directory"
    nohup "$@" >> "$STATE/$name.log" 2>&1 </dev/null &
    echo $! > "$pidfile"
  )
  echo "$name روشن شد؛ لاگ: $STATE/$name.log"
}

stop_one() {
  name="$1"
  pidfile="$STATE/$name.pid"
  if [ -f "$pidfile" ]; then
    pid="$(cat "$pidfile")"
    kill "$pid" 2>/dev/null || true
    rm -f "$pidfile"
    echo "$name متوقف شد."
  fi
}

case "${1:-start}" in
  start)
    command -v python3 >/dev/null
    command -v node >/dev/null
    start_one engine "$SCRIPT_DIR" env PYTHONUNBUFFERED=1 python3 -u -m scalplab live --symbol BTCUSDT --coin BTC
    start_one dashboard "$PWA_DIR" env PORT=8787 node server.js
    echo "موتور: http://127.0.0.1:8788 | داشبورد: http://127.0.0.1:8787"
    echo "تایم‌فریم از SQLite، یا پیش‌فرض config.py (15m) خوانده می‌شود؛ در فرمان هاردکد نشده است."
    ;;
  stop)
    stop_one dashboard
    stop_one engine
    ;;
  status)
    for name in engine dashboard; do
      pidfile="$STATE/$name.pid"
      if [ -f "$pidfile" ] && kill -0 "$(cat "$pidfile")" 2>/dev/null; then
        echo "$name روشن است (PID $(cat "$pidfile"))."
      else
        echo "$name خاموش است."
      fi
    done
    ;;
  *)
    echo "استفاده: $0 {start|stop|status}"
    exit 2
    ;;
esac
