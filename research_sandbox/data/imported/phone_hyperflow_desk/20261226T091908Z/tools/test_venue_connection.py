#!/usr/bin/env python3
"""Standalone connectivity + market-data test for Termux (PUBLIC data only, no API keys).

Usage:
  python3 hyperflow-desk/tools/test_venue_connection.py            # quick single ping
  python3 hyperflow-desk/tools/test_venue_connection.py --loop     # repeat every 15s
  python3 hyperflow-desk/tools/test_venue_connection.py --symbol ETH

This mirrors the exact public endpoints used by the live system:
  - Hyperliquid: POST https://api.hyperliquid.xyz/info  {"type":"allMids"}
  - Bitunix:     GET  https://fapi.bitunix.com/api/v1/futures/market/tickers?symbols=BTCUSDT
"""
from __future__ import annotations

import argparse
import json
import time
import urllib.request

HYPERLIQUID_INFO = "https://api.hyperliquid.xyz/info"
BITUNIX_TICKERS = "https://fapi.bitunix.com/api/v1/futures/market/tickers"

SYMBOLS = ["BTC", "ETH", "SOL"]
HL_SUFFIX = ""       # Hyperliquid allMids uses bare coins: "BTC", "ETH", "SOL"
BU_SUFFIX = "USDT"   # Bitunix perp naming


def _http_get_json(url: str, *, timeout: float = 15.0):
    req = urllib.request.Request(url, headers={"User-Agent": "HyperFlowDesk/1.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read(2 * 1024 * 1024).decode("utf-8"))


def _http_post_json(url: str, body: dict, *, timeout: float = 15.0):
    data = json.dumps(body, separators=(",", ":")).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={
        "User-Agent": "HyperFlowDesk/1.0",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read(2 * 1024 * 1024).decode("utf-8"))


def test_hyperliquid(symbols: list[str]) -> dict:
    t0 = time.perf_counter()
    mids = _http_post_json(HYPERLIQUID_INFO, {"type": "allMids"})
    if not isinstance(mids, dict):
        raise RuntimeError(f"Hyperliquid allMids returned unexpected shape: {type(mids)}")
    prices = {}
    for sym in symbols:
        key = f"{sym}{HL_SUFFIX}"
        px = mids.get(key)
        if px is not None:
            try:
                prices[sym] = float(px)
            except (TypeError, ValueError):
                prices[sym] = px
    dt = round((time.perf_counter() - t0) * 1000.0, 1)
    return {"ok": True, "ms": dt, "prices": prices}


def test_bitunix(symbols: list[str]) -> dict:
    prices = {}
    for sym in symbols:
        key = f"{sym}{BU_SUFFIX}"
        t0 = time.perf_counter()
        rows = _http_get_json(f"{BITUNIX_TICKERS}?symbols={key}")
        dt = round((time.perf_counter() - t0) * 1000.0, 1)
        # Bitunix returns either a list or {"data":[...]}
        data = rows
        if isinstance(rows, dict):
            data = rows.get("data", rows.get("result", rows))
        items = data if isinstance(data, list) else [data]
        item = next((r for r in items if isinstance(r, dict) and (r.get("symbol") == key or r.get("symbol") == sym)), None)
        if item is None:
            prices[sym] = None
            continue
        mark = item.get("markPrice") or item.get("lastPrice") or item.get("last")
        try:
            prices[sym] = float(mark)
        except (TypeError, ValueError):
            prices[sym] = mark
    return {"ok": True, "ms": 0.0, "prices": prices}


def run_once(symbols: list[str]) -> None:
    print("=" * 60)
    print(f"  VENUE CONNECTION TEST  ({time.strftime('%H:%M:%S')})")
    print("=" * 60)

    for name, fn in (("Hyperliquid", test_hyperliquid), ("Bitunix", test_bitunix)):
        try:
            res = fn(symbols)
            line = " | ".join(f"{s}={res['prices'].get(s)}" for s in symbols)
            print(f"  [OK] {name:<11} {res['ms']:>7.1f}ms  {line}")
        except Exception as e:  # noqa: BLE001
            print(f"  [FAIL] {name:<11} error: {type(e).__name__}: {e}")

    print()


def main() -> int:
    ap = argparse.ArgumentParser(description="Termux public venue connectivity test.")
    ap.add_argument("--symbol", action="append", default=None, help="Symbol to test (repeatable). Default BTC/ETH/SOL.")
    ap.add_argument("--loop", action="store_true", help="Repeat every 15 seconds until Ctrl+C.")
    ap.add_argument("--interval", type=float, default=15.0, help="Loop interval seconds (default 15).")
    args = ap.parse_args()

    symbols = [s.upper() for s in (args.symbol or SYMBOLS)]
    if args.loop:
        try:
            while True:
                run_once(symbols)
                time.sleep(args.interval)
        except KeyboardInterrupt:
            print("\nstopped.")
    else:
        run_once(symbols)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
