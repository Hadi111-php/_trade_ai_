#!/usr/bin/env python3
"""
☁️ Cloud Signal Server & Anti-Sleep Watchdog (سرور ابری سیگنال و پایش دائمی)
-------------------------------------------------------------------------
طراح: هادی طباطبایی (TaHa111)

قابلیت‌ها:
1. پایش ۲۴ ساعته بازار فیوچرز از کندل‌های واقعی بسته‌شده (OKX V5 → Binance klines)
2. تولید سیگنال از اندیکاتورهای واقعی؛ بدون داده شبیه‌سازی‌شده (NO_DATA / STALE به‌جای قیمت ساختگی)
3. مکانیزم ضد خواب (Anti-Sleep Watchdog) جهت بیدار نگه‌داشتن سرور روی PythonAnywhere
4. تفکیک حساب‌های مستقل: حساب داداش هادی (Hadi) و حساب آقا پسر (Son)
5. اندپوینت‌های کامل REST API برای داشبورد موبایل
"""

import os
import sys
import time
import json
import threading
from flask import Flask, jsonify, request, send_from_directory

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from scalplab.cloud_signals import build_signal  # noqa: E402
from scalplab.api_auth import TOKEN_ENV, bind_host, check_request  # noqa: E402
from scalplab.platform_guard import WakeLock, self_ping  # noqa: E402

PORT = int(os.environ.get("PORT", 8899))
API_TOKEN = os.environ.get(TOKEN_ENV, "").strip()
KEEPALIVE_EVERY_CYCLES = 15   # حلقه هر ~10 ثانیه؛ ۱۵ چرخه ≈ ۲.۵ دقیقه
LAST_SELF_PING_OK = None

app = Flask(__name__)

# حافظه زنده سیگنال‌ها و تریدها
LATEST_SIGNALS = {}
TRADE_RECORDS = {
    "hadi": [],
    "son": []
}
SERVER_START_TIME = time.time()
LAST_PING_TIME = time.time()
WATCHDOG_CYCLES = 0

SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "BNBUSDT"]

def background_scanner_and_watchdog():
    """ترد پس‌زمینه اسکن دائم و پایش ضد خواب (Anti-Sleep Loop)"""
    global LATEST_SIGNALS, LAST_PING_TIME, WATCHDOG_CYCLES, LAST_SELF_PING_OK
    while True:
        try:
            WATCHDOG_CYCLES += 1
            LAST_PING_TIME = time.time()

            # اسکن تمام نمادها
            for sym in SYMBOLS:
                # فقط کندل‌های واقعی بسته‌شده؛ در صورت خطا وضعیت NO_DATA و قیمت None
                LATEST_SIGNALS[sym] = build_signal(sym)
                time.sleep(0.5)

            # Keep-Alive: درخواست loopback به خود سرور تا پشتهٔ شبکه و حلقه فعال بماند
            if WATCHDOG_CYCLES % KEEPALIVE_EVERY_CYCLES == 0:
                LAST_SELF_PING_OK = self_ping(f"http://127.0.0.1:{PORT}/api/ping")
                ok_count = sum(1 for v in LATEST_SIGNALS.values() if v.get("status") == "OK")
                print(f"♥ keep-alive cycle={WATCHDOG_CYCLES} self_ping={LAST_SELF_PING_OK} "
                      f"ok_signals={ok_count}/{len(LATEST_SIGNALS)}", flush=True)

        except Exception as e:
            print(f"⚠️ خطای واچ‌داگ: {e}", file=sys.stderr)

        time.sleep(10.0)


# راه‌اندازی ترد در پس‌زمینه
scanner_thread = threading.Thread(target=background_scanner_and_watchdog, daemon=True)
scanner_thread.start()


# ===================== احراز هویت =====================

PROTECTED_PATHS = ("/api/order", "/api/export")
PROTECTED_PREFIXES = ("/api/trades/",)


@app.before_request
def require_api_token():
    path = request.path
    if path not in PROTECTED_PATHS and not path.startswith(PROTECTED_PREFIXES):
        return None
    denied = check_request(request.headers, request.remote_addr, API_TOKEN)
    if denied:
        status, message = denied
        return jsonify({"status": "error", "message": message}), status
    return None


