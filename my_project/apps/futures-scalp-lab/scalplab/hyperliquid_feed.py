"""Public Hyperliquid L2/derivatives feed and local CSV feature recorder.

Uses only urllib.request and the standard library. No wallet, API key, or
signing is required for the public /info endpoint. Recorded observations can be
joined to candles as-of their close timestamp; future observations are excluded.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence

DEFAULT_ENDPOINT = "https://api.hyperliquid.xyz/info"
DEFAULT_COINS = ("BTC", "ETH", "SOL")
CSV_FIELDS = (
    "timestamp_ms", "timestamp_utc", "coin", "price", "mark_px", "mid_px",
    "best_bid", "best_ask", "spread_pct", "ob_imbalance_5",
    "ob_imbalance_10", "funding_rate", "open_interest", "oi_change_pct",
    "volume_24h_usd",
)


def _number(value, name: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid {name}: {value!r}") from exc
    if not math.isfinite(result):
        raise ValueError(f"non-finite {name}")
    return result


def _imbalance(bids: Sequence[dict], asks: Sequence[dict], depth: int) -> float:
    bid_size = sum(_number(level.get("sz"), "bid size")
                   for level in bids[:depth])
    ask_size = sum(_number(level.get("sz"), "ask size")
                   for level in asks[:depth])
    if bid_size < 0 or ask_size < 0:
        raise ValueError("order-book sizes cannot be negative")
    total = bid_size + ask_size
    return (bid_size - ask_size) / total if total > 0 else 0.0


def parse_l2_book(payload: dict) -> dict:
    """Parse one Hyperliquid ``l2Book`` response into top-of-book features."""
    levels = payload.get("levels")
    if not isinstance(levels, list) or len(levels) < 2:
        raise ValueError("l2Book response is missing bid/ask levels")
    bids, asks = levels[0], levels[1]
    if not bids or not asks:
        raise ValueError("l2Book response has an empty side")
    best_bid = _number(bids[0].get("px"), "best bid")
    best_ask = _number(asks[0].get("px"), "best ask")
    if best_bid <= 0 or best_ask <= 0 or best_ask < best_bid:
        raise ValueError("l2Book has invalid/crossed best prices")
    mid = (best_bid + best_ask) / 2.0
    return {
        "best_bid": best_bid,
        "best_ask": best_ask,
        "mid_px": mid,
        "spread_pct": (best_ask - best_bid) / mid * 100.0,
        "ob_imbalance_5": _imbalance(bids, asks, 5),
        "ob_imbalance_10": _imbalance(bids, asks, 10),
    }


def parse_meta_and_asset_ctxs(payload, coins: Sequence[str] = DEFAULT_COINS) -> dict:
    """Map ``metaAndAssetCtxs``' aligned universe/context arrays by coin name."""
    if not isinstance(payload, list) or len(payload) < 2:
        raise ValueError("metaAndAssetCtxs response must be [meta, assetCtxs]")
    meta, contexts = payload[0], payload[1]
    universe = meta.get("universe") if isinstance(meta, dict) else None
    if not isinstance(universe, list) or not isinstance(contexts, list):
        raise ValueError("metaAndAssetCtxs response is missing universe/assetCtxs")
    index_by_coin = {asset.get("name"): i for i, asset in enumerate(universe)
                     if isinstance(asset, dict) and asset.get("name")}
    result = {}
    for coin in coins:
        i = index_by_coin.get(coin)
        if i is None or i >= len(contexts) or not isinstance(contexts[i], dict):
            continue
        ctx = contexts[i]
        mark = _number(ctx.get("markPx"), f"{coin} markPx")
        funding = _number(ctx.get("funding"), f"{coin} funding")
        oi = _number(ctx.get("openInterest"), f"{coin} openInterest")
        # Hyperliquid's dayNtlVlm is quote-notional 24h volume. Keep a
        # base-volume fallback for unusual/older payload variants.
        volume = ctx.get("dayNtlVlm", ctx.get("dayBaseVlm", 0.0))
        result[coin] = {
            "funding_rate": funding,
            "open_interest": oi,
            "mark_px": mark,
            "volume_24h_usd": _number(volume, f"{coin} 24h volume"),
        }
    return result


