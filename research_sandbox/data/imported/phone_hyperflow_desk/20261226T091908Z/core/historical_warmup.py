"""Historical Warmup & Backtest Tool (3-6 Months) — honest, isolated, zero-dependency.

Design guardrails (safety & statistical integrity):
* **NEVER** modifies the live production database by default (``applied_to_live: false``).
* **NEVER** injects fake/proxy OHLCV weights into ``Brain_V1`` because 5 of its 7
  live microstructure features (``imbalance_5/20``, ``wall_imbalance``,
  ``wall_persistence``, ``oi_1m/5m``) do NOT exist in historical OHLCV candles.
* ``Brain_V2`` receives an explicitly labeled ``OHLCV_PROXY`` signal derived from
  volume Z-score + candle-wick sweep/reclaim (using strictly prior candles, zero
  lookahead) — reported separately from live ``SPOOF_TRAP`` microstructure results.
* Hyperliquid public REST ``candleSnapshot`` retains only ~5,000 recent candles
  per interval (~3.5 days on 1m, ~17 days on 5m); any requested gap is reported
  honestly instead of pretending partial data equals 90-180 days.
* Runs exact unified hard risk constraints (``lev<=5x``, ``<=3x`` on sweep,
  ``max_hold<=8h``, ``6.5h`` BE management, monotonic SL, single open/symbol,
  ``cooldown``, exact exit-type fee model: ``0.20%`` RT market/defensive/SL/time
  vs ``0.08%`` fee limit TP) plus a **counterfactual shadow replay** with
  ``EXIT_WHALE_DEFENSE`` OFF to measure true capital saved or lost.

Usage (180 days on main pairs, isolated warmup DB + JSON/MD reports):
    python3 -m core.historical_warmup \\
        --symbols BTC,ETH,SOL --source bitunix --interval 1m --days 180 \\
        --download --out-json ../analysis/warmup-report.json \\
        --out-md ../analysis/warmup-report.md

Usage on already-downloaded CSVs (supports rich HL CSVs with buy_vol/sell_vol/funding_rate):
    python3 -m core.historical_warmup \\
        --ingest-csv /path/to/ohlcv_1m_HYPE_2026-09.csv \\
        --ingest-csv /path/to/ohlcv_1m_HYPE_2026-10.csv \\
        --ingest-csv /path/to/ohlcv_1m_HYPE_2026-11.csv \\
        --symbols HYPE --source hyperliquid_csv \\
        --out-json ../analysis/hype-warmup.json \\
        --out-md ../analysis/hype-warmup.md
"""
from __future__ import annotations

import argparse
import collections
import csv
import datetime as dt
import json
import math
import sqlite3
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .bitunix_feed import BitunixPublicFeed
from .brain3_independent import Brain3Independent
from .brain4_meta import Brain4Meta
from .bx_portfolio import (
    BitunixPortfolio,
    DEFENSIVE_EXIT_REASONS,
    EXIT_TP,
    EXIT_WHALE_DEFENSE,
    MAX_HOLD_HARD_SEC,
    WHALE_DEFENSE_RT_FEE_PCT,
    WHALE_DEFENSE_SAFETY_MARGIN_PCT,
    normalize_exit_reason,
)
from .db import Database
from .hist_data import DEFAULT_DB as DEFAULT_HIST_DB, HistoryStore, HL_INFO_URL

DAY = 86_400.0
HL_REST_MAX_CANDLES = 5_000


def _f(value: Any, default: float | None = None) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return out if math.isfinite(out) else default


def _parse_ts(raw: Any) -> float | None:
    if raw is None or raw == "":
        return None
    num = _f(raw)
    if num is not None:
        return (num / 1000.0) if num > 1e11 else num
    text = str(raw).strip().replace("Z", "+00:00")
    for fmt in (None, "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            if fmt is None:
                parsed = dt.datetime.fromisoformat(text)
            else:
                parsed = dt.datetime.strptime(text, fmt)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt.timezone.utc)
            return parsed.timestamp()
        except ValueError:
            continue
    return None