# ===================== اندپوینت‌های API سرور =====================

@app.route("/")
def index():
    uptime_min = int((time.time() - SERVER_START_TIME) / 60)
    return jsonify({
        "status": "ONLINE_ACTIVE",
        "service": "SkyGround Cloud Signal Server & Anti-Sleep Hub",
        "uptime_minutes": uptime_min,
        "watchdog_cycles": WATCHDOG_CYCLES,
        "symbols_tracked": len(LATEST_SIGNALS),
        "author": "Hadi Tabatabaei (TaHa111)",
        "accounts": ["hadi", "son"]
    })

@app.route("/api/health")
def health():
    return jsonify({
        "ok": True,
        "serverTime": time.time(),
        "watchdogCycles": WATCHDOG_CYCLES,
        "lastPing": LAST_PING_TIME,
        "symbols": list(LATEST_SIGNALS.keys())
    })

@app.route("/api/ping")
def ping():
    global LAST_PING_TIME
    LAST_PING_TIME = time.time()
    return jsonify({"pong": True, "time": LAST_PING_TIME})

@app.route("/api/signals")
def get_signals():
    """دریافت لیست تمام سیگنال‌های زنده"""
    return jsonify({
        "status": "success",
        "count": len(LATEST_SIGNALS),
        "signals": LATEST_SIGNALS,
        "timestamp": time.time()
    })

@app.route("/api/trades/<account_id>", methods=["GET", "POST"])
def manage_account_trades(account_id):
    """مدیریت مستقل معاملات حساب داداش هادی و آقا پسر"""
    acc = account_id.lower()
    if acc not in TRADE_RECORDS:
        TRADE_RECORDS[acc] = []

    if request.method == "POST":
        data = request.get_json() or {}
        TRADE_RECORDS[acc].append({
            **data,
            "recordedAt": time.time()
        })
        return jsonify({"status": "success", "message": f"معامله برای حساب {acc} ثبت شد."})

    return jsonify({
        "account": acc,
        "count": len(TRADE_RECORDS[acc]),
        "trades": TRADE_RECORDS[acc]
    })

@app.route("/api/order", methods=["POST"])
def execute_order():
    """ثبت درخواست سفارش (DRY RUN): فقط در دیتای حساب ثبت می‌شود و به صرافی ارسال نمی‌شود"""
    data = request.get_json() or {}
    account_id = data.get("account_id", "hadi")
    symbol = data.get("symbol", "BTCUSDT")
    side = data.get("side", "LONG")
    size = data.get("size", 50.0)

    # ثبت در دیتای حساب مورد نظر
    order_record = {
        "order_id": f"ord_{account_id}_{int(time.time()*1000)}",
        "account": account_id,
        "symbol": symbol,
        "side": side,
        "size_usdt": size,
        "status": "EXECUTED_DRY_RUN",
        "time": time.time()
    }
    if account_id not in TRADE_RECORDS:
        TRADE_RECORDS[account_id] = []
    TRADE_RECORDS[account_id].append(order_record)

    return jsonify({
        "status": "success",
        "message": f"سفارش {side} برای {symbol} در حساب {account_id} با موفقیت ثبت شد.",
        "order": order_record
    })

@app.route("/api/export")
def export_all():
    """خروجی کامل کل دیتای سرور، حساب‌ها و سیگنال‌ها"""
    return jsonify({
        "exportedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "signals": LATEST_SIGNALS,
        "trades": TRADE_RECORDS,
        "serverStats": {
            "uptimeSeconds": time.time() - SERVER_START_TIME,
            "watchdogCycles": WATCHDOG_CYCLES
        }
    })


if __name__ == "__main__":
    host = bind_host(API_TOKEN)
    wake = WakeLock()
    wake.install_exit_hooks()
    wake.acquire()
    if API_TOKEN:
        print(f"🔐 احراز هویت فعال است ({TOKEN_ENV}). bind روی {host}:{PORT}")
    else:
        print(f"⚠️  {TOKEN_ENV} تنظیم نشده؛ فقط loopback مجاز است. bind روی {host}:{PORT}")
    print(f"🚀 Cloud Signal Server running on {host}:{PORT}...")
    try:
        app.run(host=host, port=PORT, debug=False)
    finally:
        wake.release()
