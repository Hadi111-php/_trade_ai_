#!/data/data/com.termux/files/usr/bin/bash
# ============================================================
# HyperFlow Desk — network & data diagnostics (Termux)
# بررسی می‌کند مشکل «اتصال برقرار نمی‌شود» از کجاست:
#   DNS ← اینترنت ← VPN/پراکسی ← API صرافی‌ها ← داشبورد ← فایل‌های داده
# Usage:  bash check-network.sh
# ============================================================
set -u

APP_DIR="${HYPERFLOW_APP_DIR:-$HOME/futures-scalp-lab/hyperflow-desk}"

echo "========== HyperFlow diagnostics =========="

echo "[1/6] Environment (proxy/VPN vars)..."
env | grep -i "proxy" || echo "   no proxy env vars set (direct connection)"

echo "[2/6] DNS lookup api.hyperliquid.xyz ..."
python3 - <<'EOF'
import socket
try:
    ip = socket.gethostbyname("api.hyperliquid.xyz")
    print("   DNS OK ->", ip)
except OSError as exc:
    print("   DNS FAILED:", exc, "  <- if VPN is on, it is NOT routing Termux traffic")
EOF

echo "[3/6] Hyperliquid REST (market data)..."
python3 - <<'EOF'
import json, urllib.request
try:
    request = urllib.request.Request(
        "https://api.hyperliquid.xyz/info",
        data=json.dumps({"type": "meta"}).encode(),
        headers={"Content-Type": "application/json"}, method="POST",
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        payload = json.loads(response.read())
    print("   HYPERLIQUID OK —", len(payload.get("universe", [])), "assets (market data flows)")
except Exception as exc:
    print("   HYPERLIQUID FAILED:", type(exc).__name__, exc)
    print("   -> VPN is not routing this terminal's traffic, or the node blocks the exchange")
EOF

echo "[4/6] Bitunix REST (market data)..."
python3 - <<'EOF'
import json, urllib.request
try:
    request = urllib.request.Request(
        "https://fapi.bitunix.com/api/v1/futures/market/tickers?symbols=BTCUSDT",
        headers={"Accept": "application/json"}, method="GET",
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        payload = json.loads(response.read())
    ok = isinstance(payload, dict) and (payload.get("code") in (0, "0", None))
    print("   BITUNIX", "OK" if ok else "UNEXPECTED RESPONSE", "—", str(payload)[:120])
except Exception as exc:
    print("   BITUNIX FAILED:", type(exc).__name__, exc)
EOF

echo "[5/6] Local dashboards (8080 main + 8081 BrainScope)..."
python3 - <<'EOF'
import json, urllib.request
for port in (8080, 8081):
    url = f"http://127.0.0.1:{port}/api/health"
    try:
        with urllib.request.urlopen(url, timeout=3) as response:
            payload = json.loads(response.read())
        connection = payload.get("connection")
        if isinstance(connection, dict):
            state = connection.get("state")
            detail = connection.get("detail")
        else:
            state = connection
            detail = payload.get("detail")
        http = payload.get("http") or {}
        print(
            f"   DASHBOARD {port} OK — stream: {state} | {detail or ''} | "
            f"pid={http.get('pid')} dashboard={http.get('dashboard')} "
            f"live_auto_enabled={payload.get('live_auto_enabled')}"
        )
    except Exception as exc:
        print(
            f"   DASHBOARD {port} NOT RUNNING/UNREADABLE — {type(exc).__name__}: {exc}; "
            "check logs/server.log and port occupancy"
        )
EOF

echo "[6/6] Data files (training lives here)..."
for path in "$APP_DIR/data/hyperflow.sqlite3" "$APP_DIR/logs/hyperflow.jsonl" \
            "$APP_DIR/logs/hyperflow-digest.json" "$APP_DIR/data/brain_c_intel.sqlite3"; do
    file="${path##*/}"
    if [ -f "$path" ]; then
        size=$(du -h "$path" | cut -f1)
        echo "   FOUND  $path ($size)"
    else
        echo "   missing $path  <- fresh install; copy old data here to restore training"
    fi
done

echo "========== done =========="
