#!/usr/bin/env python3
"""Termux-ready, pure-stdlib collector for ALL 3 missing datasets (read-only).

Collects (ZERO API keys, ZERO pip installs, ZERO trading endpoints):
  1. Long-horizon historical 15m candles (Bitunix + Hyperliquid) for BTC/ETH/SOL
     -> hyperflow-desk/data/collected/bitunix_{SYM}_15m.csv
     -> hyperflow-desk/data/collected/hl_{SYM}_15m.csv
     Fixes the "only 4 months -> ML overfits one regime" limitation.

  2. Live synchronized L2 orderbook + OI + Spread + Funding snapshots
     -> hyperflow-desk/data/collected/l2_snapshots_{SYM}_{YYYY-MM-DD}.csv
     Captures bid/ask depth imbalance_5/20, spread_bps, top-wall concentration,
     Hyperliquid openInterest, AND **real Bitunix fundingRate (%)**.
     Note: Bitunix returns fundingRate as a PERCENTAGE string (e.g. "0.0075" = 0.0075%).

Usage on Termux / VPS:
  # 1) One-shot historical backfill (e.g. 365 days of 15m candles for BTC/ETH/SOL):
  python3 tools/termux_collect_missing_data.py --backfill --days 365

  # 2) Continuous L2 + real Bitunix funding + HL OI collector (every 10 seconds):
  python3 tools/termux_collect_missing_data.py --live-l2 --poll-sec 10

  # 3) Offline verification:
  python3 tools/termux_collect_missing_data.py --selftest
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "data" / "collected"
SYMBOLS = ("BTC", "ETH", "SOL")
BITUNIX_URL = "https://fapi.bitunix.com"
HL_INFO_URL = "https://api.hyperliquid.xyz/info"
APPLIED_TO_LIVE = False


def _http_json(url: str, payload: dict[str, Any] | None = None, timeout: int = 12) -> Any:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"User-Agent": "hyperflow-termux-collector/1.0"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=("POST" if data else "GET"))
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def calc_l2_metrics(bids: list[tuple[float, float]], asks: list[tuple[float, float]]) -> dict[str, float]:
    """Compute spread, imbalance_5, imbalance_20, and wall concentration from sorted L2 levels."""
    if not bids or not asks:
        return {
            "best_bid": 0.0, "best_ask": 0.0, "spread_bps": 0.0,
            "imbalance_5": 0.0, "imbalance_20": 0.0,
            "bid_vol_20": 0.0, "ask_vol_20": 0.0,
            "bid_wall_ratio": 0.0, "ask_wall_ratio": 0.0,
        }
    bb, ba = bids[0][0], asks[0][0]
    mid = 0.5 * (bb + ba)
    spread_bps = (ba - bb) / mid * 10000.0 if mid > 0 else 0.0

    def _imb(n: int) -> float:
        bv = sum(sz for _, sz in bids[:n])
        av = sum(sz for _, sz in asks[:n])
        tot = bv + av
        return (bv - av) / tot if tot > 0 else 0.0

    b20 = [sz for _, sz in bids[:20]]
    a20 = [sz for _, sz in asks[:20]]
    bv20, av20 = sum(b20), sum(a20)
    b_wall = (max(b20) / bv20) if bv20 > 0 else 0.0
    a_wall = (max(a20) / av20) if av20 > 0 else 0.0
    return {
        "best_bid": round(bb, 6), "best_ask": round(ba, 6),
        "spread_bps": round(spread_bps, 4),
        "imbalance_5": round(_imb(5), 5),
        "imbalance_20": round(_imb(20), 5),
        "bid_vol_20": round(bv20, 4), "ask_vol_20": round(av20, 4),
        "bid_wall_ratio": round(b_wall, 4), "ask_wall_ratio": round(a_wall, 4),
    }


def _parse_bx_levels(raw: Any, reverse: bool) -> list[tuple[float, float]]:
    out = []
    for lv in raw if isinstance(raw, list) else []:
        if isinstance(lv, (list, tuple)) and len(lv) >= 2:
            p, s = _safe_float(lv[0]), _safe_float(lv[1])
            if p > 0 and s >= 0:
                out.append((p, s))
    out.sort(key=lambda x: x[0], reverse=reverse)
    return out


def _parse_hl_levels(raw: Any, reverse: bool) -> list[tuple[float, float]]:
    out = []
    for lv in raw if isinstance(raw, list) else []:
        if isinstance(lv, dict):
            p, s = _safe_float(lv.get("px")), _safe_float(lv.get("sz"))
            if p > 0 and s >= 0:
                out.append((p, s))
    out.sort(key=lambda x: x[0], reverse=reverse)
    return out


def backfill_bitunix_klines(symbol: str, days: int, interval: str = "15m", out_dir: Path = OUT_DIR) -> int:
    """Paginate backward through Bitunix public kline endpoint (limit=200)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    bx_sym = f"{symbol.upper()}USDT"
    csv_path = out_dir / f"bitunix_{symbol.upper()}_{interval}.csv"

    rows_by_ts: dict[int, tuple[int, float, float, float, float, float, float]] = {}
    if csv_path.exists():
        with csv_path.open("r", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                t = int(float(r["ts"]))
                rows_by_ts[t] = (
                    t, float(r["open"]), float(r["high"]), float(r["low"]),
                    float(r["close"]), float(r["base_vol"]), float(r["quote_vol"]),
                )

    now_ms = int(time.time() * 1000)
    target_ms = now_ms - int(days) * 86400 * 1000
    end_ms = now_ms
    pages = 0
    while end_ms > target_ms and pages < 200:
        url = f"{BITUNIX_URL}/api/v1/futures/market/kline?symbol={bx_sym}&interval={interval}&limit=200&endTime={end_ms}"
        resp = _http_json(url)
        data = resp.get("data", []) if isinstance(resp, dict) else []
        if not data:
            break
        oldest_ms = end_ms
        for row in data:
            t_raw = _safe_float(row.get("time"))
            if t_raw <= 0:
                continue
            t_ms = int(t_raw if t_raw > 1e12 else t_raw * 1000)
            t_sec = t_ms // 1000
            rows_by_ts[t_sec] = (
                t_sec,
                _safe_float(row.get("open")), _safe_float(row.get("high")),
                _safe_float(row.get("low")), _safe_float(row.get("close")),
                _safe_float(row.get("baseVol")), _safe_float(row.get("quoteVol")),
            )
            if t_ms < oldest_ms:
                oldest_ms = t_ms
        if oldest_ms >= end_ms:
            break
        end_ms = oldest_ms - 1
        pages += 1
        if pages == 1 or pages % 5 == 0:
            old_str = dt.datetime.fromtimestamp(oldest_ms / 1000.0, tz=dt.timezone.utc).strftime("%Y-%m-%d")
            print(f"  [Bitunix {bx_sym} {interval}] page {pages} | rows={len(rows_by_ts)} | oldest={old_str}", flush=True)
        time.sleep(0.25)

    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["ts", "open", "high", "low", "close", "base_vol", "quote_vol"])
        for t in sorted(rows_by_ts):
            w.writerow(rows_by_ts[t])
    print(f"[Bitunix {bx_sym} {interval}] saved {len(rows_by_ts)} rows -> {csv_path}", flush=True)
    return len(rows_by_ts)