class HyperliquidFeed:
    """Small public-info client, with an injectable opener for offline tests."""
    def __init__(self, endpoint: str = DEFAULT_ENDPOINT, timeout: float = 10.0,
                 opener=None):
        self.endpoint = endpoint
        self.timeout = float(timeout)
        self.opener = opener or urllib.request.urlopen

    def post_info(self, payload: dict):
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        request = urllib.request.Request(
            self.endpoint, data=body,
            headers={"Content-Type": "application/json",
                     "User-Agent": "scalplab-hyperliquid-feed/1.0"},
            method="POST")
        try:
            with self.opener(request, timeout=self.timeout) as response:
                raw = response.read()
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError(f"Hyperliquid request failed: {exc}") from exc
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("Hyperliquid returned invalid JSON") from exc

    def get_meta_and_contexts(self, coins: Sequence[str] = DEFAULT_COINS) -> dict:
        payload = self.post_info({"type": "metaAndAssetCtxs"})
        return parse_meta_and_asset_ctxs(payload, coins)

    def get_l2_features(self, coin: str) -> dict:
        payload = self.post_info({"type": "l2Book", "coin": coin})
        return parse_l2_book(payload)

    def sample_coin(self, coin: str, asset_ctx: dict,
                    previous_open_interest: Optional[float] = None,
                    timestamp_ms: Optional[int] = None) -> dict:
        book = self.get_l2_features(coin)
        oi = float(asset_ctx["open_interest"])
        change = None
        if previous_open_interest is not None and previous_open_interest > 0:
            change = (oi / previous_open_interest - 1.0) * 100.0
        ts = int(timestamp_ms if timestamp_ms is not None else time.time() * 1000)
        return {
            "timestamp_ms": ts,
            "timestamp_utc": datetime.fromtimestamp(
                ts / 1000.0, timezone.utc).isoformat(),
            "coin": coin,
            "price": asset_ctx.get("mark_px") or book["mid_px"],
            "mark_px": asset_ctx.get("mark_px"),
            **book,
            "funding_rate": asset_ctx["funding_rate"],
            "open_interest": oi,
            "oi_change_pct": change,
            "volume_24h_usd": asset_ctx["volume_24h_usd"],
        }


def _ensure_csv_header(path: str) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists() or target.stat().st_size == 0:
        with target.open("w", newline="", encoding="utf-8") as f:
            csv.DictWriter(f, fieldnames=CSV_FIELDS).writeheader()


