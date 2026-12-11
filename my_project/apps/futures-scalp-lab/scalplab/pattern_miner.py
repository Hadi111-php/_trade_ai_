"""Explainable pattern mining for closed PAPER trades and historical OHLC CSVs.

Standard-library only. SQLite outcomes use realized PnL (already net of the
engine's round-trip fee); CSV mode is explicitly a causal forward-return proxy,
not a claim about executed trades.
"""
from __future__ import annotations

import bisect
import csv
import json
import math
import os
import sqlite3
import statistics
from collections import defaultdict

from .storage import DEFAULT_DB_PATH

DEFAULT_FEE_BPS = 8.0
DEFAULT_MIN_SAMPLES = 3
CSV_HORIZON_BARS = 3


def _finite(value, default=None):
    try:
        result = float(value)
        return result if math.isfinite(result) else default
    except (TypeError, ValueError, OverflowError):
        return default


def _json_object(value):
    try:
        result = json.loads(value or "{}")
        return result if isinstance(result, dict) else {}
    except (TypeError, json.JSONDecodeError):
        return {}


def pattern_bucket(snapshot=None, market=None):
    """Return a stable, explainable context key; all inputs are as-of-signal."""
    snapshot = snapshot or {}
    market = market or {}
    regime = str(snapshot.get("regime") or market.get("regime") or "unknown").lower()
    regime = {"uptrend": "bull", "downtrend": "bear", "sideways": "range"}.get(regime, regime)
    if regime not in ("bull", "bear", "range"):
        regime = "unknown"
    imbalance = _finite(market.get("ob_imbalance_10", market.get("imbalance")))
    if imbalance is None:
        imbalance = _finite(market.get("ob_imbalance"))
    imbalance_bucket = ("unknown" if imbalance is None else
                        "buy" if imbalance > 0.2 else "sell" if imbalance < -0.2 else "balanced")
    funding = _finite(market.get("funding_rate", market.get("funding")))
    funding_bucket = ("unknown" if funding is None else
                      "positive" if funding > 0.0001 else
                      "negative" if funding < -0.0001 else "neutral")
    rsi = _finite(snapshot.get("rsi"))
    rsi_bucket = ("unknown" if rsi is None else
                  "oversold" if rsi < 35 else "overbought" if rsi > 65 else "mid")
    atr_pct = _finite(snapshot.get("atr_pct"))
    vol_bucket = ("unknown" if atr_pct is None else
                  "low" if atr_pct < 0.4 else "high" if atr_pct > 1.2 else "normal")
    return " | ".join((f"regime={regime}", f"imbalance={imbalance_bucket}",
                        f"funding={funding_bucket}", f"rsi={rsi_bucket}",
                        f"vol={vol_bucket}"))


def _metrics(rows):
    values = [_finite(row.get("net_bps"), 0.0) for row in rows]
    wins = [v for v in values if v > 0]
    losses = [v for v in values if v < 0]
    gross_win, gross_loss = sum(wins), abs(sum(losses))
    return {"samples": len(values),
            "win_rate": len(wins) / len(values) if values else 0.0,
            "avg_net_bps": sum(values) / len(values) if values else 0.0,
            "profit_factor": (gross_win / gross_loss if gross_loss else
                              (None if gross_win else 0.0))}


def _finite_pf(value):
    return value if value is None or math.isfinite(value) else None


def _aggregate(rows, key_name="pattern"):
    groups = defaultdict(list)
    for row in rows:
        groups[row.get(key_name, "unknown")].append(row)
    output = []
    for key, group in groups.items():
        metrics = _metrics(group)
        output.append({"key": key, "pattern": key, **metrics,
                       "profit_factor": _finite_pf(metrics["profit_factor"])})
    return output


