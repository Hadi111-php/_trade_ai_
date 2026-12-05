#!/usr/bin/env bash
# =============================================================================
#  فال شفاف — مدیریت سرویس (start / stop / restart / status / logs / url / ensure)
# -----------------------------------------------------------------------------
#  این اسکریپت به systemd وابسته نیست (اندروید systemd ندارد). سرویس با nohup
#  بالا می‌آید، PID و لاگ نگه داشته می‌شود و «ensure» برای نگهبان/cron است.
#
#  استفاده:
#     bash scripts/termux/service.sh start
#     bash scripts/termux/service.sh status
#     bash scripts/termux/service.sh logs -f
# =============================================================================
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
BACKEND="$ROOT/backend"
VENV="$ROOT/.venv"
STATE_DIR="${SHAFAF_STATE_DIR:-$HOME/.shafaf}"
ENV_FILE="${SHAFAF_ENV_FILE:-$ROOT/.env}"
PID_FILE="$STATE_DIR/shafaf.pid"
LOG_FILE="$STATE_DIR/logs/shafaf.log"
HOST="0.0.0.0"
PORT_FILE="$STATE_DIR/port"

GREEN=$'\033[32m'; RED=$'\033[31m'; YELLOW=$'\033[33m'; BLUE=$'\033[36m'; DIM=$'\033[2m'; NC=$'\033[0m'
ok()   { printf '%s✓%s %s\n' "$GREEN" "$NC" "$*"; }
warn() { printf '%s!%s %s\n' "$YELLOW" "$NC" "$*"; }
err()  { printf '%s✗%s %s\n' "$RED" "$NC" "$*" >&2; }
info() { printf '%s▸%s %s\n' "$BLUE" "$NC" "$*"; }

mkdir -p "$STATE_DIR/logs"
chmod 700 "$STATE_DIR" 2>/dev/null || true

# پورت: اولویت env → فایل ذخیره‌شده → ۸۰۰۰
if [ -z "${PORT:-}" ] && [ -f "$PORT_FILE" ]; then
  PORT="$(tr -dc '0-9' < "$PORT_FILE")"
fi
PORT="${PORT:-8000}"