def _utc_iso(ts: float | None) -> str:
    if not ts:
        return "—"
    return dt.datetime.fromtimestamp(float(ts), tz=dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _month_key(ts: float) -> str:
    return dt.datetime.fromtimestamp(float(ts), tz=dt.timezone.utc).strftime("%Y-%m")


# ------------------------------------------------------------------ proxy flow

class HistoricalFlowProxy:
    """OHLCV proxy flow & sweep/reclaim detector (explicitly NOT real WS trades/l2Book)."""

    def __init__(self, vol_window: int = 60, sweep_lookback: int = 20, z_threshold: float = 2.0) -> None:
        self.vol_window = max(10, int(vol_window))
        self.sweep_lookback = max(5, int(sweep_lookback))
        self.z_threshold = float(z_threshold)
        self._bars: dict[str, collections.deque[dict[str, Any]]] = {}

    def on_bar(self, bar: dict[str, Any]) -> dict[str, Any]:
        sym = str(bar["symbol"]).upper()
        buf = self._bars.setdefault(sym, collections.deque(maxlen=max(self.vol_window, self.sweep_lookback) + 5))
        prior = list(buf)
        buf.append(bar)

        vol = float(bar.get("volume") or 0.0)
        z_score = 0.0
        if len(prior) >= 10:
            pvols = [float(b.get("volume") or 0.0) for b in prior[-self.vol_window:]]
            mean_v = sum(pvols) / len(pvols)
            var_v = sum((v - mean_v) ** 2 for v in pvols) / len(pvols)
            std_v = math.sqrt(var_v)
            if std_v > 1e-12:
                z_score = (vol - mean_v) / std_v

        buy_vol = _f(bar.get("buy_vol"))
        sell_vol = _f(bar.get("sell_vol"))
        hi = float(bar["high"])
        lo = float(bar["low"])
        op = float(bar["open"])
        cl = float(bar["close"])
        if buy_vol is not None and sell_vol is not None and (buy_vol + sell_vol) > 0:
            flow_delta = max(-1.0, min(1.0, (buy_vol - sell_vol) / (buy_vol + sell_vol)))
            flow_source = "csv_real_taker_vol"
        else:
            rng = max(1e-12, hi - lo)
            body_dir = (cl - op) / rng
            vol_weight = max(0.0, min(1.0, max(0.0, z_score) / 3.0))
            flow_delta = max(-1.0, min(1.0, body_dir * vol_weight))
            flow_source = "ohlcv_body_vol_z_proxy"

        sweep_event: str | None = None
        sweep_side: str | None = None
        if len(prior) >= self.sweep_lookback and z_score >= self.z_threshold:
            win = prior[-self.sweep_lookback:]
            prev_hi = max(float(b["high"]) for b in win)
            prev_lo = min(float(b["low"]) for b in win)
            if hi > prev_hi and cl < prev_hi:
                sweep_event, sweep_side = "SWEEP_RECLAIM", "HIGH"
            elif lo < prev_lo and cl > prev_lo:
                sweep_event, sweep_side = "SWEEP_RECLAIM", "LOW"
            elif hi > prev_hi and cl >= prev_hi:
                sweep_event, sweep_side = "SWEEPING", "HIGH"
            elif lo < prev_lo and cl <= prev_lo:
                sweep_event, sweep_side = "SWEEPING", "LOW"

        return {
            "symbol": sym,
            "ts": float(bar["ts"]),
            "volume_z": round(z_score, 3),
            "flow_delta": round(flow_delta, 4),
            "flow_source": flow_source,
            "sweep_event": sweep_event,
            "sweep_side": sweep_side,
        }


# --------------------------------------------------------------- data loading

def load_csv_bars(path: Path, default_symbol: str) -> list[dict[str, Any]]:
    bars: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            ts = _parse_ts(row.get("time") or row.get("ts") or row.get("timestamp") or row.get("open_time"))
            op = _f(row.get("open"))
            hi = _f(row.get("high"))
            lo = _f(row.get("low"))
            cl = _f(row.get("close"))
            vol = _f(row.get("volume"), 0.0) or 0.0
            if ts is None or not all(v is not None and v > 0 for v in (op, hi, lo, cl)):
                continue
            sym = str(row.get("coin") or row.get("symbol") or default_symbol).upper()
            for suffix in ("USDT", "USDC", "PERP"):
                if sym.endswith(suffix) and len(sym) > len(suffix):
                    sym = sym[: -len(suffix)]
            buy_v = _f(row.get("buy_vol"))
            sell_v = _f(row.get("sell_vol"))
            agg_d = _f(row.get("aggressor_delta"))
            if agg_d is None and buy_v is not None and sell_v is not None:
                agg_d = buy_v - sell_v
            bars.append({
                "symbol": sym,
                "ts": float(ts),
                "open": float(op),
                "high": float(hi),
                "low": float(lo),
                "close": float(cl),
                "volume": float(vol),
                "buy_vol": buy_v,
                "sell_vol": sell_v,
                "aggressor_delta": agg_d,
                "cvd": _f(row.get("cvd")),
                "funding_rate": _f(row.get("funding_rate")),
            })
    bars.sort(key=lambda b: (b["ts"], b["symbol"]))
    return bars


def load_store_bars(db_path: Path, symbols: list[str], source: str, days: int | None = None) -> list[dict[str, Any]]:
    store = HistoryStore(db_path)
    try:
        bars: list[dict[str, Any]] = []
        since_ts = (time.time() - days * DAY) if (days and days > 0) else 0.0
        for sym in symbols:
            with store._lock:
                rows = store._conn.execute(
                    "SELECT symbol, ts, open, high, low, close, volume FROM candles"
                    " WHERE symbol=? AND source=? AND ts>=? ORDER BY ts ASC",
                    (sym.upper(), source, since_ts),
                ).fetchall()
            for r in rows:
                bars.append({
                    "symbol": str(r["symbol"]).upper(),
                    "ts": float(r["ts"]),
                    "open": float(r["open"]),
                    "high": float(r["high"]),
                    "low": float(r["low"]),
                    "close": float(r["close"]),
                    "volume": float(r["volume"] or 0.0),
                    "buy_vol": None, "sell_vol": None, "cvd": None, "funding_rate": None,
                })
        bars.sort(key=lambda b: (b["ts"], b["symbol"]))
        return bars
    finally:
        store.close()


def fetch_hl_funding_history(symbol: str, start_ms: int, end_ms: int) -> list[dict[str, Any]]:
    body = json.dumps({
        "type": "fundingHistory", "coin": symbol.upper(), "startTime": int(start_ms), "endTime": int(end_ms),
    }).encode("utf-8")
    req = urllib.request.Request(
        HL_INFO_URL, data=body, headers={"Content-Type": "application/json"}, method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15.0) as resp:
            data = json.loads(resp.read(4 * 1024 * 1024).decode("utf-8"))
        return data if isinstance(data, list) else []
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return []


def download_history_to_store(
    store_path: Path,
    symbols: list[str],
    source: str,
    interval: str,
    days: int,
) -> list[str]:
    """Download public historical candles with safe pagination & rate-limit backoff."""
    warnings: list[str] = []
    store = HistoryStore(store_path)
    step_sec = 60 if interval == "1m" else 300
    end_ts = int(time.time() // step_sec) * step_sec
    start_ts = end_ts - int(days) * int(DAY)
    try:
        if source == "bitunix":
            feed = BitunixPublicFeed()
            for sym in symbols:
                pair = sym.upper() if sym.upper().endswith("USDT") else f"{sym.upper()}USDT"
                cursor_ms = end_ts * 1000
                min_ms = start_ts * 1000
                pages = 0
                while cursor_ms > min_ms and pages < 2000:
                    rows = feed.kline(pair, interval, limit=200, end_time_ms=cursor_ms)
                    if not rows:
                        break
                    norm = []
                    earliest_ms = cursor_ms
                    for r in rows:
                        t_val = _parse_ts(r.get("ts") or r.get("time") or r.get("open_time"))
                        if t_val is None:
                            continue
                        t_ms = int(t_val * 1000)
                        earliest_ms = min(earliest_ms, t_ms)
                        norm.append({
                            "ts": t_val, "open": r["open"], "high": r["high"],
                            "low": r["low"], "close": r["close"], "volume": r.get("volume", 0.0),
                        })
                    store.ingest(sym.upper(), "bitunix", norm)
                    if earliest_ms >= cursor_ms:
                        break
                    cursor_ms = earliest_ms - step_sec * 1000
                    pages += 1
                    time.sleep(0.15)
        elif source == "hyperliquid":
            max_days = (HL_REST_MAX_CANDLES * step_sec) / DAY
            if days > max_days:
                warnings.append(
                    f"Hyperliquid public REST candleSnapshot retains only ~{HL_REST_MAX_CANDLES} candles "
                    f"(~{max_days:.1f} days on {interval}); requested {days} days cannot be fulfilled by REST alone. "
                    f"Use --ingest-csv for older Hyperliquid histories."
                )
            for sym in symbols:
                body = json.dumps({
                    "type": "candleSnapshot",
                    "req": {
                        "coin": sym.upper(), "interval": interval,
                        "startTime": start_ts * 1000, "endTime": end_ts * 1000,
                    },
                }).encode("utf-8")
                req = urllib.request.Request(
                    HL_INFO_URL, data=body, headers={"Content-Type": "application/json"}, method="POST",
                )
                try:
                    with urllib.request.urlopen(req, timeout=20.0) as resp:
                        raw = json.loads(resp.read(8 * 1024 * 1024).decode("utf-8"))
                    norm = []
                    for r in raw if isinstance(raw, list) else []:
                        t_val = _parse_ts(r.get("t"))
                        if t_val is None:
                            continue
                        norm.append({
                            "ts": t_val, "open": float(r["o"]), "high": float(r["h"]),
                            "low": float(r["l"]), "close": float(r["c"]), "volume": float(r.get("v") or 0.0),
                        })
                    store.ingest(sym.upper(), "hyperliquid", norm)
                except Exception as exc:
                    warnings.append(f"Hyperliquid download failed for {sym}: {type(exc).__name__}")
        else:
            warnings.append(f"Unsupported --source '{source}' for download; use bitunix or hyperliquid.")
    finally:
        store.close()
    return warnings


# --------------------------------------------------------------- replay engine

def _compute_metrics(trades: list[dict[str, Any]], initial_balance: float = 1000.0) -> dict[str, Any]:
    closed = [t for t in trades if str(t.get("status")) == "CLOSED"]
    closed.sort(key=lambda t: (float(t.get("exit_ts") or 0.0), int(t.get("id") or 0)))
    n = len(closed)
    wins = sum(1 for t in closed if t.get("outcome") == "WIN")
    losses = sum(1 for t in closed if t.get("outcome") == "LOSS")
    gross_win = sum(float(t.get("net_pnl") or 0.0) for t in closed if float(t.get("net_pnl") or 0.0) > 0)
    gross_loss = abs(sum(float(t.get("net_pnl") or 0.0) for t in closed if float(t.get("net_pnl") or 0.0) < 0))
    total_net = sum(float(t.get("net_pnl") or 0.0) for t in closed)
    total_fee = sum(float(t.get("fee") or 0.0) for t in closed)
    eq = float(initial_balance)
    peak = eq
    max_dd_pct = 0.0
    for t in closed:
        eq += float(t.get("net_pnl") or 0.0)
        if eq > peak:
            peak = eq
        if peak > 0:
            dd = (peak - eq) / peak * 100.0
            if dd > max_dd_pct:
                max_dd_pct = dd
    by_exit: dict[str, int] = {}
    for t in closed:
        er = normalize_exit_reason(t.get("exit_reason"))
        by_exit[er] = by_exit.get(er, 0) + 1
    pf = (gross_win / gross_loss) if gross_loss > 1e-12 else (99.0 if gross_win > 0 else 0.0)
    return {
        "n_trades": n,
        "wins": wins,
        "losses": losses,
        "win_rate_pct": round((wins / n * 100.0) if n else 0.0, 2),
        "profit_factor": round(pf, 3),
        "total_fee_usdt": round(total_fee, 4),
        "net_pnl_usdt": round(total_net, 4),
        "max_drawdown_pct": round(max_dd_pct, 2),
        "by_exit_reason": dict(sorted(by_exit.items())),
    }


def _run_single_replay(
    bars: list[dict[str, Any]],
    *,
    db_path: Path,
    use_whale_defense: bool,
    learn_enabled: bool,
    fire_gap_sec: float = 900.0,
    leverage: float = 3.0,
    position_usdt: float = 50.0,
    fixed_weights: dict[str, float] | None = None,
) -> dict[str, Any]:
    db = Database(db_path)
    try:
        clock = [float(bars[0]["ts"]) if bars else time.time()]
        db.set_setting("bx_leverage", max(1.0, min(5.0, float(leverage))))
        db.set_setting("bx_position_usdt", float(position_usdt))
        db.set_setting("bx_cooldown_sec", 120.0)
        db.set_setting("bx_max_open_positions", 2)
        db.set_setting("bx_b3_max_hold_sec", min(3600.0, MAX_HOLD_HARD_SEC))
        db.set_setting("b4_paper_free_learning", 1)
        bx = BitunixPortfolio(db, now_fn=lambda: clock[0])
        # Replay optimization: settings are static during warmup, and Brain_C
        # live criteria are empty in OHLCV candles (avoids O(N^2) DB scans).
        cached_settings = bx._settings()
        bx._settings = lambda: cached_settings  # type: ignore[method-assign]
        bx.learn_brain_c_weights = lambda *a, **k: None  # type: ignore[method-assign]
        b3i = Brain3Independent(db, bx, now_fn=lambda: clock[0], cooldown_sec=fire_gap_sec)
        b4 = Brain4Meta(db, now_fn=lambda: clock[0])
        proxy = HistoricalFlowProxy()

        if fixed_weights:
            for pid, w in fixed_weights.items():
                db.b3_update_pattern_weight(pid, {
                    "weight": float(w), "n_trades": 0, "n_wins": 0,
                    "net_pnl": 0.0, "schema_version": "1.0",
                })

        if learn_enabled:
            def _on_close(trade: dict[str, Any]) -> None:
                if str(trade.get("wallet_id") or "").upper() == "B3":
                    b3i.learn_from_trade(trade)
            bx.on_wallet_trade_closed = _on_close

        split_train_end = bars[int(len(bars) * 0.60)]["ts"] if bars else 0.0
        split_val_end = bars[int(len(bars) * 0.80)]["ts"] if bars else 0.0
        defense_triggers = 0
        sweep_signals = 0

        for bar in bars:
            ts = float(bar["ts"])
            sym = str(bar["symbol"]).upper()
            px = float(bar["close"])
            clock[0] = ts

            sig_proxy = proxy.on_bar(bar)
            if sig_proxy["sweep_event"] in ("SWEEP_RECLAIM", "SWEEPING"):
                sweep_signals += 1

            bx.on_quote(sym, px, ts, mark_price=px, spread_pct=0.04, source="historical_warmup", quality="OK")
            b4.record_price_tick("bitunix", sym, px, ts)
            b4.record_price_tick("hyperliquid", sym, px, ts)

            if use_whale_defense and sig_proxy["sweep_event"] in ("SWEEPING", "SWEEP_RECLAIM"):
                actions = bx.apply_whale_defense(
                    sym, px, ts, close_fraction=0.5,
                    rt_fee_pct=WHALE_DEFENSE_RT_FEE_PCT,
                    safety_margin_pct=WHALE_DEFENSE_SAFETY_MARGIN_PCT,
                )
                defense_triggers += sum(1 for a in actions if a.get("action") == EXIT_WHALE_DEFENSE)

            # Freeze learning strictly after 60% train split
            if learn_enabled and ts > split_train_end:
                bx.on_wallet_trade_closed = None

            b3i.on_bitunix_tick(sym, px, ts, mark_price=px, spread_pct=0.04, source="historical_warmup", quality="OK")

        # Close remaining open positions at final bar for honest accounting
        if bars:
            final_ts = float(bars[-1]["ts"])
            last_px: dict[str, float] = {}
            for b in bars:
                last_px[b["symbol"]] = float(b["close"])
            for tr in db.bx_get_open_trades():
                sym = str(tr["symbol"]).upper()
                bx.close_trade(tr, last_px.get(sym, float(tr["entry_price"])), final_ts, "EXIT_TIME_LIMIT")

        all_trades = db.bx_get_all_trades(order="ASC")
        closed = [t for t in all_trades if t.get("status") == "CLOSED"]
        months = sorted({_month_key(float(t.get("entry_ts") or 0.0)) for t in closed if t.get("entry_ts")})
        month_first = [t for t in closed if _month_key(float(t.get("entry_ts") or 0.0)) == months[0]] if months else []
        month_last = [t for t in closed if _month_key(float(t.get("entry_ts") or 0.0)) == months[-1]] if months else []

        splits = {
            "train": _compute_metrics([t for t in closed if float(t.get("entry_ts") or 0.0) <= split_train_end]),
            "validation": _compute_metrics([t for t in closed if split_train_end < float(t.get("entry_ts") or 0.0) <= split_val_end]),
            "test": _compute_metrics([t for t in closed if float(t.get("entry_ts") or 0.0) > split_val_end]),
        }
        weights = {
            pid: (db.b3_get_pattern_weight(pid) or {})
            for pid in ("BX_MOMENTUM_BURST", "BX_STRETCH_REVERT", "BX_BREAKOUT_COMPRESSION")
        }

        # Record isolated warmup tag (NEVER live stats)
        with db._lock:
            db._conn.execute(
                """CREATE TABLE IF NOT EXISTS warmup_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    is_historical_warmup INTEGER NOT NULL DEFAULT 1,
                    applied_to_live INTEGER NOT NULL DEFAULT 0,
                    summary_json TEXT NOT NULL
                )"""
            )
            db._conn.execute(
                "INSERT INTO warmup_runs (ts, is_historical_warmup, applied_to_live, summary_json) VALUES (?,1,0,?)",
                (time.time(), json.dumps({"overall": _compute_metrics(closed), "weights": weights})),
            )
            db._conn.commit()

        return {
            "overall": _compute_metrics(closed),
            "splits": splits,
            "month_first": {"month": months[0] if months else None, **_compute_metrics(month_first)},
            "month_last": {"month": months[-1] if months else None, **_compute_metrics(month_last)},
            "whale_defense_triggers": defense_triggers,
            "sweep_proxy_events": sweep_signals,
            "learned_b3_weights": {k: float(v.get("weight", 1.0)) for k, v in weights.items()},
            "db_trade_count": len(all_trades),
        }
    finally:
        db.close()


def run_historical_warmup(
    bars: list[dict[str, Any]],
    *,
    source_label: str,
    symbols: list[str],
    warnings: list[str] | None = None,
    leverage: float = 3.0,
    position_usdt: float = 50.0,
    fire_gap_sec: float = 900.0,
    work_dir: Path | None = None,
) -> dict[str, Any]:
    if not bars:
        raise ValueError("No historical bars loaded; check --download or --ingest-csv paths.")
    bars = sorted(bars, key=lambda b: (b["ts"], b["symbol"]))
    t0 = time.time()
    tmp_ctx = tempfile.TemporaryDirectory(prefix="hf-warmup-") if work_dir is None else None
    base_dir = Path(tmp_ctx.name) if tmp_ctx is not None else Path(work_dir)
    base_dir.mkdir(parents=True, exist_ok=True)
    try:
        # 1) Main replay: Learning ON (train 60% only) + EXIT_WHALE_DEFENSE ON
        main_run = _run_single_replay(
            bars, db_path=base_dir / "warmup_main.sqlite3",
            use_whale_defense=True, learn_enabled=True,
            fire_gap_sec=fire_gap_sec, leverage=leverage, position_usdt=position_usdt,
        )
        # 2) Counterfactual shadow replay: EXIT_WHALE_DEFENSE OFF (exact same data & rules)
        no_def_run = _run_single_replay(
            bars, db_path=base_dir / "warmup_no_defense.sqlite3",
            use_whale_defense=False, learn_enabled=True,
            fire_gap_sec=fire_gap_sec, leverage=leverage, position_usdt=position_usdt,
        )
        # 3) Baseline OOS test control: default weights (1.0) on held-out final 20%
        test_start_idx = int(len(bars) * 0.80)
        test_bars = bars[test_start_idx:]
        base_oos = _run_single_replay(
            test_bars, db_path=base_dir / "warmup_baseline_oos.sqlite3",
            use_whale_defense=True, learn_enabled=False,
            fire_gap_sec=fire_gap_sec, leverage=leverage, position_usdt=position_usdt,
            fixed_weights={
                "BX_MOMENTUM_BURST": 1.0,
                "BX_STRETCH_REVERT": 1.0,
                "BX_BREAKOUT_COMPRESSION": 1.0,
            },
        ) if len(test_bars) >= 50 else {"overall": _compute_metrics([])}

        saved_usdt = round(
            float(main_run["overall"]["net_pnl_usdt"]) - float(no_def_run["overall"]["net_pnl_usdt"]),
            4,
        )
        coverage = {
            "source": source_label,
            "symbols": [s.upper() for s in symbols],
            "total_bars": len(bars),
            "earliest_utc": _utc_iso(bars[0]["ts"]),
            "latest_utc": _utc_iso(bars[-1]["ts"]),
            "span_days": round((bars[-1]["ts"] - bars[0]["ts"]) / DAY, 2),
        }
        return {
            "schema_version": "1.0-warmup",
            "is_historical_warmup": 1,
            "applied_to_live": False,
            "duration_sec": round(time.time() - t0, 2),
            "coverage": coverage,
            "proxy_disclosure": "OHLCV_PROXY_NOT_REAL_L2BOOK_TRADES",
            "brain_v1_warmup_status": "SKIPPED_MISSING_L2BOOK_AND_OI_FEATURES",
            "cost_model": {
                "market_sl_time_defense_rt_pct": 0.20,
                "limit_tp_fee_pct": 0.08,
                "whale_defense_hurdle_pct": WHALE_DEFENSE_RT_FEE_PCT + WHALE_DEFENSE_SAFETY_MARGIN_PCT,
            },
            "warnings": list(warnings or []),
            "main_run": main_run,
            "counterfactual_no_whale_defense": {
                "overall": no_def_run["overall"],
                "capital_saved_or_cost_usdt": saved_usdt,
                "note": "Positive = EXIT_WHALE_DEFENSE improved net PnL vs keeping defense OFF.",
            },
            "oos_test_comparison": {
                "learned_weights_test_20pct": main_run["splits"]["test"],
                "baseline_default_1_0_test_20pct": base_oos["overall"],
            },
        }
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def render_markdown_report(report: dict[str, Any]) -> str:
    cov = report["coverage"]
    ov = report["main_run"]["overall"]
    cf = report["counterfactual_no_whale_defense"]
    mf = report["main_run"]["month_first"]
    ml = report["main_run"]["month_last"]
    lines = [
        "# گزارش آموزش تاریخی و بک‌تست (Historical Warmup)",
        "",
        f"- **وضعیت اعمال روی دیتابیس زنده:** `{report['applied_to_live']}` (`is_historical_warmup={report['is_historical_warmup']}`)",
        f"- **منبع داده:** `{cov['source']}` | نمادها: `{','.join(cov['symbols'])}` | `{cov['total_bars']}` کندل (`{cov['span_days']}` روز)",
        f"- **بازه:** `{cov['earliest_utc']}` → `{cov['latest_utc']}`",
        f"- **هشدار علمی:** جریان `Brain_V2` از `{report['proxy_disclosure']}` استفاده می‌کند؛ `Brain_V1`: `{report['brain_v1_warmup_status']}`",
        "",
        "## کارنامه کلی (پس از کارمزد)",
        "| شاخص | مقدار |",
        "|---|---|",
        f"| تعداد معاملات | **{ov['n_trades']}** ({ov['wins']} برد / {ov['losses']} باخت) |",
        f"| نرخ برد (Win-Rate) | **{ov['win_rate_pct']}%** |",
        f"| فاکتور سود (Profit Factor) | **{ov['profit_factor']}** |",
        f"| سود/زیان خالص | **{ov['net_pnl_usdt']} USDT** (کارمزد: `{ov['total_fee_usdt']}`) |",
        f"| حداکثر افت سرمایه (Max Drawdown) | **{ov['max_drawdown_pct']}%** |",
        f"| دفعات `EXIT_WHALE_DEFENSE` | **{report['main_run']['whale_defense_triggers']}** (رویداد Sweep/Reclaim پروکسی: `{report['main_run']['sweep_proxy_events']}`) |",
        f"| اثر خالص `EXIT_WHALE_DEFENSE` (مقایسه با حالت خاموش) | **{cf['capital_saved_or_cost_usdt']} USDT** |",
        "",
        "## مقایسه ماه اول vs ماه آخر",
        "| بازه | معاملات | WR | PF | Net PnL | Max DD |",
        "|---|---:|---:|---:|---:|---:|",
        f"| ماه اول (`{mf['month']}`) | {mf['n_trades']} | {mf['win_rate_pct']}% | {mf['profit_factor']} | {mf['net_pnl_usdt']} | {mf['max_drawdown_pct']}% |",
        f"| ماه آخر (`{ml['month']}`) | {ml['n_trades']} | {ml['win_rate_pct']}% | {ml['profit_factor']} | {ml['net_pnl_usdt']} | {ml['max_drawdown_pct']}% |",
        "",
        "## مقایسه خارج از نمونه (Test 20% آخر)",
        "| مدل | معاملات | WR | PF | Net PnL |",
        "|---|---:|---:|---:|---:|",
        f"| وزن‌های آموخته‌شده | {report['oos_test_comparison']['learned_weights_test_20pct']['n_trades']} | {report['oos_test_comparison']['learned_weights_test_20pct']['win_rate_pct']}% | {report['oos_test_comparison']['learned_weights_test_20pct']['profit_factor']} | {report['oos_test_comparison']['learned_weights_test_20pct']['net_pnl_usdt']} |",
        f"| پایهٔ پیش‌فرض (1.0) | {report['oos_test_comparison']['baseline_default_1_0_test_20pct']['n_trades']} | {report['oos_test_comparison']['baseline_default_1_0_test_20pct']['win_rate_pct']}% | {report['oos_test_comparison']['baseline_default_1_0_test_20pct']['profit_factor']} | {report['oos_test_comparison']['baseline_default_1_0_test_20pct']['net_pnl_usdt']} |",
        "",
        f"## وزن‌های نهایی Brain3Independent (ایزوله — اعمال‌نشده روی LIVE)\n```json\n{json.dumps(report['main_run']['learned_b3_weights'], indent=2)}\n```",
    ]
    if report["warnings"]:
        lines += ["", "## هشدارها"] + [f"- {w}" for w in report["warnings"]]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------- 5m edge strategy (OOS)

def resample_bars(bars: list[dict[str, Any]], tf_sec: int) -> list[dict[str, Any]]:
    """Aggregate lower-timeframe bars into exact UTC-aligned OHLCV + flow buckets."""
    step = int(tf_sec)
    buckets: dict[tuple[str, int], dict[str, Any]] = {}
    for b in sorted(bars, key=lambda x: (str(x["symbol"]).upper(), float(x["ts"]))):
        sym = str(b["symbol"]).upper()
        k = (sym, int(float(b["ts"]) // step) * step)
        bv = _f(b.get("buy_vol"))
        sv = _f(b.get("sell_vol"))
        ad = _f(b.get("aggressor_delta"))
        if ad is None and bv is not None and sv is not None:
            ad = bv - sv
        cur = buckets.get(k)
        if cur is None:
            buckets[k] = {
                "symbol": sym, "ts": float(k[1]),
                "open": float(b["open"]), "high": float(b["high"]),
                "low": float(b["low"]), "close": float(b["close"]),
                "volume": float(b.get("volume") or 0.0),
                "buy_vol": bv, "sell_vol": sv,
                "aggressor_delta": ad,
                "cvd": _f(b.get("cvd")),
                "funding_rate": _f(b.get("funding_rate")),
            }
        else:
            cur["high"] = max(cur["high"], float(b["high"]))
            cur["low"] = min(cur["low"], float(b["low"]))
            cur["close"] = float(b["close"])
            cur["volume"] += float(b.get("volume") or 0.0)
            if bv is not None:
                cur["buy_vol"] = (cur["buy_vol"] or 0.0) + bv
            if sv is not None:
                cur["sell_vol"] = (cur["sell_vol"] or 0.0) + sv
            if ad is not None:
                cur["aggressor_delta"] = (cur["aggressor_delta"] or 0.0) + ad
            if b.get("cvd") is not None:
                cur["cvd"] = _f(b.get("cvd"))
            if b.get("funding_rate") is not None:
                cur["funding_rate"] = _f(b.get("funding_rate"))
    out = list(buckets.values())
    out.sort(key=lambda x: (float(x["ts"]), str(x["symbol"])))
    return out


def build_1h_trend_events(bars_1h: list[dict[str, Any]]) -> list[tuple[float, str]]:
    """Strictly causal 1h trend map: each closed 1h bar unlocks at ``bar.ts + 3600``.

    UP   = EMA20 > EMA50 and EMA20 rising over prior 3 closed 1h bars
    DOWN = EMA20 < EMA50 and EMA20 falling over prior 3 closed 1h bars
    """
    k20, k50 = 2.0 / 21.0, 2.0 / 51.0
    ema20: float | None = None
    ema50: float | None = None
    hist20: collections.deque[float] = collections.deque(maxlen=4)
    events: list[tuple[float, str]] = []
    for idx, b in enumerate(sorted(bars_1h, key=lambda x: float(x["ts"]))):
        c = float(b["close"])
        ema20 = c if ema20 is None else (c * k20 + ema20 * (1.0 - k20))
        ema50 = c if ema50 is None else (c * k50 + ema50 * (1.0 - k50))
        hist20.append(ema20)
        if idx >= 50 and len(hist20) == 4:
            if ema20 > ema50 and ema20 > hist20[0]:
                trend = "UP"
            elif ema20 < ema50 and ema20 < hist20[0]:
                trend = "DOWN"
            else:
                trend = "FLAT"
        else:
            trend = "FLAT"
        events.append((float(b["ts"]) + 3600.0, trend))
    return events


def _summarize_5m_trades(trades: list[dict[str, Any]], initial_balance: float = 1000.0) -> dict[str, Any]:
    if not trades:
        return {
            "n_trades": 0, "wins": 0, "losses": 0, "win_rate_pct": 0.0,
            "profit_factor": 0.0, "gross_pnl_usdt": 0.0, "total_fee_usdt": 0.0,
            "net_pnl_usdt": 0.0, "max_drawdown_pct": 0.0, "by_exit_reason": {},
        }
    gw = sum(t["net_pnl"] for t in trades if t["net_pnl"] > 0)
    gl = abs(sum(t["net_pnl"] for t in trades if t["net_pnl"] < 0))
    pf = (gw / gl) if gl > 1e-12 else (99.0 if gw > 0 else 0.0)
    wins = sum(1 for t in trades if t["net_pnl"] > 0)
    eq = float(initial_balance)
    pk = eq
    mdd = 0.0
    by_exit: dict[str, int] = {}
    for t in trades:
        eq += t["net_pnl"]
        if eq > pk:
            pk = eq
        if pk > 0:
            mdd = max(mdd, (pk - eq) / pk * 100.0)
        er = str(t["exit_reason"])
        by_exit[er] = by_exit.get(er, 0) + 1
    return {
        "n_trades": len(trades),
        "wins": wins,
        "losses": len(trades) - wins,
        "win_rate_pct": round(wins / len(trades) * 100.0, 2),
        "profit_factor": round(pf, 3),
        "gross_pnl_usdt": round(sum(t["gross_pnl"] for t in trades), 4),
        "total_fee_usdt": round(sum(t["fee"] for t in trades), 4),
        "net_pnl_usdt": round(sum(t["net_pnl"] for t in trades), 4),
        "max_drawdown_pct": round(mdd, 2),
        "by_exit_reason": dict(sorted(by_exit.items())),
    }


def run_5m_strategy_backtest(
    bars_1m_or_5m: list[dict[str, Any]],
    *,
    symbol: str,
    tp_pct: float = 2.4,
    sl_pct: float = 1.2,
    max_hold_sec: float = 28_800.0,
    fire_gap_sec: float = 3_600.0,
    thr_mult: float = 3.0,
    leverage: float = 3.0,
    position_usdt: float = 50.0,
    use_trend_filter: bool = True,
    use_flow_confirm: bool = True,
    use_maker_entry: bool = True,
    maker_offset_pct: float = 0.05,
    maker_wait_bars: int = 3,
    use_whale_defense: bool = True,
    def_min_net_pct: float = 0.80,
    pattern_mode: str = "both",
    live_gate_pf: float = 1.15,
) -> dict[str, Any]:
    """Zero-lookahead 5m strategy backtest with conservative SL-first ordering.

    Hard safety lock: ``applied_to_live`` is ALWAYS ``False``; ``live_gate_passed``
    is ``True`` only when held-out OOS Test 20% achieves ``PF > live_gate_pf`` AND
    ``net_pnl_usdt > 0``.
    """
    sym = symbol.upper()
    sym_bars = [b for b in bars_1m_or_5m if str(b.get("symbol") or sym).upper() == sym]
    sym_bars.sort(key=lambda b: float(b["ts"]))
    dedup: list[dict[str, Any]] = []
    prev_ts = -1.0
    for b in sym_bars:
        t = float(b["ts"])
        if t != prev_ts:
            dedup.append(b)
            prev_ts = t
    if not dedup:
        raise ValueError(f"No bars available for {sym}")

    # Detect step size: resample to 5m/1h from 1m, or directly to 1h if already 5m
    median_step = float(dedup[min(1, len(dedup) - 1)]["ts"]) - float(dedup[0]["ts"])
    bars_5m = resample_bars(dedup, 300) if median_step < 240 else dedup
    bars_1h = resample_bars(dedup, 3600)
    trend_events = build_1h_trend_events(bars_1h)
    has_flow_cols = any(b.get("aggressor_delta") is not None and b.get("cvd") is not None for b in bars_5m)
    warnings: list[str] = []
    flow_active = bool(use_flow_confirm and has_flow_cols)
    if use_flow_confirm and not has_flow_cols:
        warnings.append(f"{sym}: missing aggressor_delta/cvd columns; flow confirmation disabled.")

    notional = float(position_usdt) * max(1.0, min(5.0, float(leverage)))
    entry_fee_rate = 0.0004 if use_maker_entry else 0.0010
    tp_fee_rate = 0.0004
    mkt_exit_fee_rate = 0.0010

    n = len(bars_5m)
    val_start = float(bars_5m[int(n * 0.60)]["ts"])
    test_start = float(bars_5m[int(n * 0.80)]["ts"])

    win_c: collections.deque[float] = collections.deque(maxlen=40)
    win_v: collections.deque[float] = collections.deque(maxlen=65)
    win_hl: collections.deque[tuple[float, float]] = collections.deque(maxlen=25)
    win_cvd: collections.deque[float] = collections.deque(maxlen=10)

    t_idx = 0
    cur_trend = "FLAT"
    last_fire: dict[str, float] = {}
    pending: dict[str, Any] | None = None
    pos: dict[str, Any] | None = None
    trades: list[dict[str, Any]] = []
    filled_maker = 0
    missed_maker = 0
    def_triggers = 0

    def _close(exit_px: float, ts: float, reason: str, frac: float = 1.0) -> None:
        nonlocal pos
        assert pos is not None
        side = str(pos["side"])
        close_not = float(pos["rem_notional"]) * frac
        entry = float(pos["entry_px"])
        ret = (exit_px / entry - 1.0) if side == "LONG" else (entry / exit_px - 1.0)
        gross = close_not * ret
        fee = close_not * (entry_fee_rate + (tp_fee_rate if reason == EXIT_TP else mkt_exit_fee_rate))
        net = gross - fee
        ets = float(pos["entry_ts"])
        trades.append({
            "entry_ts": ets, "exit_ts": ts, "side": side,
            "pattern": pos["pattern"], "exit_reason": reason,
            "notional": close_not, "gross_pnl": gross, "fee": fee, "net_pnl": net,
            "split": "test" if ets > test_start else ("validation" if ets > val_start else "train"),
        })
        if frac >= 0.999 or (float(pos["rem_notional"]) * (1.0 - frac)) < 15.0:
            pos = None
        else:
            pos["rem_notional"] = float(pos["rem_notional"]) * (1.0 - frac)

    for b in bars_5m:
        ts = float(b["ts"])
        hi, lo, cl, vol = float(b["high"]), float(b["low"]), float(b["close"]), float(b.get("volume") or 0.0)
        while t_idx < len(trend_events) and trend_events[t_idx][0] <= ts:
            cur_trend = trend_events[t_idx][1]
            t_idx += 1

        # 1) Pending post-only maker limit fill (expires after maker_wait_bars * 5m)
        if pending is not None and pos is None:
            if ts > float(pending["expires_ts"]):
                pending = None
                missed_maker += 1
            else:
                lp = float(pending["limit_px"])
                touched = (lo <= lp) if pending["side"] == "LONG" else (hi >= lp)
                if touched:
                    side = str(pending["side"])
                    pos = {
                        "entry_ts": ts, "entry_px": lp, "side": side,
                        "pattern": pending["pattern"], "rem_notional": notional,
                        "tp_px": lp * (1.0 + tp_pct / 100.0) if side == "LONG" else lp * (1.0 - tp_pct / 100.0),
                        "sl_px": lp * (1.0 - sl_pct / 100.0) if side == "LONG" else lp * (1.0 + sl_pct / 100.0),
                        "def_done": False,
                    }
                    filled_maker += 1
                    pending = None

        # 2) Open position management (conservative SL-first on same-bar touch)
        if pos is not None:
            side = str(pos["side"])
            sl_hit = (lo <= pos["sl_px"]) if side == "LONG" else (hi >= pos["sl_px"])
            tp_hit = (hi >= pos["tp_px"]) if side == "LONG" else (lo <= pos["tp_px"])
            if sl_hit:
                _close(float(pos["sl_px"]), ts, "EXIT_SL", 1.0)
            elif tp_hit:
                _close(float(pos["tp_px"]), ts, EXIT_TP, 1.0)
            elif (ts - float(pos["entry_ts"])) >= max_hold_sec:
                _close(cl, ts, "EXIT_TIME_LIMIT", 1.0)
            elif use_whale_defense and not pos["def_done"] and len(win_v) >= 20 and len(win_hl) >= 20:
                pvols = list(win_v)[-60:]
                mv = sum(pvols) / len(pvols)
                sd = math.sqrt(sum((x - mv) ** 2 for x in pvols) / len(pvols))
                vz = ((vol - mv) / sd) if sd > 1e-12 else 0.0
                ph = max(x[0] for x in list(win_hl)[-20:])
                pl = min(x[1] for x in list(win_hl)[-20:])
                adv_sweep = (vz >= 2.0) and (
                    (side == "LONG" and hi > ph and cl < ph)
                    or (side == "SHORT" and lo < pl and cl > pl)
                )
                if adv_sweep:
                    raw_pct = ((cl / pos["entry_px"]) - 1.0) * 100.0 if side == "LONG" else ((pos["entry_px"] / cl) - 1.0) * 100.0
                    net_pct = raw_pct - (entry_fee_rate + mkt_exit_fee_rate) * 100.0
                    if net_pct >= def_min_net_pct:
                        pos["def_done"] = True
                        def_triggers += 1
                        _close(cl, ts, EXIT_WHALE_DEFENSE, 0.5)

        prior_c = list(win_c)
        prior_cvd = list(win_cvd)
        win_c.append(cl)
        win_v.append(vol)
        win_hl.append((hi, lo))
        if b.get("cvd") is not None:
            win_cvd.append(float(b["cvd"]))

        # 3) Strictly causal signal generation
        if pos is None and pending is None and len(prior_c) >= 30 and (not flow_active or len(prior_cvd) >= 6):
            sig_side: str | None = None
            pat: str | None = None
            if pattern_mode in ("both", "mom"):
                ref = prior_c[-10]
                if ref > 0:
                    chg = (cl / ref - 1.0) * 100.0
                    thr = 0.12 * thr_mult
                    if chg >= thr and (ts - last_fire.get("MOM", 0.0)) >= fire_gap_sec:
                        sig_side, pat = "LONG", "BX_MOMENTUM_BURST"
                    elif chg <= -thr and (ts - last_fire.get("MOM", 0.0)) >= fire_gap_sec:
                        sig_side, pat = "SHORT", "BX_MOMENTUM_BURST"
            if sig_side is None and pattern_mode in ("both", "stretch"):
                mean30 = sum(prior_c[-30:]) / 30.0
                dev = (cl / mean30 - 1.0) * 100.0
                thr = 0.25 * thr_mult
                if dev <= -thr and (ts - last_fire.get("STR", 0.0)) >= fire_gap_sec:
                    sig_side, pat = "LONG", "BX_STRETCH_REVERT"
                elif dev >= thr and (ts - last_fire.get("STR", 0.0)) >= fire_gap_sec:
                    sig_side, pat = "SHORT", "BX_STRETCH_REVERT"

            if sig_side is not None and use_trend_filter:
                if (sig_side == "LONG" and cur_trend != "UP") or (sig_side == "SHORT" and cur_trend != "DOWN"):
                    sig_side = None
            if sig_side is not None and flow_active:
                ad = _f(b.get("aggressor_delta"), 0.0) or 0.0
                cvd_delta = float(b["cvd"]) - prior_cvd[-6]
                if (sig_side == "LONG" and not (ad > 0 and cvd_delta > 0)) or (
                    sig_side == "SHORT" and not (ad < 0 and cvd_delta < 0)
                ):
                    sig_side = None
            if sig_side is not None and pat is not None:
                last_fire["MOM" if pat == "BX_MOMENTUM_BURST" else "STR"] = ts
                if use_maker_entry:
                    lp = cl * (1.0 - maker_offset_pct / 100.0) if sig_side == "LONG" else cl * (1.0 + maker_offset_pct / 100.0)
                    pending = {
                        "limit_px": lp, "side": sig_side, "pattern": pat,
                        "expires_ts": ts + maker_wait_bars * 300.0,
                    }
                else:
                    pos = {
                        "entry_ts": ts, "entry_px": cl, "side": sig_side,
                        "pattern": pat, "rem_notional": notional,
                        "tp_px": cl * (1.0 + tp_pct / 100.0) if sig_side == "LONG" else cl * (1.0 - tp_pct / 100.0),
                        "sl_px": cl * (1.0 - sl_pct / 100.0) if sig_side == "LONG" else cl * (1.0 + sl_pct / 100.0),
                        "def_done": False,
                    }

    if pos is not None:
        _close(float(bars_5m[-1]["close"]), float(bars_5m[-1]["ts"]), "EXIT_TIME_LIMIT", 1.0)

    overall = _summarize_5m_trades(trades)
    oos_trades_list = [t for t in trades if t["split"] == "test"]
    splits = {
        "train": _summarize_5m_trades([t for t in trades if t["split"] == "train"]),
        "validation": _summarize_5m_trades([t for t in trades if t["split"] == "validation"]),
        "test": _summarize_5m_trades(oos_trades_list),
    }
    oos_gw = sum(t["net_pnl"] for t in oos_trades_list if t["net_pnl"] > 0)
    oos_gl = abs(sum(t["net_pnl"] for t in oos_trades_list if t["net_pnl"] < 0))
    splits["test"]["_raw_gw"] = round(oos_gw, 4)
    splits["test"]["_raw_gl"] = round(oos_gl, 4)
    oos = splits["test"]
    gate_ok = bool(oos["profit_factor"] > live_gate_pf and oos["net_pnl_usdt"] > 0.0)
    total_maker_orders = filled_maker + missed_maker
    return {
        "symbol": sym,
        "bars_5m": n,
        "earliest_utc": _utc_iso(bars_5m[0]["ts"]),
        "latest_utc": _utc_iso(bars_5m[-1]["ts"]),
        "span_days": round((bars_5m[-1]["ts"] - bars_5m[0]["ts"]) / DAY, 2),
        "applied_to_live": False,
        "live_gate_passed": gate_ok,
        "flow_confirm_active": flow_active,
        "maker_fill_rate_pct": round((filled_maker / total_maker_orders * 100.0) if total_maker_orders else 100.0, 2),
        "whale_defense_triggers": def_triggers,
        "overall": overall,
        "splits": splits,
        "warnings": warnings,
    }


def render_5m_strategy_markdown(report: dict[str, Any]) -> str:
    cfg = report["config"]
    lines = [
        "# گزارش ارتقای استراتژی 5m و آزمون خارج از نمونه (OOS Test 20%)",
        "",
        f"- **وضعیت اعمال روی LIVE:** `{report['applied_to_live']}` | **عبور از قفل ایمنی سبد (`PF > {cfg['live_gate_pf']}` و سود خالص مثبت):** `{report['portfolio_live_gate_passed']}`",
        f"- **تنظیمات:** `TP={cfg['tp_pct']}% / SL={cfg['sl_pct']}%`, `1h Trend={cfg['use_trend_filter']}`, `Flow (agg_delta+CVD)={cfg['use_flow_confirm']}`, `Maker={cfg['use_maker_entry']} (offset {cfg['maker_offset_pct']}%, wait {cfg['maker_wait_bars']}×5m)`, `EXIT_WHALE_DEFENSE={cfg['use_whale_defense']} (min_net>={cfg['def_min_net_pct']}%)`, `pattern={cfg['pattern_mode']}`",
        f"- **مدل کارمزد:** ورود Maker=`0.04%` / Taker=`0.10%` | TP Limit=`0.04%` | SL/Time/Defense=`0.10%` | ترتیب برخورد هم‌زمان در کندل: **محافظه‌کارانه (SL قبل از TP)**",
        "",
        "## مقایسه ۴ نماد (`BTC, ETH, SOL, HYPE`)",
        "| نماد | معاملات (کل) | WR% | PF (کل) | Gross | Fee | Net (کل) | DD% | OOS n | OOS WR% | OOS PF | OOS Net | OOS DD% | Fill% | Def | LIVE Gate |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for sym, r in report["symbols"].items():
        ov, oos = r["overall"], r["splits"]["test"]
        gate = "✅ PASS" if r["live_gate_passed"] else "🔒 LOCKED"
        lines.append(
            f"| **{sym}** | {ov['n_trades']} | {ov['win_rate_pct']}% | {ov['profit_factor']} | {ov['gross_pnl_usdt']:+.2f} | {ov['total_fee_usdt']:.2f} | {ov['net_pnl_usdt']:+.2f} | {ov['max_drawdown_pct']}% | {oos['n_trades']} | {oos['win_rate_pct']}% | {oos['profit_factor']} | {oos['net_pnl_usdt']:+.2f} | {oos['max_drawdown_pct']}% | {r['maker_fill_rate_pct']}% | {r['whale_defense_triggers']} | {gate} |"
        )
    tot = report["portfolio_totals"]
    lines += [
        f"| **جمع** | {tot['all_trades']} | — | — | {tot['all_gross_usdt']:+.2f} | {tot['all_fee_usdt']:.2f} | **{tot['all_net_usdt']:+.2f}** | — | {tot['oos_trades']} | — | **{tot['oos_pf']}** | **{tot['oos_net_usdt']:+.2f}** | — | — | — | {'✅ PASS' if report['portfolio_live_gate_passed'] else '🔒 LOCKED'} |",
    ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Historical Warmup & Backtest (isolated, never pollutes LIVE)")
    parser.add_argument("--symbols", default="BTC,ETH,SOL")
    parser.add_argument("--source", default="bitunix", choices=("bitunix", "hyperliquid", "hyperliquid_csv"))
    parser.add_argument("--interval", default="1m", choices=("1m", "5m"))
    parser.add_argument("--days", type=int, default=180)
    parser.add_argument("--db", default=str(DEFAULT_HIST_DB))
    parser.add_argument("--download", action="store_true")
    parser.add_argument("--ingest-csv", action="append", default=[])
    parser.add_argument("--leverage", type=float, default=3.0)
    parser.add_argument("--position-usdt", type=float, default=50.0)
    parser.add_argument("--fire-gap-sec", type=float, default=900.0)
    parser.add_argument("--strategy-5m", action="store_true", help="Run zero-lookahead 5m upgraded strategy OOS test")
    parser.add_argument("--tp-pct", type=float, default=2.4)
    parser.add_argument("--sl-pct", type=float, default=1.2)
    parser.add_argument("--thr-mult", type=float, default=3.0)
    parser.add_argument("--pattern-mode", default="both", choices=("both", "mom", "stretch"))
    parser.add_argument("--no-trend-filter", action="store_true")
    parser.add_argument("--no-flow-confirm", action="store_true")
    parser.add_argument("--no-maker-entry", action="store_true")
    parser.add_argument("--maker-offset-pct", type=float, default=0.05)
    parser.add_argument("--maker-wait-bars", type=int, default=3)
    parser.add_argument("--no-whale-defense", action="store_true")
    parser.add_argument("--def-min-net-pct", type=float, default=0.80)
    parser.add_argument("--live-gate-pf", type=float, default=1.15)
    parser.add_argument("--out-json", default="")
    parser.add_argument("--out-md", default="")
    args = parser.parse_args(argv)

    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    warnings: list[str] = []
    if args.download:
        warnings.extend(download_history_to_store(Path(args.db), symbols, args.source, args.interval, args.days))

    bars: list[dict[str, Any]] = []
    if args.ingest_csv:
        for csv_path in args.ingest_csv:
            bars.extend(load_csv_bars(Path(csv_path), symbols[0]))
    else:
        bars = load_store_bars(Path(args.db), symbols, args.source, days=args.days)

    if args.strategy_5m:
        per_sym: dict[str, Any] = {}
        all_gross = all_fee = all_net = oos_net = oos_gw = oos_gl = 0.0
        all_trades = oos_trades = 0
        for sym in symbols:
            res = run_5m_strategy_backtest(
                bars, symbol=sym, tp_pct=args.tp_pct, sl_pct=args.sl_pct,
                fire_gap_sec=args.fire_gap_sec, thr_mult=args.thr_mult,
                leverage=args.leverage, position_usdt=args.position_usdt,
                use_trend_filter=not args.no_trend_filter,
                use_flow_confirm=not args.no_flow_confirm,
                use_maker_entry=not args.no_maker_entry,
                maker_offset_pct=args.maker_offset_pct,
                maker_wait_bars=args.maker_wait_bars,
                use_whale_defense=not args.no_whale_defense,
                def_min_net_pct=args.def_min_net_pct,
                pattern_mode=args.pattern_mode,
                live_gate_pf=args.live_gate_pf,
            )
            per_sym[sym] = res
            ov, oos = res["overall"], res["splits"]["test"]
            all_trades += ov["n_trades"]
            all_gross += ov["gross_pnl_usdt"]
            all_fee += ov["total_fee_usdt"]
            all_net += ov["net_pnl_usdt"]
            oos_trades += oos["n_trades"]
            oos_net += oos["net_pnl_usdt"]
            oos_gw += float(oos.pop("_raw_gw", 0.0))
            oos_gl += float(oos.pop("_raw_gl", 0.0))
        oos_pf = round((oos_gw / oos_gl) if oos_gl > 1e-12 else (99.0 if oos_gw > 0 else 0.0), 3)
        port_gate = bool(oos_pf > args.live_gate_pf and oos_net > 0.0)
        report = {
            "schema_version": "1.0-strategy-5m",
            "applied_to_live": False,
            "portfolio_live_gate_passed": port_gate,
            "config": {
                "tp_pct": args.tp_pct, "sl_pct": args.sl_pct, "thr_mult": args.thr_mult,
                "fire_gap_sec": args.fire_gap_sec, "pattern_mode": args.pattern_mode,
                "use_trend_filter": not args.no_trend_filter,
                "use_flow_confirm": not args.no_flow_confirm,
                "use_maker_entry": not args.no_maker_entry,
                "maker_offset_pct": args.maker_offset_pct,
                "maker_wait_bars": args.maker_wait_bars,
                "use_whale_defense": not args.no_whale_defense,
                "def_min_net_pct": args.def_min_net_pct,
                "live_gate_pf": args.live_gate_pf,
            },
            "symbols": per_sym,
            "portfolio_totals": {
                "all_trades": all_trades,
                "all_gross_usdt": round(all_gross, 4),
                "all_fee_usdt": round(all_fee, 4),
                "all_net_usdt": round(all_net, 4),
                "oos_trades": oos_trades,
                "oos_pf": oos_pf,
                "oos_net_usdt": round(oos_net, 4),
            },
            "warnings": warnings,
        }
        md = render_5m_strategy_markdown(report)
    else:
        report = run_historical_warmup(
            bars,
            source_label=args.source,
            symbols=symbols,
            warnings=warnings,
            leverage=args.leverage,
            position_usdt=args.position_usdt,
            fire_gap_sec=args.fire_gap_sec,
        )
        md = render_markdown_report(report)
    print(md)
    if args.out_json:
        out_j = Path(args.out_json)
        out_j.parent.mkdir(parents=True, exist_ok=True)
        out_j.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    if args.out_md:
        out_m = Path(args.out_md)
        out_m.parent.mkdir(parents=True, exist_ok=True)
        out_m.write_text(md, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