def backfill_hl_klines(symbol: str, days: int, interval: str = "15m", out_dir: Path = OUT_DIR) -> int:
    """Paginate Hyperliquid public candleSnapshot endpoint."""
    out_dir.mkdir(parents=True, exist_ok=True)
    coin = symbol.upper()
    csv_path = out_dir / f"hl_{coin}_{interval}.csv"
    rows_by_ts: dict[int, tuple[int, float, float, float, float, float]] = {}

    now_ms = int(time.time() * 1000)
    step_days = 15  # keeps each response well under HL's ~5000 candle cap for 15m
    cur_end = now_ms
    target_ms = now_ms - int(days) * 86400 * 1000
    hl_pages = 0
    while cur_end > target_ms:
        cur_start = max(target_ms, cur_end - step_days * 86400 * 1000)
        payload = {
            "type": "candleSnapshot",
            "req": {"coin": coin, "interval": interval, "startTime": cur_start, "endTime": cur_end},
        }
        data = _http_json(HL_INFO_URL, payload=payload)
        if isinstance(data, list):
            for c in data:
                t_sec = int(_safe_float(c.get("t")) / 1000.0)
                if t_sec <= 0:
                    continue
                rows_by_ts[t_sec] = (
                    t_sec, _safe_float(c.get("o")), _safe_float(c.get("h")),
                    _safe_float(c.get("l")), _safe_float(c.get("c")), _safe_float(c.get("v")),
                )
        hl_pages += 1
        old_str = dt.datetime.fromtimestamp(cur_start / 1000.0, tz=dt.timezone.utc).strftime("%Y-%m-%d")
        print(f"  [Hyperliquid {coin} {interval}] chunk {hl_pages} | rows={len(rows_by_ts)} | from={old_str}", flush=True)
        cur_end = cur_start - 1
        time.sleep(0.35)

    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["ts", "open", "high", "low", "close", "volume"])
        for t in sorted(rows_by_ts):
            w.writerow(rows_by_ts[t])
    print(f"[Hyperliquid {coin} {interval}] saved {len(rows_by_ts)} rows -> {csv_path}", flush=True)
    return len(rows_by_ts)