# ---------------------------------------------------------------------------
# کمکی‌ها
# ---------------------------------------------------------------------------
pid_alive() {
  local pid="${1:-}"
  [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null
}

read_pid() {
  [ -f "$PID_FILE" ] && tr -dc '0-9' < "$PID_FILE" || true
}

is_running() {
  local pid; pid="$(read_pid)"
  if pid_alive "$pid"; then return 0; fi
  # پورت مشغول بودن کافی نیست (ممکن است سرویس دیگری باشد).
  # فقط اگر /api/health پاسخ «همان اپ» را بدهد، قبول می‌کنیم.
  if port_busy && health_ok; then return 0; fi
  return 1
}

port_busy() {
  # busybox/nc روی Termux؛ بدون نیاز به lsof
  if command -v ss >/dev/null 2>&1; then
    ss -ltn 2>/dev/null | grep -q ":$PORT "
  elif command -v netstat >/dev/null 2>&1; then
    netstat -ltn 2>/dev/null | grep -q ":$PORT "
  else
    (exec 3<>"/dev/tcp/127.0.0.1/$PORT") 2>/dev/null && { exec 3>&-; return 0; } || return 1
  fi
}

load_env() {
  if [ -f "$ENV_FILE" ]; then
    set -a
    # shellcheck disable=SC1090
    . "$ENV_FILE"
    set +a
  else
    warn "$ENV_FILE پیدا نشد؛ با env پیش‌فرض اجرا می‌شود (اول install.sh را بزن)."
  fi
  # اگر در .env پورت تعریف شده بود، احترام بگذار
  PORT="${PORT_OVERRIDE:-${PORT}}"
}

health_ok() {
  command -v curl >/dev/null 2>&1 || return 1
  curl -fsS --max-time 3 "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1
}

lan_ip() {
  if command -v ip >/dev/null 2>&1; then
    ip route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src") {print $(i+1); exit}}'
  elif command -v ifconfig >/dev/null 2>&1; then
    ifconfig 2>/dev/null | awk '/inet /{print $2; exit}' | sed 's/addr://'
  fi
}

# ---------------------------------------------------------------------------
# دستورها
# ---------------------------------------------------------------------------
do_start() {
  local no_open=0
  [ "${1:-}" = "--no-open" ] && no_open=1

  if is_running; then
    _p="$(read_pid || true)"
    ok "سرویس از قبل بالاست${_p:+ (PID $_p)} — آدرس: http://127.0.0.1:$PORT"
    return 0
  fi

  [ -d "$VENV" ] || { err "virtualenv پیدا نشد. اول: bash scripts/termux/install.sh"; return 1; }
  # shellcheck disable=SC1091
  source "$VENV/bin/activate"
  load_env

  # اطمینان از اینکه پورت آزاد است
  if port_busy; then
    err "پورت $PORT اشغال است. یا سرویس دیگری را ببند، یا: PORT=8090 shafaf start"
    return 1
  fi

  info "راه‌اندازی $([ -n "${IS_TERMUX:-}" ] && echo Termux || echo سرور) روی $HOST:$PORT"
  printf '%s' "$PORT" > "$PORT_FILE"
  cd "$BACKEND"
  : > "$LOG_FILE"

  # nohup + setsid اگر موجود باشد تا با بستن ترمینال نمیرد
  if command -v setsid >/dev/null 2>&1; then
    nohup setsid python -m uvicorn app.main:app --host "$HOST" --port "$PORT" --proxy-headers \
      >> "$LOG_FILE" 2>&1 &
  else
    nohup python -m uvicorn app.main:app --host "$HOST" --port "$PORT" --proxy-headers \
      >> "$LOG_FILE" 2>&1 &
  fi
  echo $! > "$PID_FILE"

  # نگه‌داشتن CPU بیدار در Termux
  if command -v termux-wake-lock >/dev/null 2>&1; then
    termux-wake-lock 2>/dev/null || true
  fi

  # انتظار برای health
  local i
  for i in $(seq 1 40); do
    if health_ok; then
      ok "سرویس بالاست (PID $(read_pid)) — http://127.0.0.1:$PORT"
      local ip; ip="$(lan_ip || true)"
      [ -n "$ip" ] && printf '  %sاز گوشی دیگر در همان وای‌فای:%s http://%s:%s\n' "$DIM" "$NC" "$ip" "$PORT"
      if [ "$no_open" -eq 0 ] && command -v termux-open-url >/dev/null 2>&1; then
        termux-open-url "http://127.0.0.1:$PORT" >/dev/null 2>&1 || true
      fi
      return 0
    fi
    if ! pid_alive "$(read_pid)"; then
      err "سرویس بالا نیامد. آخرین خطوط لاگ:"
      tail -n 25 "$LOG_FILE" || true
      return 1
    fi
    sleep 0.5
  done

  warn "سرویس اجرا شد ولی health پاسخ نداد (ممکن است کند باشد). لاگ:"
  tail -n 25 "$LOG_FILE" || true
  return 0
}

do_stop() {
  local pid; pid="$(read_pid)"
  if ! pid_alive "$pid"; then
    if port_busy; then
      warn "PID نداریم ولی پورت $PORT مشغول است — تلاش برای پیدا کردن پروسه"
      if command -v pkill >/dev/null 2>&1; then
        pkill -f "uvicorn app.main:app.*--port $PORT" 2>/dev/null || true
      fi
      sleep 1
    fi
    rm -f "$PID_FILE"
    ok "سرویس خاموش بود"
    return 0
  fi

  info "توقف سرویس (PID $pid)"
  kill -TERM "$pid" 2>/dev/null || true
  local i
  for i in $(seq 1 20); do
    pid_alive "$pid" || break
    sleep 0.25
  done
  if pid_alive "$pid"; then
    warn "پاسخ نداد؛ SIGKILL"
    kill -KILL "$pid" 2>/dev/null || true
  fi
  rm -f "$PID_FILE"
  if command -v termux-wake-unlock >/dev/null 2>&1; then
    termux-wake-unlock 2>/dev/null || true
  fi
  ok "سرویس خاموش شد"
}

do_restart() {
  do_stop || true
  sleep 0.4
  do_start "$@"
}

do_status() {
  local pid; pid="$(read_pid)"
  if pid_alive "$pid"; then
    printf '%s●%s سرویس %sبالاست%s (PID %s)\n' "$GREEN" "$NC" "$GREEN" "$NC" "$pid"
  elif port_busy; then
    printf '%s●%s پورت %s مشغول است ولی PID ثبت‌شده نیست\n' "$YELLOW" "$NC" "$PORT"
  else
    printf '%s○%s سرویس خاموش است\n' "$RED" "$NC"
  fi

  printf '  آدرس محلی : http://127.0.0.1:%s\n' "$PORT"
  local ip; ip="$(lan_ip || true)"; [ -n "$ip" ] && printf '  آدرس شبکه : http://%s:%s\n' "$ip" "$PORT"
  printf '  لاگ       : %s\n' "$LOG_FILE"
  printf '  دیتابیس   : %s/shafaf.db\n' "$STATE_DIR"

  if health_ok; then
    local json
    json="$(curl -fsS --max-time 3 "http://127.0.0.1:$PORT/api/health" 2>/dev/null || echo '{}')"
    printf '  سلامت     : %s✓%s ' "$GREEN" "$NC"
    printf '%s\n' "$json" | python -c 'import json,sys
d=json.load(sys.stdin)
print("v%s · کارت %s · مقاله %s · موتور %s" % (d.get("version"), d.get("tarot_cards"), d.get("education_posts"), d.get("astro_engine")))' 2>/dev/null || printf 'ok\n'
  else
    printf '  سلامت     : %s✗ پاسخ نمی‌دهد%s\n' "$RED" "$NC"
  fi
}

do_logs() {
  if [ "${1:-}" = "-f" ] || [ "${1:-}" = "--follow" ]; then
    info "دنبال کردن لاگ (Ctrl+C برای خروج)"
    tail -n 60 -f "$LOG_FILE"
  else
    tail -n "${1:-60}" "$LOG_FILE" 2>/dev/null || warn "لاگی نیست."
  fi
}

do_url() {
  local ip; ip="$(lan_ip || true)"
  echo "http://127.0.0.1:$PORT"
  [ -n "$ip" ] && echo "http://$ip:$PORT"
}

do_ensure() {
  # برای cron / termux-boot: اگر خاموش بود، بی‌صدا روشن کن
  if is_running && health_ok; then
    exit 0
  fi
  do_start --no-open >/dev/null 2>&1 || exit 1
}

do_token() {
  if [ -f "$ENV_FILE" ]; then
    grep -E '^ADMIN_TOKEN=' "$ENV_FILE" | cut -d= -f2-
  else
    err ".env نیست"
    return 1
  fi
}

# ---------------------------------------------------------------------------
# مسیر‌دهی
# ---------------------------------------------------------------------------
cmd="${1:-status}"
shift || true

case "$cmd" in
  start)          do_start "$@" ;;
  stop)           do_stop ;;
  restart)        do_restart "$@" ;;
  status|st)      do_status ;;
  logs|log)       do_logs "$@" ;;
  url)            do_url ;;
  ensure|watch)   do_ensure ;;
  token)          do_token ;;
  doctor|diag|healthcheck)
                  exec bash "$ROOT/scripts/termux/doctor.sh" "$@" ;;
  version|-V|--version)
                  printf 'shafaf %s\n' "0.2.1" ;;
  help|-h|--help)
    sed -n '3,16p' "$0" | sed 's/^# \?//' ;;
  *)
    err "دستور ناشناخته: $cmd"
    echo "دستورهای مجاز: start | stop | restart | status | logs [-f] | url | ensure | token | doctor | version"
    exit 1 ;;
esac