class PatternMiner:
    def __init__(self, db_path=DEFAULT_DB_PATH, storage=None, min_samples=DEFAULT_MIN_SAMPLES,
                 fee_bps=DEFAULT_FEE_BPS):
        self.db_path = db_path
        self.storage = storage
        self.min_samples = max(1, int(min_samples))
        self.fee_bps = max(0.0, float(fee_bps))

    def _closed_rows(self):
        own = self.storage is None
        conn = sqlite3.connect(self.db_path, timeout=5) if own else self.storage.conn
        if own:
            conn.row_factory = sqlite3.Row
        lock = getattr(self.storage, "_lock", None)
        if lock:
            lock.acquire()
        try:
            tables = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"orders_positions", "signal_forensics"}.issubset(tables):
                return []
            rows = conn.execute("""SELECT p.signal_id,p.symbol,p.ts,p.updated_ts,p.source,p.mode,
                p.side,p.status,p.entry_price,p.exit_price,p.notional_usdt,p.pnl_realized,
                p.tp_price,p.sl_price,f.details_json,f.indicators_json,f.orderbook_json,
                f.side AS signal_side,f.source AS signal_source
                FROM orders_positions p LEFT JOIN signal_forensics f ON f.signal_id=p.signal_id
                WHERE p.status='CLOSED' AND p.pnl_realized IS NOT NULL
                ORDER BY p.updated_ts""").fetchall()
            return [dict(row) for row in rows]
        finally:
            if lock:
                lock.release()
            if own:
                conn.close()

    def _market_context(self, symbol, ts, timeframe=None):
        own = self.storage is None
        conn = sqlite3.connect(self.db_path, timeout=5) if own else self.storage.conn
        if own:
            conn.row_factory = sqlite3.Row
        lock = getattr(self.storage, "_lock", None)
        if lock:
            lock.acquire()
        try:
            columns = {r[1] for r in conn.execute("PRAGMA table_info(market_history)")}
            if not columns:
                return {}
            where = "symbol=? AND ts<=?"
            params = [symbol, int(ts)]
            if timeframe and "timeframe" in columns:
                where += " AND timeframe=?"
                params.append(timeframe)
            row = conn.execute(f"SELECT * FROM market_history WHERE {where} "
                               "ORDER BY ts DESC LIMIT 1", params).fetchone()
            return dict(row) if row else {}
        except sqlite3.Error:
            return {}
        finally:
            if lock:
                lock.release()
            if own:
                conn.close()

    def analyze(self, csv_path=None):
        trades = self._closed_rows()
        if len(trades) < self.min_samples and csv_path:
            csv_result = self.analyze_csv(csv_path)
            csv_result["database_closed_trades"] = len(trades)
            csv_result["mining_source"] = "csv_proxy"
            return csv_result
        enriched, atr_values = [], []
        by_timeframe = defaultdict(list)
        by_risk = defaultdict(list)
        for row in trades:
            details = _json_object(row.get("details_json"))
            snapshot = _json_object(row.get("indicators_json"))
            book = _json_object(row.get("orderbook_json"))
            timeframe = details.get("timeframe")
            context = self._market_context(row["symbol"], row["ts"], timeframe)
            context_indicators = _json_object(context.get("indicators_json"))
            merged_snapshot = dict(context_indicators)
            merged_snapshot.update(snapshot)
            merged_snapshot.setdefault("regime", context.get("regime"))
            merged_market = {"imbalance": context.get("imbalance"),
                "funding": context.get("funding"), "regime": context.get("regime"), **book}
            atr = _finite(merged_snapshot.get("atr_pct"))
            if atr is not None and atr >= 0:
                atr_values.append(atr)
            notional = max(_finite(row.get("notional_usdt"), 0.0), 1e-12)
            pnl = _finite(row.get("pnl_realized"), 0.0)
            item = {"signal_id": row["signal_id"], "source": row.get("source") or
                    row.get("signal_source") or "UNKNOWN", "mode": row.get("mode", "PAPER"),
                    "timeframe": timeframe or "unknown", "net_bps": pnl / notional * 10000.0,
                    "pattern": pattern_bucket(merged_snapshot, merged_market),
                    "tp_pct": _finite(details.get("tp_pct")),
                    "sl_pct": _finite(details.get("sl_pct")), "atr_pct": atr}
            enriched.append(item)
            by_timeframe[item["timeframe"]].append(item)
            by_risk[(item["tp_pct"], item["sl_pct"])].append(item)

        buckets = [item for item in _aggregate(enriched)
                   if item["samples"] >= self.min_samples]
        winners = sorted((row for row in buckets if row["avg_net_bps"] > 0),
                         key=lambda row: (row["avg_net_bps"], row["win_rate"], row["samples"]),
                         reverse=True)[:5]
        traps = sorted((row for row in buckets if row["avg_net_bps"] < 0),
                       key=lambda row: (row["avg_net_bps"], row["win_rate"], row["samples"]))[:5]
        comparisons = []
        for key, group in sorted(by_timeframe.items()):
            comparisons.append({"timeframe": key, **_metrics(group)})
        source_comparison = []
        for source in ("AUTO", "MANUAL"):
            group = [row for row in enriched if row["source"].upper() == source]
            source_comparison.append({"source": source, **_metrics(group)})
        risk_groups = []
        for (tp, sl), group in by_risk.items():
            if tp is None or sl is None:
                continue
            risk_groups.append({"tp_pct": tp, "sl_pct": sl, **_metrics(group)})
        risk_groups.sort(key=lambda row: (row["avg_net_bps"], row["samples"]), reverse=True)
        median_atr = statistics.median(atr_values) if atr_values else None
        risk_recommendation = {"method": "observed closed trades" if risk_groups else "volatility heuristic",
            "best_observed": risk_groups[0] if risk_groups else None,
            "tp_pct_range": ([round(median_atr * 1.5, 4), round(median_atr * 2.5, 4)]
                             if median_atr is not None else None),
            "sl_pct_range": ([round(median_atr * 0.75, 4), round(median_atr * 1.25, 4)]
                             if median_atr is not None else None),
            "median_atr_pct": median_atr,
            "note": "Range is an ATR-based research suggestion, not an automatic risk change."}
        return {"ok": True, "mining_source": "sqlite_realized",
            "generated_at_ms": __import__("time").time_ns() // 1_000_000,
            "closed_trades": len(enriched), "minimum_samples": self.min_samples,
            "winners": winners, "traps": traps,
            "timeframe_comparison": comparisons, "source_comparison": source_comparison,
            "risk_comparison": risk_groups[:10], "risk_recommendation": risk_recommendation,
            "blocked_patterns": [], "filter_enabled": False,
            "notice": "Win/loss metrics use realized PAPER PnL after the engine's recorded fees."}

    def analyze_csv(self, csv_path):
        path = os.path.abspath(os.path.expanduser(str(csv_path)))
        if not path.lower().endswith(".csv") or not os.path.isfile(path):
            raise ValueError("csv_path must identify an existing .csv file")
        candles = []
        with open(path, newline="", encoding="utf-8-sig") as source:
            reader = csv.DictReader(source)
            for row in reader:
                close = _finite(row.get("close"))
                high = _finite(row.get("high"), close)
                low = _finite(row.get("low"), close)
                ts = _finite(row.get("timestamp", row.get("ts")), len(candles))
                if close and close > 0 and high is not None and low is not None:
                    candles.append({"ts": int(ts), "high": high, "low": low, "close": close})
        if len(candles) < 30:
            raise ValueError("CSV needs at least 30 valid OHLC rows for causal analysis")
        closes = [row["close"] for row in candles]
        samples, atr_values = [], []
        horizon = CSV_HORIZON_BARS
        for i in range(20, len(candles) - horizon):
            avg_fast = sum(closes[max(0, i - 19):i + 1]) / min(i + 1, 20)
            avg_slow = sum(closes[max(0, i - 49):i + 1]) / min(i + 1, 50)
            direction = 1 if avg_fast >= avg_slow else -1
            first = max(0, i - 13)
            ranges = []
            for j in range(first, i + 1):
                previous = closes[j - 1] if j else closes[j]
                ranges.append(max(candles[j]["high"] - candles[j]["low"],
                                  abs(candles[j]["high"] - previous),
                                  abs(candles[j]["low"] - previous)))
            atr_pct = sum(ranges) / len(ranges) / closes[i] * 100
            atr_values.append(atr_pct)
            gains = losses = 0.0
            for j in range(max(1, i - 13), i + 1):
                change = closes[j] - closes[j - 1]
                gains += max(change, 0.0)
                losses += max(-change, 0.0)
            avg_gain, avg_loss = gains / 14, losses / 14
            rsi = 100.0 if avg_loss == 0 and avg_gain else 50.0 if avg_loss == 0 else 100 - 100 / (1 + avg_gain / avg_loss)
            regime = "bull" if avg_fast > avg_slow * 1.001 else "bear" if avg_fast < avg_slow * 0.999 else "range"
            snap = {"regime": regime, "rsi": rsi, "atr_pct": atr_pct}
            key = pattern_bucket(snap, {})
            gross_bps = direction * (closes[i + horizon] / closes[i] - 1.0) * 10000
            samples.append({"pattern": key, "net_bps": gross_bps - self.fee_bps,
                            "timeframe": "csv", "source": "CSV_PROXY", "mode": "PAPER_PROXY"})
        buckets = [item for item in _aggregate(samples) if item["samples"] >= self.min_samples]
        winners = sorted((row for row in buckets if row["avg_net_bps"] > 0),
                         key=lambda row: (row["avg_net_bps"], row["win_rate"], row["samples"]), reverse=True)[:5]
        traps = sorted((row for row in buckets if row["avg_net_bps"] < 0),
                       key=lambda row: (row["avg_net_bps"], row["win_rate"], row["samples"]))[:5]
        median_atr = statistics.median(atr_values) if atr_values else None
        return {"ok": True, "mining_source": "csv_proxy", "csv_file": os.path.basename(path),
            "generated_at_ms": __import__("time").time_ns() // 1_000_000,
            "closed_trades": 0, "proxy_samples": len(samples), "minimum_samples": self.min_samples,
            "winners": winners, "traps": traps,
            "timeframe_comparison": [{"timeframe": "CSV", **_metrics(samples)}],
            "source_comparison": [{"source": "CSV_PROXY", **_metrics(samples)}],
            "risk_comparison": [], "risk_recommendation": {
                "method": "historical candle volatility (proxy)", "best_observed": None,
                "median_atr_pct": median_atr,
                "tp_pct_range": ([round(median_atr * 1.5, 4), round(median_atr * 2.5, 4)] if median_atr is not None else None),
                "sl_pct_range": ([round(median_atr * 0.75, 4), round(median_atr * 1.25, 4)] if median_atr is not None else None),
                "note": f"Causal SMA trend proxy; forward horizon {horizon} bars; {self.fee_bps:g} bps fee. Not realized trades."},
            "blocked_patterns": [], "filter_enabled": False,
            "notice": "CSV OHLC has no executions/order book: metrics are a no-lookahead directional return proxy, not actual backtest fills."}