L2_HEADER = [
    "ts", "utc", "symbol",
    "bx_best_bid", "bx_best_ask", "bx_spread_bps", "bx_imb_5", "bx_imb_20",
    "bx_bid_wall_ratio", "bx_ask_wall_ratio", "bx_funding_pct",
    "hl_mark_px", "hl_spread_bps", "hl_imb_5", "hl_imb_20",
    "hl_open_interest", "hl_funding_1h_pct", "hl_day_ntl_vlm", "basis_hl_bx_bps",
]


def collect_one_l2_round(symbols: tuple[str, ...] = SYMBOLS, out_dir: Path = OUT_DIR) -> int:
    """Capture one synchronized Bitunix L2 + Funding + Hyperliquid L2 + OI snapshot."""
    out_dir.mkdir(parents=True, exist_ok=True)
    now_ts = time.time()
    utc_dt = dt.datetime.fromtimestamp(now_ts, tz=dt.timezone.utc)
    day_str = utc_dt.strftime("%Y-%m-%d")
    utc_str = utc_dt.strftime("%Y-%m-%d %H:%M:%S")

    hl_meta_resp = _http_json(HL_INFO_URL, payload={"type": "metaAndAssetCtxs"})
    hl_ctx_map: dict[str, dict[str, Any]] = {}
    if isinstance(hl_meta_resp, list) and len(hl_meta_resp) >= 2:
        for asset, ctx in zip(hl_meta_resp[0].get("universe", []), hl_meta_resp[1]):
            hl_ctx_map[str(asset.get("name", "")).upper()] = ctx

    written = 0
    for sym in symbols:
        bx_sym = f"{sym}USDT"
        bx_d = _http_json(f"{BITUNIX_URL}/api/v1/futures/market/depth?symbol={bx_sym}&limit=50")
        bx_data = bx_d.get("data", {}) if isinstance(bx_d, dict) else {}
        bx_m = calc_l2_metrics(
            _parse_bx_levels(bx_data.get("bids"), True),
            _parse_bx_levels(bx_data.get("asks"), False),
        )
        # Bitunix fundingRate is ALREADY a percentage string (e.g. "0.0075" == 0.0075%)
        bx_fr_resp = _http_json(f"{BITUNIX_URL}/api/v1/futures/market/funding_rate?symbol={bx_sym}")
        fr_data = bx_fr_resp.get("data", {}) if isinstance(bx_fr_resp, dict) else {}
        if isinstance(fr_data, list):
            fr_data = fr_data[0] if fr_data else {}
        bx_funding_pct = _safe_float(fr_data.get("fundingRate"), 0.0)

        hl_book = _http_json(HL_INFO_URL, payload={"type": "l2Book", "coin": sym})
        hl_levels = hl_book.get("levels", [[], []]) if isinstance(hl_book, dict) else [[], []]
        hl_m = calc_l2_metrics(
            _parse_hl_levels(hl_levels[0], True),
            _parse_hl_levels(hl_levels[1], False),
        )
        ctx = hl_ctx_map.get(sym, {})
        hl_mark = _safe_float(ctx.get("markPx"))
        hl_oi = _safe_float(ctx.get("openInterest"))
        hl_fr_1h_pct = _safe_float(ctx.get("funding")) * 100.0  # HL decimal -> percent
        hl_vlm = _safe_float(ctx.get("dayNtlVlm"))

        bx_mid = 0.5 * (bx_m["best_bid"] + bx_m["best_ask"])
        basis_bps = ((hl_mark / bx_mid) - 1.0) * 10000.0 if (bx_mid > 0 and hl_mark > 0) else 0.0

        fp = out_dir / f"l2_snapshots_{sym}_{day_str}.csv"
        exists = fp.exists()
        with fp.open("a", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            if not exists:
                w.writerow(L2_HEADER)
            w.writerow([
                round(now_ts, 3), utc_str, sym,
                bx_m["best_bid"], bx_m["best_ask"], bx_m["spread_bps"],
                bx_m["imbalance_5"], bx_m["imbalance_20"],
                bx_m["bid_wall_ratio"], bx_m["ask_wall_ratio"],
                round(bx_funding_pct, 6),
                hl_mark, hl_m["spread_bps"], hl_m["imbalance_5"], hl_m["imbalance_20"],
                hl_oi, round(hl_fr_1h_pct, 6), hl_vlm, round(basis_bps, 3),
            ])
        written += 1
        time.sleep(0.15)
    return written


def run_selftest() -> None:
    assert APPLIED_TO_LIVE is False
    bids = [(100.0, 5.0), (99.9, 2.0), (99.8, 1.0), (99.7, 1.0), (99.6, 1.0)]
    asks = [(100.1, 1.0), (100.2, 1.0), (100.3, 1.0), (100.4, 1.0), (100.5, 1.0)]
    m = calc_l2_metrics(bids, asks)
    assert abs(m["spread_bps"] - 9.995) < 0.05
    assert abs(m["imbalance_5"] - (10.0 - 5.0) / 15.0) < 1e-4
    assert abs(m["bid_wall_ratio"] - 0.5) < 1e-4
    print("TERMUX_COLLECT_MISSING_DATA SELFTEST OK ->", json.dumps({"applied_to_live": False, "metrics": m}))


def main() -> None:
    ap = argparse.ArgumentParser(description="Termux pure-stdlib collector for Bitunix/HL history + L2/OI/funding")
    ap.add_argument("--backfill", action="store_true", help="Download historical 15m candles (Bitunix + HL)")
    ap.add_argument("--live-l2", action="store_true", help="Continuously capture L2 + OI + real Bitunix funding")
    ap.add_argument("--days", type=int, default=365)
    ap.add_argument("--interval", default="15m")
    ap.add_argument("--poll-sec", type=int, default=10)
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()

    if args.selftest:
        run_selftest()
        return

    if args.backfill:
        for sym in SYMBOLS:
            try:
                backfill_bitunix_klines(sym, days=args.days, interval=args.interval)
                backfill_hl_klines(sym, days=args.days, interval=args.interval)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                print(f"[WARN] {sym} backfill network error: {exc}")

    if args.live_l2:
        print(f"Starting live L2/OI/funding collector (every {args.poll_sec}s) -> {OUT_DIR}  [Ctrl+C to stop]")
        round_no = 0
        while True:
            try:
                n = collect_one_l2_round()
                round_no += 1
                if round_no == 1 or round_no % 6 == 0:
                    print(f"[{dt.datetime.now(tz=dt.timezone.utc).strftime('%H:%M:%S UTC')}] round={round_no} saved={n} symbols")
            except KeyboardInterrupt:
                print("\nStopped cleanly.")
                break
            except Exception as exc:
                print(f"[WARN] round failed (retrying in {args.poll_sec}s): {exc}")
            time.sleep(max(3, args.poll_sec))

    if not args.backfill and not args.live_l2:
        ap.print_help()


if __name__ == "__main__":
    main()