def append_rows(path: str, rows: Sequence[dict]) -> None:
    """Append normalized observations to a CSV, creating its header once."""
    _ensure_csv_header(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
        for row in rows:
            writer.writerow({key: row.get(key) for key in CSV_FIELDS})


def record_hl(interval: float = 5.0, output: str = "data/hyperliquid_live.csv",
              coins: Sequence[str] = DEFAULT_COINS, samples: int = 0,
              endpoint: str = DEFAULT_ENDPOINT, timeout: float = 10.0,
              feed: Optional[HyperliquidFeed] = None, sleep=time.sleep,
              clock=time.time, printer=print) -> int:
    """Poll public L2/context endpoints and append one row per available coin.

    ``samples=0`` runs until Ctrl-C. Failed requests are reported and retried
    next cycle; no synthetic prices are written as if they were live data.
    """
    if interval <= 0 or timeout <= 0:
        raise ValueError("interval and timeout must be positive")
    if samples < 0:
        raise ValueError("samples cannot be negative")
    coins = tuple(dict.fromkeys(str(coin).strip().upper() for coin in coins))
    if not coins or any(not coin for coin in coins):
        raise ValueError("at least one non-empty coin is required")
    client = feed or HyperliquidFeed(endpoint=endpoint, timeout=timeout)
    last_oi: Dict[str, float] = {}
    cycles = 0
    written = 0
    _ensure_csv_header(output)
    try:
        while samples == 0 or cycles < samples:
            cycle_start = clock()
            cycles += 1
            rows = []
            try:
                contexts = client.get_meta_and_contexts(coins)
            except Exception as exc:
                printer(f"\n[Hyperliquid] meta/context unavailable: {exc}", flush=True)
                contexts = {}
            for coin in coins:
                ctx = contexts.get(coin)
                if ctx is None:
                    continue
                try:
                    row = client.sample_coin(
                        coin, ctx, previous_open_interest=last_oi.get(coin),
                        timestamp_ms=int(clock() * 1000))
                except Exception as exc:
                    printer(f"\n[Hyperliquid] {coin} book unavailable: {exc}", flush=True)
                    continue
                rows.append(row)
                last_oi[coin] = row["open_interest"]
            if rows:
                append_rows(output, rows)
                written += len(rows)
            now = datetime.fromtimestamp(clock(), timezone.utc).strftime("%H:%M:%S UTC")
            printer(f"\r[Hyperliquid] {now} | cycle={cycles} | "
                    f"rows={written} | latest={len(rows)}/{len(coins)} | "
                    f"csv={output}", end="", flush=True)
            if samples == 0 or cycles < samples:
                sleep(max(0.0, interval - (clock() - cycle_start)))
    except KeyboardInterrupt:
        printer("\n[Hyperliquid] recording stopped by user", flush=True)
    printer("", flush=True)
    return written


def _timeframe_ms(timeframe: str) -> int:
    value = str(timeframe).strip().lower()
    if value.endswith("m") and value[:-1].isdigit():
        return int(value[:-1]) * 60_000
    if value.endswith("h") and value[:-1].isdigit():
        return int(value[:-1]) * 3_600_000
    if value.endswith("d") and value[:-1].isdigit():
        return int(value[:-1]) * 86_400_000
    raise ValueError(f"unsupported candle timeframe for Hyperliquid join: {timeframe}")


def _timestamp_ms(row: dict) -> int:
    value = row.get("timestamp_ms") or row.get("timestamp") or row.get("ts")
    if value is not None and str(value).strip():
        number = int(float(value))
        # Accept timestamps expressed in seconds as well as milliseconds.
        return number * 1000 if number < 100_000_000_000 else number
    iso_value = row.get("timestamp_utc") or row.get("time")
    if iso_value:
        return int(datetime.fromisoformat(iso_value.replace("Z", "+00:00")).timestamp() * 1000)
    raise ValueError("feature CSV row has no usable timestamp")


def attach_recorded_features(candles, snapshots: List[Optional[dict]], csv_path: str,
                             symbol: str, timeframe: str,
                             max_staleness_ms: Optional[int] = None) -> int:
    """As-of join recorded HL features to candle-close snapshots, no lookahead.

    Only the latest record whose capture timestamp is <= candle close is used.
    Records older than two candle intervals (by default) are ignored. Missing
    data leaves neutral inputs and marks ``hl_available=0`` for candle-only use.
    Returns the number of snapshots with a matched HL observation.
    """
    coin = str(symbol).upper().replace("-PERP", "")
    for quote in ("USDT", "USDC", "USD"):
        if coin.endswith(quote):
            coin = coin[:-len(quote)]
            break
    interval_ms = _timeframe_ms(timeframe)
    max_staleness_ms = (2 * interval_ms if max_staleness_ms is None
                        else int(max_staleness_ms))
    rows = []
    with open(csv_path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            row_coin = (row.get("coin") or row.get("symbol") or "").upper()
            if row_coin != coin:
                continue
            try:
                ts = _timestamp_ms(row)
                normalized = {
                    "ob_imbalance_5": _number(row.get("ob_imbalance_5"), "ob_imbalance_5"),
                    "ob_imbalance_10": _number(row.get("ob_imbalance_10"), "ob_imbalance_10"),
                    "funding_rate": _number(row.get("funding_rate"), "funding_rate"),
                    "oi_change_pct": (0.0 if row.get("oi_change_pct") in (None, "") else
                                      _number(row.get("oi_change_pct"), "oi_change_pct")),
                }
            except (ValueError, TypeError):
                continue
            rows.append((ts, normalized))
    rows.sort(key=lambda item: item[0])
    times = [item[0] for item in rows]
    cursor = 0
    latest = None
    latest_ts = None
    matched = 0
    for candle, snap in zip(candles, snapshots):
        if snap is None:
            continue
        close_time = int(candle.ts) + interval_ms
        while cursor < len(rows) and times[cursor] <= close_time:
            latest_ts, latest = rows[cursor]
            cursor += 1
        snap["hl_available"] = 0.0
        snap["ob_imbalance_5"] = 0.0
        snap["ob_imbalance_10"] = 0.0
        snap["funding_rate"] = 0.0
        snap["oi_change_pct"] = 0.0
        if latest is None or close_time - latest_ts > max_staleness_ms:
            continue
        snap.update(latest)
        snap["hl_available"] = 1.0
        matched += 1
    return matched


def attach_if_available(candles, snapshots, config) -> int:
    """Optional config adapter; missing/unspecified logs preserve normal ML path."""
    path = getattr(config, "hl_features_csv", "")
    if not path or not os.path.isfile(path):
        return 0
    return attach_recorded_features(candles, snapshots, path,
                                    getattr(config, "symbol", "BTCUSDT"),
                                    getattr(config, "timeframe", "1h"))


def _record_cli(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="scalplab record_hl")
    parser.add_argument("--interval", type=float, default=5.0,
                        help="poll period in seconds (default: 5)")
    parser.add_argument("--out", default="data/hyperliquid_live.csv")
    parser.add_argument("--coins", nargs="+", default=list(DEFAULT_COINS))
    parser.add_argument("--samples", type=int, default=0,
                        help="number of polling cycles; 0 runs until Ctrl-C")
    parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT,
                        help="public Hyperliquid info endpoint")
    parser.add_argument("--timeout", type=float, default=10.0)
    args = parser.parse_args(argv)
    record_hl(interval=args.interval, output=args.out, coins=args.coins,
              samples=args.samples, endpoint=args.endpoint, timeout=args.timeout)
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    return _record_cli(argv)
