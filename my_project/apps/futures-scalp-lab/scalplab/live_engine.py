"""Local dual-mode trading engine and read-only dashboard API.

The default market source is Hyperliquid public data. PAPER is simulated locally.
LIVE is fail-closed: this package intentionally ships no exchange order router;
a venue-specific, audited adapter must be injected before any live execution.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional
from urllib.parse import parse_qs, urlparse

from .config import DEFAULT_TIMEFRAME
from .data import Candle
from .hyperliquid_feed import DEFAULT_ENDPOINT, HyperliquidFeed
from .indicators import build_snapshot
from .models import (AdaptiveMlModel, BollingerSqueeze, DonchianBreakout,
                     EmaCross, MacdFlip, RsiReversion)
from .pattern_miner import PatternMiner, pattern_bucket
from .runner import DEFAULT_PARAMS
from .storage import DEFAULT_DB_PATH, Storage

LIVE_TRADING_UNLOCKED = False  # Explicit code-level safety lock; leave disabled by default.
LIVE_DAILY_LOSS_LIMIT_USDT = 25.0
DEFAULT_PORT = 8788
SUPPORTED_TIMEFRAMES = ("1m", "5m", "15m", "1h", "4h")


class EnvironmentLiveAdapter:
    """Fail-closed adapter boundary; no signing or exchange requests are bundled."""
    def __init__(self, submitter=None):
        self.submitter = submitter

    @staticmethod
    def credentials_present() -> bool:
        return bool(os.environ.get("HYPERLIQUID_API_KEY") and
                    os.environ.get("HYPERLIQUID_API_SECRET"))

    def submit(self, order: dict) -> dict:
        if not LIVE_TRADING_UNLOCKED:
            raise PermissionError("LIVE trading is locked in scalplab.live_engine")
        if os.environ.get("SCALPLAB_LIVE_TRADING_UNLOCKED") != "1":
            raise PermissionError("Set SCALPLAB_LIVE_TRADING_UNLOCKED=1 after explicit review")
        if not self.credentials_present():
            raise PermissionError("Local HYPERLIQUID_API_KEY/SECRET environment values are required")
        if self.submitter is None:
            raise RuntimeError("No audited exchange execution adapter is configured; order not sent")
        return self.submitter(order)


class HyperliquidMarketSource:
    """Pull recent public candles plus current L2 and funding context."""
    def __init__(self, coin="BTC", timeframe=DEFAULT_TIMEFRAME, endpoint=DEFAULT_ENDPOINT,
                 timeout=8.0):
        self.coin = coin.upper()
        self.timeframe = timeframe
        self.feed = HyperliquidFeed(endpoint=endpoint, timeout=timeout)
        self.interval_ms = self._interval_ms(timeframe)
        self.previous_oi = None

    @staticmethod
    def _interval_ms(tf):
        tf = str(tf).lower()
        if tf.endswith("m") and tf[:-1].isdigit():
            return int(tf[:-1]) * 60_000
        if tf.endswith("h") and tf[:-1].isdigit():
            return int(tf[:-1]) * 3_600_000
        if tf.endswith("d") and tf[:-1].isdigit():
            return int(tf[:-1]) * 86_400_000
        raise ValueError("timeframe must be N-minute, N-hour, or N-day (e.g. 1m)")

    def poll(self):
        now_ms = int(time.time() * 1000)
        payload = self.feed.post_info({"type": "candleSnapshot", "req": {
            "coin": self.coin, "interval": self.timeframe,
            "startTime": now_ms - 500 * self.interval_ms, "endTime": now_ms}})
        if not isinstance(payload, list):
            raise RuntimeError("Invalid Hyperliquid candleSnapshot response")
        candles = [Candle(int(row["t"]), float(row["o"]), float(row["h"]),
                          float(row["l"]), float(row["c"]), float(row.get("v", 0)))
                   for row in payload if isinstance(row, dict) and
                   all(k in row for k in ("t", "o", "h", "l", "c"))]
        # Never feed an unfinished candle to a closed-candle indicator snapshot.
        candles = [c for c in candles if c.ts + self.interval_ms <= now_ms]
        if not candles:
            raise RuntimeError("No closed candles returned by Hyperliquid")
        contexts = self.feed.get_meta_and_contexts((self.coin,))
        ctx = contexts.get(self.coin, {})
        book = self.feed.get_l2_features(self.coin)
        oi = ctx.get("open_interest")
        oi_delta = (0.0 if self.previous_oi in (None, 0) or oi is None else
                    (float(oi) / self.previous_oi - 1.0) * 100.0)
        if oi is not None:
            self.previous_oi = float(oi)
        market = {"imbalance": book["ob_imbalance_10"],
                  "ob_imbalance_5": book["ob_imbalance_5"],
                  "ob_imbalance_10": book["ob_imbalance_10"],
                  "funding": ctx.get("funding_rate", 0.0),
                  "oi_change": oi_delta, "open_interest": oi,
                  "mark_px": ctx.get("mark_px", book["mid_px"]),
                  "spread_pct": book["spread_pct"], **book,
                  "captured_ts": now_ms}
        return candles, market


class LiveTradingEngine:
    def __init__(self, symbol="BTCUSDT", coin="BTC", timeframe=None,
                 db_path=DEFAULT_DB_PATH, auto_trade=True, market_source=None,
                 live_adapter=None, initial_balance=1000.0, interval=2.0,
                 daily_loss_limit=LIVE_DAILY_LOSS_LIMIT_USDT):
        self.symbol = symbol.upper()
        self.coin = coin.upper()
        self.storage = Storage(db_path)
        saved_timeframe = self.storage.get_setting("timeframe")
        selected_timeframe = timeframe or saved_timeframe or DEFAULT_TIMEFRAME
        self.timeframe = self._validate_timeframe(selected_timeframe)
        if timeframe is not None or saved_timeframe is None:
            self.storage.set_setting("timeframe", self.timeframe)
        self.timeframe_changed_at_ms = 0
        self.interval = max(0.25, float(interval))
        self.market_source = market_source or HyperliquidMarketSource(coin, self.timeframe)
        if hasattr(self.market_source, "timeframe"):
            self.market_source.timeframe = self.timeframe
        if hasattr(self.market_source, "interval_ms"):
            self.market_source.interval_ms = HyperliquidMarketSource._interval_ms(self.timeframe)
        self.live_adapter = live_adapter or EnvironmentLiveAdapter()
        self.auto_trade = bool(auto_trade)
        self.initial_balance = float(initial_balance)
        self.balance = self.initial_balance
        self.daily_loss_limit = max(0.0, float(daily_loss_limit))
        self.daily_realized = 0.0
        self.connected = False
        self.last_error = ""
        self.last_price = None
        self.last_market = {}
        self.last_snapshot = {}
        self.last_heartbeat = None
        self.ticks = 0
        self.last_processed_ts = None
        self.last_managed_candle_ts = None
        self.closed_candles = []
        self.stored_candle_ts = self.storage.known_candle_timestamps(self.symbol, self.timeframe)
        self.positions = {}
        self._restore_paper_state()
        self.stop_event = threading.Event()
        self._state_lock = threading.RLock()
        self.params = dict(DEFAULT_PARAMS)
        self.params.update({"trend_24": 0, "trend_96": 0})
        import random
        self.model = AdaptiveMlModel({"ml_weights_path": os.environ.get(
            "SCALPLAB_ML_WEIGHTS", "ml_weights.json"), "ml_fee_frac": 0.0008},
            random.Random(7), load_weights=True)
        monitor_classes = (EmaCross, RsiReversion, DonchianBreakout,
                           BollingerSqueeze, MacdFlip)
        self.model_monitors = {cls.id: cls(self.params, random.Random(100 + index))
                               for index, cls in enumerate(monitor_classes)}
        self.models_overview = {"bar_ts": None, "regime": "unknown", "models": [],
                                "top_weights": [], "weights_trained": False}
        self.pattern_miner = PatternMiner(storage=self.storage)
        self._pattern_cache = None
        self._blocked_patterns = self._load_blocked_patterns()

    def _restore_paper_state(self):
        day_start = datetime.now(timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000
        total_pnl, self.daily_realized = self.storage.realized_pnl(int(day_start))
        self._daily_day = datetime.now(timezone.utc).date()
        self.balance = self.initial_balance + total_pnl
        for row in self.storage.open_positions():
            details = json.loads(row.get("details_json") or "{}")
            if row["mode"] != "PAPER":
                # External LIVE state is never claimed/managed without a venue adapter.
                continue
            self.positions[row["signal_id"]] = {
                "signal_id": row["signal_id"], "symbol": row["symbol"],
                "source": row["source"], "mode": row["mode"], "side": row["side"],
                "status": row["status"], "entry_price": row["entry_price"],
                "mark_price": row["mark_price"], "size_usdt": row["size_usdt"],
                "leverage": row["leverage"], "notional_usdt": row["notional_usdt"],
                "tp_price": row["tp_price"], "sl_price": row["sl_price"],
                "stop_price": row["stop_price"],
                "trailing_stop": bool(row["trailing_stop"]),
                "pnl_unrealized": row["pnl_unrealized"],
                "reason": details.get("reason", "restored PAPER position"),
                "opened_ts": row["ts"],
                "best_price": float(details.get("best_price", row["entry_price"])),
                "risk_distance": float(details.get(
                    "risk_distance", abs(row["entry_price"] - row["sl_price"]))),
            }

    def _refresh_daily_pnl(self):
        now = datetime.now(timezone.utc)
        if now.date() != self._daily_day:
            self._daily_day = now.date()
        day_start = now.replace(hour=0, minute=0, second=0,
                                 microsecond=0).timestamp() * 1000
        _, self.daily_realized = self.storage.realized_pnl(int(day_start))

    def _require_fresh_market(self):
        captured = int(self.last_market.get("captured_ts") or 0)
        if (not self.connected or not captured or
                int(time.time() * 1000) - captured > 5000):
            raise RuntimeError("Market feed is disconnected or older than 5 seconds")

    @staticmethod
    def _side_sign(side):
        return 1 if side == "LONG" else -1

    def _event_snapshot(self, snap):
        return {k: v for k, v in (snap or {}).items()
                if isinstance(v, (str, int, float, bool)) or v is None}

    def _pnl(self, pos, price):
        sign = self._side_sign(pos["side"])
        gross = sign * (float(price) - pos["entry_price"]) / pos["entry_price"] * pos["notional_usdt"]
        fees = 2.0 * pos["notional_usdt"] * 0.0004
        return gross - fees

    def _record_signal(self, source, side, price, reason, snapshot, market,
                       details=None):
        weights = {r: list(v) for r, v in self.model.weights.items()}
        return self.storage.record_signal(
            symbol=self.symbol, ts=int(time.time() * 1000), source=source, side=side,
            price=price, reason=reason, indicators=self._event_snapshot(snapshot),
            orderbook={
                "best_bid": market.get("best_bid"), "best_ask": market.get("best_ask"),
                "mid_px": market.get("mid_px"), "spread_pct": market.get("spread_pct"),
                "ob_imbalance_5": market.get("ob_imbalance_5"),
                "ob_imbalance_10": market.get("ob_imbalance_10", market.get("imbalance")),
                "funding_rate": market.get("funding_rate", market.get("funding")),
                "oi_change_pct": market.get("oi_change_pct", market.get("oi_change")),
                "open_interest": market.get("open_interest")},
            model_weights=weights, details=details or {})

    def _open_position(self, *, source, mode, side, price, size_usdt, leverage,
                       tp_pct, sl_pct, reason, snapshot=None, market=None,
                       signal_id=None):
        side = str(side).upper()
        mode = str(mode).upper()
        source = str(source).upper()
        if side not in ("LONG", "SHORT"):
            raise ValueError("side must be LONG or SHORT")
        if mode not in ("PAPER", "LIVE"):
            raise ValueError("mode must be PAPER or LIVE")
        values = (float(price), float(size_usdt), float(leverage),
                  float(tp_pct), float(sl_pct))
        if not all(math.isfinite(v) for v in values):
            raise ValueError("order values must be finite")
        price, size_usdt, leverage, tp_pct, sl_pct = values
        if price <= 0 or size_usdt <= 0 or not (1 <= leverage <= 50):
            raise ValueError("price and size must be positive; leverage must be 1..50")
        if not (0 < tp_pct <= 100 and 0 < sl_pct <= 100):
            raise ValueError("tp_pct and sl_pct must be >0 and <=100")
        if mode == "PAPER" and size_usdt > max(0.0, self.balance):
            raise ValueError("size_usdt margin exceeds available PAPER balance")
        if mode == "LIVE":
            # A real exchange integration is deliberately opt-in and fail-closed.
            self._refresh_daily_pnl()
            if self.daily_realized <= -self.daily_loss_limit:
                raise PermissionError("Daily loss kill-switch is active")
            if not LIVE_TRADING_UNLOCKED:
                raise PermissionError("LIVE trading is locked in scalplab.live_engine")
            if os.environ.get("SCALPLAB_LIVE_TRADING_UNLOCKED") != "1":
                raise PermissionError("Set SCALPLAB_LIVE_TRADING_UNLOCKED=1 after explicit review")
            if not EnvironmentLiveAdapter.credentials_present():
                raise PermissionError("Local HYPERLIQUID_API_KEY/SECRET environment values are required")
            self.live_adapter.submit({"symbol": self.symbol, "side": side,
                "size_usdt": size_usdt, "leverage": leverage,
                "tp_pct": tp_pct, "sl_pct": sl_pct})
        sign = self._side_sign(side)
        tp = price * (1 + sign * tp_pct / 100)
        sl = price * (1 - sign * sl_pct / 100)
        signal_id = signal_id or self._record_signal(source, side, price, reason,
            snapshot or {}, market or {}, {"size_usdt": size_usdt,
            "leverage": leverage, "tp_pct": tp_pct, "sl_pct": sl_pct, "mode": mode,
            "timeframe": self.timeframe})
        now = int(time.time() * 1000)
        pos = {"signal_id": signal_id, "symbol": self.symbol, "source": source,
               "mode": mode, "side": side, "status": "OPEN", "entry_price": price,
               "mark_price": price, "size_usdt": size_usdt, "leverage": leverage,
               "notional_usdt": size_usdt * leverage, "tp_price": tp,
               "sl_price": sl, "stop_price": sl, "trailing_stop": False,
               "pnl_unrealized": self._pnl({"side": side, "entry_price": price,
                   "notional_usdt": size_usdt * leverage}, price),
               "reason": reason, "opened_ts": now, "best_price": price,
               "risk_distance": abs(price - sl), "size_quote": size_usdt}
        self.storage.create_position(signal_id=signal_id, symbol=self.symbol, ts=now,
            source=source, mode=mode, side=side, entry_price=price,
            size_usdt=size_usdt, leverage=leverage, tp_price=tp, sl_price=sl,
            details={"reason": reason, "risk_distance": pos["risk_distance"],
                     "best_price": price, "trailing_stop": False,
                     "timeframe": self.timeframe})
        self.positions[signal_id] = pos
        return dict(pos)

    def manual_order(self, payload):
        with self._state_lock:
            return self._manual_order_unlocked(payload)

    def _manual_order_unlocked(self, payload):
        if not isinstance(payload, dict):
            raise ValueError("JSON body must be an object")
        allowed = {"symbol", "side", "size_usdt", "leverage", "tp_pct", "sl_pct", "mode"}
        required = {"side", "size_usdt", "leverage", "tp_pct", "sl_pct", "mode"}
        missing = required - set(payload)
        if missing:
            raise ValueError("missing fields: " + ", ".join(sorted(missing)))
        unknown = set(payload) - allowed
        if unknown:
            raise ValueError("unsupported fields: " + ", ".join(sorted(unknown)))
        symbol = str(payload.get("symbol", self.symbol)).upper()
        if symbol != self.symbol:
            raise ValueError(f"engine is configured for {self.symbol} only")
        self._require_fresh_market()
        if self.last_price is None:
            raise RuntimeError("Market price is not available yet")
        if any(p["symbol"] == symbol and p["status"] == "OPEN"
               for p in self.positions.values()):
            raise ValueError("an open position already exists for this symbol")
        return self._open_position(source="MANUAL", mode=payload.get("mode", "PAPER"),
            side=payload.get("side", ""), price=self.last_price,
            size_usdt=payload.get("size_usdt", 0), leverage=payload.get("leverage", 1),
            tp_pct=payload.get("tp_pct", 1), sl_pct=payload.get("sl_pct", 1),
            reason="manual API order", snapshot=self.last_snapshot,
            market=self.last_market)

    def _close_position(self, pos, price, reason, ts):
        pnl = self._pnl(pos, price)
        pos.update({"status": "CLOSED", "mark_price": price,
                    "pnl_unrealized": 0.0, "pnl_realized": pnl,
                    "exit_price": price, "exit_reason": reason})
        self.balance += pnl
        self.daily_realized += pnl
        self.storage.update_position(pos["signal_id"], ts=ts, mark_price=price,
            pnl_unrealized=0.0, status="CLOSED", pnl_realized=pnl,
            exit_price=price, exit_reason=reason)

    def _manage_positions(self, candle, price, now_ms):
        for pos in list(self.positions.values()):
            if pos["status"] != "OPEN":
                continue
            sign = self._side_sign(pos["side"])
            pos["mark_price"] = price
            pos["pnl_unrealized"] = self._pnl(pos, price)
            bar_high = candle.h if candle else price
            bar_low = candle.l if candle else price
            # Test stops/targets already active before this bar. If both are hit,
            # stop wins conservatively; newly raised stops apply to the next tick.
            if sign > 0:
                stop_hit = bar_low <= pos["stop_price"]
                tp_hit = bar_high >= pos["tp_price"]
            else:
                stop_hit = bar_high >= pos["stop_price"]
                tp_hit = bar_low <= pos["tp_price"]
            if stop_hit:
                self._close_position(pos, pos["stop_price"],
                    "TRAILING_STOP" if pos["trailing_stop"] else "STOP_LOSS", now_ms)
                continue
            if tp_hit:
                self._close_position(pos, pos["tp_price"], "TAKE_PROFIT", now_ms)
                continue
            if sign > 0:
                pos["best_price"] = max(pos["best_price"], bar_high)
                favorable = pos["best_price"] - pos["entry_price"]
            else:
                pos["best_price"] = min(pos["best_price"], bar_low)
                favorable = pos["entry_price"] - pos["best_price"]
            risk = pos["risk_distance"]
            new_stop = pos["stop_price"]
            if favorable >= risk:
                breakeven = pos["entry_price"] * (1 + sign * 0.0008)
                if (sign > 0 and breakeven > new_stop) or (sign < 0 and breakeven < new_stop):
                    new_stop = breakeven
            if favorable >= 1.5 * risk:
                pos["trailing_stop"] = True
                trailing = pos["best_price"] - sign * risk
                if (sign > 0 and trailing > new_stop) or (sign < 0 and trailing < new_stop):
                    new_stop = trailing
            pos["stop_price"] = new_stop
            self.storage.update_position(pos["signal_id"], ts=now_ms,
                mark_price=price, pnl_unrealized=pos["pnl_unrealized"],
                stop_price=pos["stop_price"], trailing_stop=pos["trailing_stop"],
                details={"reason": pos["reason"], "risk_distance": pos["risk_distance"],
                         "best_price": pos["best_price"],
                         "trailing_stop": pos["trailing_stop"],
                         "timeframe": self.timeframe})

    def process_market(self, candles, market):
        with self._state_lock:
            return self._process_market_unlocked(candles, market)

    def _process_market_unlocked(self, candles, market):
        if not candles:
            raise ValueError("empty candle batch")
        now_ms = int(market.get("captured_ts", time.time() * 1000))
        self.connected = True
        self.last_error = ""
        self.last_market = dict(market)
        mark = float(market.get("mark_px") or candles[-1].c)
        self.last_price = mark
        all_candles = sorted(candles, key=lambda c: c.ts)
        if len(all_candles) > 500:
            all_candles = all_candles[-500:]
        snaps = build_snapshot(all_candles, self.params)
        for i, candle in enumerate(all_candles):
            if candle.ts in self.stored_candle_ts:
                continue
            pattern = None
            if i > 0 and snaps[i] is not None and snaps[i - 1] is not None:
                gap_now = snaps[i]["ema_fast"] - snaps[i]["ema_slow"]
                gap_prev = snaps[i - 1]["ema_fast"] - snaps[i - 1]["ema_slow"]
                if gap_prev <= 0 < gap_now:
                    pattern = "EMA_BULL_CROSS"
                elif gap_prev >= 0 > gap_now:
                    pattern = "EMA_BEAR_CROSS"
            self.storage.record_market({"symbol": self.symbol, "timeframe": self.timeframe,
                "ts": candle.ts, "candle_ts": candle.ts, "open": candle.o, "high": candle.h,
                "low": candle.l, "close": candle.c, "volume": candle.v,
                "pattern": pattern,
                "regime": "bull" if (snaps[i] and snaps[i]["ema_fast"] > snaps[i]["ema_slow"])
                    else "bear" if snaps[i] else None,
                "indicators": snaps[i] or {}, "source": "HYPERLIQUID_CANDLE", "status": "OK"})
            self.stored_candle_ts.add(candle.ts)
        newest = all_candles[-1]
        self.storage.record_market({"symbol": self.symbol, "timeframe": self.timeframe,
            "ts": now_ms, "candle_ts": newest.ts, "open": newest.o, "high": newest.h,
            "low": newest.l, "close": newest.c, "volume": newest.v,
            "regime": "bull" if (snaps[-1] and snaps[-1]["ema_fast"] > snaps[-1]["ema_slow"])
                else "bear" if snaps[-1] else None,
            "imbalance": market.get("imbalance"), "funding": market.get("funding"),
            "oi_change": market.get("oi_change"), "mark_px": market.get("mark_px"),
            "spread_pct": market.get("spread_pct"), "indicators": snaps[-1] or {},
            "source": "HYPERLIQUID_TICK", "status": "OK"})
        self.ticks = self.storage.count_market_ticks()
        newest = all_candles[-1]
        management_candle = (newest if newest.ts != self.last_managed_candle_ts else None)
        self._manage_positions(management_candle, mark, now_ms)
        if management_candle is not None:
            self.last_managed_candle_ts = newest.ts
        self.last_snapshot = dict(snaps[-1] or {})
        self.last_snapshot.update({"ob_imbalance_5": market.get("ob_imbalance_5", 0),
            "ob_imbalance_10": market.get("ob_imbalance_10", market.get("imbalance", 0)),
            "funding_rate": market.get("funding", 0), "oi_change_pct": market.get("oi_change", 0),
            "hl_available": 1.0})
        # Run ML only once per fully-closed bar. After a timeframe switch, wait
        # for a candle that actually closed on the newly selected timeframe.
        if newest.ts != self.last_processed_ts and snaps[-1] is not None:
            interval_ms = max(1, int(getattr(self.market_source, "interval_ms", 60_000)))
            if newest.ts + interval_ms > self.timeframe_changed_at_ms:
                snap = self.last_snapshot
                spread = snap.get("ema_fast", mark) - snap.get("ema_slow", mark)
                snap["regime"] = "bull" if spread > 0 else "bear"
                idx = int(newest.ts // interval_ms)
                result = self.model.maybe_signal(idx, newest.ts, snap, None, mark)
                if result and self.is_pattern_blocked(snap, market):
                    result = None
                if self.auto_trade and result and not any(
                        p["symbol"] == self.symbol and p["status"] == "OPEN"
                        for p in self.positions.values()):
                    side = "LONG" if result[0] > 0 else "SHORT"
                    atr_abs = max(float(snap.get("atr_abs", 0) or mark * 0.005), mark * 0.001)
                    sl_pct = max(0.1, atr_abs / mark * 100 * 1.5)
                    tp_pct = sl_pct * 2.0
                    self._open_position(source="AUTO", mode="PAPER", side=side,
                        price=mark, size_usdt=min(25.0, self.balance * 0.05), leverage=1.0,
                        tp_pct=tp_pct, sl_pct=sl_pct, reason=result[2],
                        snapshot=snap, market=market)
            self.last_processed_ts = newest.ts
        self._update_models_overview(all_candles, snaps)
        self.last_heartbeat = self.status()

    def _update_models_overview(self, candles, snapshots):
        valid = [(index, candle, snapshots[index])
                 for index, candle in enumerate(candles) if snapshots[index] is not None]
        if not valid:
            return
        latest_index, latest_candle, latest_snapshot = valid[-1]
        previous_snapshot = snapshots[latest_index - 1] if latest_index > 0 else None
        latest = dict(latest_snapshot)
        spread = float(latest.get("ema_fast", latest_candle.c)) - float(
            latest.get("ema_slow", latest_candle.c))
        latest["regime"] = "bull" if spread > 0 else "bear"
        latest.update({"ob_imbalance_5": self.last_market.get("ob_imbalance_5", 0),
                       "ob_imbalance_10": self.last_market.get(
                           "ob_imbalance_10", self.last_market.get("imbalance", 0)),
                       "funding_rate": self.last_market.get("funding", 0),
                       "oi_change_pct": self.last_market.get("oi_change", 0),
                       "hl_available": 1.0})
        votes = []
        labels = {"ema_cross": "EMA Cross", "rsi_reversion": "RSI Reversion",
                  "donchian_breakout": "Donchian Breakout", "bb_squeeze": "BB Squeeze",
                  "macd_flip": "MACD Flip", "adaptive_ml": "Adaptive ML"}
        for model_id, model in self.model_monitors.items():
            if hasattr(model, "widths"):
                model.widths = []
            result = None
            previous = None
            for index, candle, base in valid:
                snap = dict(base)
                gap = float(snap.get("ema_fast", candle.c)) - float(
                    snap.get("ema_slow", candle.c))
                snap["regime"] = "bull" if gap > 0 else "bear"
                result = model.maybe_signal(index, candle.ts, snap, previous, candle.c)
                previous = snap
            votes.append({"id": model_id, "name": labels[model_id],
                          "vote": ("LONG" if result and result[0] > 0 else
                                   "SHORT" if result and result[0] < 0 else "NEUTRAL"),
                          "confidence_pct": round(float(result[1]) * 100, 1) if result else 0.0,
                          "reason": result[2] if result else "no active signal"})
        adaptive_result = self.model.predict(latest_index, latest_candle.ts,
                                             latest, previous_snapshot, latest_candle.c)
        votes.append({"id": "adaptive_ml", "name": labels["adaptive_ml"],
                      "vote": ("LONG" if adaptive_result and adaptive_result[0] > 0 else
                               "SHORT" if adaptive_result and adaptive_result[0] < 0 else "NEUTRAL"),
                      "confidence_pct": round(float(adaptive_result[1]) * 100, 1)
                          if adaptive_result else 0.0,
                      "reason": adaptive_result[2] if adaptive_result else "below model threshold"})
        regime = self.model._regime(latest)
        weights = self.model.weights.get(regime, [])
        ranked = sorted(enumerate(weights), key=lambda item: abs(float(item[1])), reverse=True)
        top_weights = [{"feature": self.model.FEATURE_NAMES[index],
                        "weight": round(float(weight), 5),
                        "impact": "LONG" if weight > 0 else "SHORT",
                        "magnitude": round(abs(float(weight)), 5)}
                       for index, weight in ranked[:5] if abs(float(weight)) > 1e-9]
        self.models_overview = {"bar_ts": latest_candle.ts, "regime": regime,
                                "timeframe": self.timeframe, "models": votes,
                                "top_weights": top_weights,
                                "weights_trained": bool(top_weights)}

    def _load_blocked_patterns(self):
        raw = self.storage.get_setting("pattern_filter", "{}")
        try:
            state = json.loads(raw or "{}")
        except (TypeError, json.JSONDecodeError):
            state = {}
        self.pattern_filter_enabled = bool(state.get("enabled", False))
        values = state.get("blocked_patterns", [])
        return {str(value) for value in values if isinstance(value, str)}

    def patterns_payload(self, refresh=False, csv_path=None):
        with self._state_lock:
            if refresh or self._pattern_cache is None:
                self._pattern_cache = self.pattern_miner.analyze(csv_path=csv_path)
            result = dict(self._pattern_cache)
            result["blocked_patterns"] = sorted(self._blocked_patterns)
            result["filter_enabled"] = self.pattern_filter_enabled
            return result

    def set_pattern_filter(self, enabled):
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be a JSON boolean")
        with self._state_lock:
            if enabled:
                analysis = self.patterns_payload(refresh=True)
                blocked = [row["key"] for row in analysis.get("traps", [])]
                if not blocked:
                    raise ValueError("no losing patterns with enough samples are available to block")
                self._blocked_patterns = set(blocked)
            else:
                self._blocked_patterns = set()
            self.pattern_filter_enabled = enabled
            state = {"enabled": enabled, "blocked_patterns": sorted(self._blocked_patterns)}
            self.storage.set_setting("pattern_filter", json.dumps(state, ensure_ascii=False))
            return {"enabled": enabled, "blocked_patterns": sorted(self._blocked_patterns)}

    def is_pattern_blocked(self, snapshot, market):
        return self.pattern_filter_enabled and pattern_bucket(snapshot, market) in self._blocked_patterns

    def set_auto_trade(self, enabled):
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be a JSON boolean")
        with self._state_lock:
            self.auto_trade = enabled
            return {"auto_trade": self.auto_trade,
                    "auto_trade_label": "ON" if self.auto_trade else "OFF"}

    @staticmethod
    def _validate_timeframe(timeframe):
        value = str(timeframe or "").strip().lower()
        if value not in SUPPORTED_TIMEFRAMES:
            raise ValueError("timeframe must be one of: " + ", ".join(SUPPORTED_TIMEFRAMES))
        return value

    def set_timeframe(self, timeframe):
        timeframe = self._validate_timeframe(timeframe)
        with self._state_lock:
            if any(row.get("status") == "OPEN" for row in self.positions.values()):
                raise ValueError("close open positions before switching timeframe")
            if timeframe == self.timeframe:
                return {"timeframe": self.timeframe}
            interval_ms = HyperliquidMarketSource._interval_ms(timeframe)
            self.timeframe = timeframe
            if hasattr(self.market_source, "timeframe"):
                self.market_source.timeframe = timeframe
            if hasattr(self.market_source, "interval_ms"):
                self.market_source.interval_ms = interval_ms
            self.storage.set_setting("timeframe", timeframe)
            self.stored_candle_ts = self.storage.known_candle_timestamps(
                self.symbol, timeframe)
            self.last_market, self.last_snapshot = {}, {}
            self.last_price = None
            self.connected = False
            self.last_error = "waiting for first closed " + timeframe + " candle"
            self.last_processed_ts = None
            self.last_managed_candle_ts = None
            self.timeframe_changed_at_ms = int(time.time() * 1000)
            self.model.pending.clear()
            return {"timeframe": self.timeframe}

    def set_symbol(self, symbol):
        symbol = str(symbol or "").strip().upper()
        coins = {"BTCUSDT": "BTC", "ETHUSDT": "ETH", "SOLUSDT": "SOL"}
        if symbol not in coins:
            raise ValueError("symbol must be BTCUSDT, ETHUSDT or SOLUSDT")
        with self._state_lock:
            if any(row.get("status") == "OPEN" for row in self.positions.values()):
                raise ValueError("close current open positions before switching symbol")
            self.symbol, self.coin = symbol, coins[symbol]
            if hasattr(self.market_source, "coin"):
                self.market_source.coin = self.coin
            self.stored_candle_ts = self.storage.known_candle_timestamps(symbol, self.timeframe)
            self.last_market, self.last_snapshot = {}, {}
            self.last_price = None
            self.connected = False
            self.last_error = "waiting for first tick on " + symbol
            self.last_processed_ts = None
            self.last_managed_candle_ts = None
            return {"symbol": self.symbol, "coin": self.coin}

    def close_all_positions(self):
        with self._state_lock:
            self._require_fresh_market()
            closed = []
            for position in list(self.positions.values()):
                if position.get("status") == "OPEN":
                    if position.get("mode") != "PAPER":
                        raise PermissionError("CLOSE ALL is unavailable for LIVE positions")
                    self._close_position(position, self.last_price, "MANUAL_CLOSE_ALL",
                                         int(time.time() * 1000))
                    closed.append(dict(position))
            return {"closed": closed, "count": len(closed)}

    def close_position(self, signal_id: str):
        with self._state_lock:
            position = self.positions.get(str(signal_id))
            if position is None or position.get("status") != "OPEN":
                raise KeyError("open position not found")
            if position.get("mode") != "PAPER":
                raise PermissionError("manual close is unavailable for LIVE positions")
            self._require_fresh_market()
            if self.last_price is None:
                raise RuntimeError("Market price is not available yet")
            self._close_position(position, self.last_price, "MANUAL_CLOSE",
                                 int(time.time() * 1000))
            return dict(position)

    def _forensics_payload(self, signal_id):
        record = self.storage.signal_by_id(signal_id)
        if record is None:
            return None
        for field, target in (("indicators_json", "indicators"),
                              ("orderbook_json", "orderbook"),
                              ("model_weights_json", "model_weights"),
                              ("details_json", "details")):
            try:
                record[target] = json.loads(record[field] or "{}")
            except (TypeError, json.JSONDecodeError):
                record[target] = {}
        context = self.storage.market_context_at(record["symbol"], record["ts"])
        if context:
            try:
                context["indicators"] = json.loads(context.get("indicators_json") or "{}")
            except (TypeError, json.JSONDecodeError):
                context["indicators"] = {}
            record["market_context"] = context
            record["regime"] = context.get("regime") or record["indicators"].get("regime")
            record["pattern"] = context.get("pattern")
        else:
            record["market_context"] = {}
            record["regime"] = record["indicators"].get("regime")
            record["pattern"] = None
        return record

    def signals_payload(self, limit=100):
        limit = max(1, min(1000, int(limit)))
        signal_rows = self.storage.recent_signals(limit)
        signals = [self._forensics_payload(row["signal_id"]) for row in signal_rows]
        positions = self.storage.open_positions()
        positions_all = self.storage.recent_positions(limit)
        trades = [row for row in positions_all if row["status"] != "OPEN"]
        for row in positions + trades:
            row["forensics"] = self._forensics_payload(row["signal_id"])
        return {"signals": signals, "positions": positions, "trades": trades,
                "feature_names": list(AdaptiveMlModel.FEATURE_NAMES),
                "timestamp": datetime.now(timezone.utc).isoformat()}

    def mark_feed_error(self, exc):
        self.connected = False
        self.last_error = str(exc)

    def status(self):
        self._refresh_daily_pnl()
        open_positions = list(self.positions.values())
        unrealized = sum(p.get("pnl_unrealized", 0.0) for p in open_positions
                         if p.get("status") == "OPEN")
        return {"timestamp": datetime.now(timezone.utc).isoformat(),
            "timestamp_ms": int(time.time() * 1000), "ticks": self.storage.count_market_ticks(),
            "feed_connected": self.connected, "feed_error": self.last_error,
            "feed_last_update_ms": self.last_market.get("captured_ts"),
            "funding_rate": self.last_market.get("funding"),
            "ob_imbalance_5": self.last_market.get("ob_imbalance_5"),
            "ob_imbalance_10": self.last_market.get("ob_imbalance_10", self.last_market.get("imbalance")),
            "auto_trade": self.auto_trade, "auto_trade_label": "ON" if self.auto_trade else "OFF",
            "symbol": self.symbol, "timeframe": self.timeframe, "price": self.last_price,
            "balance": round(self.balance, 8), "pnl_open": round(unrealized, 8),
            "pnl_realized_today": round(self.daily_realized, 8),
            "daily_loss_limit": self.daily_loss_limit,
            "live_trading_unlocked": bool(LIVE_TRADING_UNLOCKED and
                os.environ.get("SCALPLAB_LIVE_TRADING_UNLOCKED") == "1" and
                EnvironmentLiveAdapter.credentials_present()),
            "open_positions": len([p for p in open_positions if p.get("status") == "OPEN"]),
            "pattern_filter_enabled": self.pattern_filter_enabled,
            "blocked_pattern_count": len(self._blocked_patterns),
            "models_overview": json.loads(json.dumps(self.models_overview))}

    def chart_data(self, symbol=None, limit=300, timeframe=None):
        symbol = (symbol or self.symbol).upper()
        timeframe = self._validate_timeframe(timeframe or self.timeframe)
        limit = max(1, min(1000, int(limit)))
        rows = self.storage.recent_chart_market(symbol, limit, timeframe)
        candles = [{"ts": row["candle_ts"], "open": row["open"], "high": row["high"],
            "low": row["low"], "close": row["close"], "volume": row["volume"],
            "indicators": json.loads(row["indicators_json"] or "{}"),
            "regime": row["regime"], "imbalance": row["imbalance"],
            "funding": row["funding"], "oi_change": row["oi_change"]} for row in rows]
        if rows:
            range_start = int(rows[0]["candle_ts"])
            range_end = int(time.time() * 1000)
            raw_signals = self.storage.chart_signals(symbol, range_start, range_end)
            signals = []
            for row in raw_signals:
                signal = self._forensics_payload(row["signal_id"])
                details = signal.get("details", {}) if signal else {}
                if signal and details.get("timeframe", "1m") == timeframe:
                    signals.append(signal)
            trades = []
            for trade in self.storage.chart_closed_positions(symbol, range_start, range_end):
                try:
                    details = json.loads(trade.get("details_json") or "{}")
                except (TypeError, json.JSONDecodeError):
                    details = {}
                if details.get("timeframe", "1m") == timeframe:
                    trades.append(trade)
        else:
            signals, trades = [], []
        return {"symbol": symbol, "timeframe": timeframe, "candles": candles,
                "positions": [row for row in self.storage.open_positions()
                              if row["symbol"] == symbol],
                "trades": trades, "signals": signals}

    def run(self):
        while not self.stop_event.is_set():
            cycle = time.monotonic()
            try:
                candles, market = self.market_source.poll()
                self.process_market(candles, market)
            except Exception as exc:
                self.mark_feed_error(exc)
            status = self.status()
            self.last_heartbeat = status
            heartbeat = dict(status)
            heartbeat.update({
                "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "feed": "CONNECTED" if status["feed_connected"] else "DISCONNECTED",
                "error": ("| " + status["feed_error"][:100]
                          if status["feed_error"] else "")})
            print("\r[CommandCenter] {timestamp} | ticks={ticks} | feed={feed} | "
                  "AUTO_TRADE={auto_trade_label} | balance={balance:.2f} | "
                  "openPnL={pnl_open:+.2f} | positions={open_positions} {error}".format(
                      **heartbeat), end="", flush=True)
            self.stop_event.wait(max(0.0, self.interval - (time.monotonic() - cycle)))
        print("", flush=True)

    def start_http(self, host="127.0.0.1", port=DEFAULT_PORT):
        engine = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "ScalplabCommandCenter/1.0"
            @staticmethod
            def _is_local_host(value):
                host = urlparse("//" + (value or "")).hostname
                return host in ("localhost", "127.0.0.1", "::1")

            @classmethod
            def _is_local_origin(cls, value):
                if not value:
                    return True
                parsed = urlparse(value)
                return parsed.scheme in ("http", "https", "capacitor") and \
                    parsed.hostname in ("localhost", "127.0.0.1", "::1")

            def _send(self, status, body):
                raw = b"" if status == 204 else json.dumps(
                    body, ensure_ascii=False, default=str).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                origin = self.headers.get("Origin", "")
                if self._is_local_origin(origin) and origin:
                    self.send_header("Access-Control-Allow-Origin", origin)
                    self.send_header("Vary", "Origin")
                    self.send_header("Access-Control-Allow-Headers", "Content-Type")
                    self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.end_headers()
                if status != 204:
                    self.wfile.write(raw)

            def do_OPTIONS(self):
                if not self._is_local_host(self.headers.get("Host")) or not \
                        self._is_local_origin(self.headers.get("Origin", "")):
                    return self._send(403, {"error": "local origins only"})
                self._send(204, {})

            def do_GET(self):
                if not self._is_local_host(self.headers.get("Host")) or not \
                        self._is_local_origin(self.headers.get("Origin", "")):
                    return self._send(403, {"error": "local origins only"})
                parsed = urlparse(self.path)
                query = parse_qs(parsed.query)
                if parsed.path == "/api/status":
                    return self._send(200, engine.status())
                if parsed.path == "/api/chart_data":
                    try:
                        return self._send(200, engine.chart_data(
                            query.get("symbol", [engine.symbol])[0],
                            int(query.get("limit", [300])[0]),
                            query.get("timeframe", [engine.timeframe])[0]))
                    except (ValueError, TypeError) as exc:
                        return self._send(400, {"error": str(exc)})
                if parsed.path == "/api/signals":
                    try:
                        return self._send(200, engine.signals_payload(
                            max(1, min(1000, int(query.get("limit", [100])[0])))))
                    except (ValueError, TypeError, OverflowError) as exc:
                        return self._send(400, {"error": str(exc)})
                if parsed.path == "/api/patterns":
                    return self._send(200, engine.patterns_payload())
                return self._send(404, {"error": "not found"})

            def do_POST(self):
                if not self._is_local_host(self.headers.get("Host")) or not \
                        self._is_local_origin(self.headers.get("Origin", "")):
                    return self._send(403, {"ok": False, "error": "local origins only"})
                route = urlparse(self.path).path
                if route not in ("/api/manual_order", "/api/close_position", "/api/close_all",
                                 "/api/auto_trade", "/api/symbol", "/api/timeframe",
                                 "/api/patterns/run", "/api/patterns/filter"):
                    return self._send(404, {"error": "not found"})
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if length <= 0 or length > 16_384:
                        raise ValueError("JSON body must be 1..16384 bytes")
                    payload = json.loads(self.rfile.read(length).decode("utf-8"))
                    if route == "/api/manual_order":
                        result = engine.manual_order(payload)
                        return self._send(201, {"ok": True, "position": result})
                    if not isinstance(payload, dict):
                        raise ValueError("JSON body must be an object")
                    if route == "/api/close_position":
                        signal_id = payload.get("signal_id")
                        if not isinstance(signal_id, str) or not signal_id:
                            raise ValueError("signal_id is required")
                        result = engine.close_position(signal_id)
                        return self._send(200, {"ok": True, "position": result})
                    if route == "/api/close_all":
                        if payload:
                            raise ValueError("CLOSE ALL takes an empty JSON object")
                        return self._send(200, {"ok": True, **engine.close_all_positions()})
                    if route == "/api/patterns/run":
                        if set(payload) - {"csv_path"}:
                            raise ValueError("patterns/run accepts only optional csv_path")
                        csv_path = payload.get("csv_path")
                        if csv_path is not None and not isinstance(csv_path, str):
                            raise ValueError("csv_path must be a string")
                        return self._send(200, engine.patterns_payload(
                            refresh=True, csv_path=csv_path))
                    if route == "/api/patterns/filter":
                        if set(payload) != {"enabled"}:
                            raise ValueError("body must contain only enabled")
                        return self._send(200, {"ok": True,
                                                **engine.set_pattern_filter(payload["enabled"])})
                    if route == "/api/symbol":
                        if set(payload) != {"symbol"}:
                            raise ValueError("body must contain only symbol")
                        return self._send(200, {"ok": True, **engine.set_symbol(payload["symbol"])})
                    if route == "/api/timeframe":
                        if set(payload) != {"timeframe"}:
                            raise ValueError("body must contain only timeframe")
                        return self._send(200, {"ok": True,
                                                **engine.set_timeframe(payload["timeframe"])})
                    if set(payload) != {"enabled"}:
                        raise ValueError("body must contain only enabled")
                    result = engine.set_auto_trade(payload["enabled"])
                    return self._send(200, {"ok": True, **result})
                except PermissionError as exc:
                    return self._send(403, {"ok": False, "error": str(exc)})
                except KeyError as exc:
                    return self._send(404, {"ok": False, "error": str(exc)})
                except (ValueError, TypeError, OverflowError, json.JSONDecodeError, UnicodeDecodeError) as exc:
                    return self._send(400, {"ok": False, "error": str(exc)})
                except RuntimeError as exc:
                    return self._send(503, {"ok": False, "error": str(exc)})

            def log_message(self, fmt, *args):
                return

        server = ThreadingHTTPServer((host, int(port)), Handler)
        thread = threading.Thread(target=server.serve_forever,
                                  name="scalplab-api", daemon=True)
        thread.start()
        self.http_server = server
        self.http_thread = thread
        return server

    def shutdown(self):
        self.stop_event.set()
        server = getattr(self, "http_server", None)
        if server:
            server.shutdown()
            server.server_close()
        self.storage.close()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="scalplab live")
    parser.add_argument("--symbol", default="BTCUSDT")
    parser.add_argument("--coin", default="BTC")
    parser.add_argument("--timeframe", choices=SUPPORTED_TIMEFRAMES, default=None,
                        help="کندل بازار؛ پیش‌فرض از SQLite یا config.py (15m) خوانده می‌شود")
    parser.add_argument("--db", default=DEFAULT_DB_PATH)
    parser.add_argument("--host", default="127.0.0.1", help="bind locally by default")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--interval", type=float, default=2.0)
    parser.add_argument("--balance", type=float, default=1000.0)
    parser.add_argument("--auto-off", action="store_true")
    args = parser.parse_args(argv)
    engine = LiveTradingEngine(symbol=args.symbol, coin=args.coin,
        timeframe=args.timeframe, db_path=args.db, auto_trade=not args.auto_off,
        initial_balance=args.balance, interval=args.interval)
    try:
        server = engine.start_http(args.host, args.port)
        print(f"API listening at http://{args.host}:{server.server_port}/api/status")
        engine.run()
    except KeyboardInterrupt:
        pass
    finally:
        engine.shutdown()
    return 0
