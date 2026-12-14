"""Chronological warm-up plus delayed-label, online walk-forward OOS evaluation."""
from __future__ import annotations

import json
import os
from collections import defaultdict
from datetime import datetime, timezone
from typing import Dict, List, Optional

from .config import LabConfig
from .data import Candle, csv_candles, fetch_bybit
from .indicators import build_snapshot
from .models import AdaptiveMlModel, build_models
from .progress import ProgressHeartbeat
from .runner import _params
from .validation import metrics


class ManagedExecution:
    """One-position-per-model paper execution with causal OHLC stop management."""
    def __init__(self, horizon: int, fee_frac: float, candle_count: int):
        self.horizon = horizon
        self.fee_frac = fee_frac
        self.candle_count = candle_count
        self.positions: Dict[str, dict] = {}
        self.outcomes: Dict[str, List[dict]] = defaultdict(list)
        self.entries = 0

    def _close(self, model_id: str, index: int, price: float, reason: str) -> None:
        pos = self.positions.pop(model_id)
        gross = pos["direction"] * (price - pos["entry_price"]) / pos["entry_price"]
        net = gross - self.fee_frac
        self.outcomes[model_id].append({
            "model_id": model_id,
            "direction": pos["direction"],
            "regime": pos["regime"],
            "confidence": pos["confidence"],
            "horizon": self.horizon,
            "duration_bars": index - pos["entry_i"],
            "exit_reason": reason,
            "ret_gross_bps": round(gross * 10_000, 2),
            "ret_net_bps": round(net * 10_000, 2),
            "hit_gross": gross > 0,
            "hit_net": net > 0,
            "mae_bps": round(min(pos["mae_frac"], 0.0) * 10_000, 2),
            "mfe_bps": round(max(pos["mfe_frac"], 0.0) * 10_000, 2),
        })

    def _manage_existing(self, index: int, candle: Candle) -> None:
        for model_id, pos in list(self.positions.items()):
            if index <= pos["entry_i"]:
                continue
            direction = pos["direction"]
            entry = pos["entry_price"]
            atr_abs = pos["atr_abs"]
            high, low, open_price = candle.h, candle.l, candle.o

            favorable_price = high if direction > 0 else low
            adverse_price = low if direction > 0 else high
            favorable_frac = direction * (favorable_price - entry) / entry
            adverse_frac = direction * (adverse_price - entry) / entry
            pos["mfe_frac"] = max(pos["mfe_frac"], favorable_frac)
            pos["mae_frac"] = min(pos["mae_frac"], adverse_frac)

            # Stops already active at the start of this candle are evaluated
            # first. Stops activated from this candle's extremes take effect on
            # the next candle because OHLC bars cannot establish intrabar order.
            stop = pos["stop_price"]
            if direction > 0:
                stop_hit = low <= stop
                fill = min(open_price, stop) if open_price <= stop else stop
            else:
                stop_hit = high >= stop
                fill = max(open_price, stop) if open_price >= stop else stop
            if stop_hit:
                self._close(model_id, index, fill,
                            "trailing_stop" if pos["trailing_active"] else
                            "break_even" if pos["break_even_active"] else "initial_stop")
                continue

            if direction > 0:
                pos["best_price"] = max(pos["best_price"], high)
            else:
                pos["best_price"] = min(pos["best_price"], low)
            favorable_abs = direction * (pos["best_price"] - entry)

            if favorable_abs >= 1.0 * atr_abs:
                be_stop = entry * (1.0 + direction * self.fee_frac)
                pos["stop_price"] = (max(pos["stop_price"], be_stop) if direction > 0
                                     else min(pos["stop_price"], be_stop))
                pos["break_even_active"] = True

            if favorable_abs >= 1.5 * atr_abs:
                trail_stop = pos["best_price"] - direction * 0.8 * atr_abs
                pos["stop_price"] = (max(pos["stop_price"], trail_stop) if direction > 0
                                     else min(pos["stop_price"], trail_stop))
                pos["trailing_active"] = True

            if index - pos["entry_i"] >= self.horizon:
                self._close(model_id, index, candle.c, "time_exit")

    def process_bar(self, index: int, candle: Candle, regime: str,
                    signals: Dict[str, tuple], entry_ids: set) -> None:
        """Manage old trades, close reversals, then open eligible new entries."""
        self._manage_existing(index, candle)

        for model_id, pos in list(self.positions.items()):
            signal = signals.get(model_id)
            if signal and signal[0] == -pos["direction"]:
                self._close(model_id, index, candle.c, "reverse_signal")

        if index + self.horizon >= self.candle_count:
            return
        for model_id in entry_ids:
            if model_id in self.positions:
                continue
            direction, confidence, _reason, atr_abs = signals[model_id]
            entry = candle.c
            initial_stop = entry - direction * 1.5 * atr_abs
            self.positions[model_id] = {
                "direction": direction,
                "confidence": confidence,
                "regime": regime,
                "entry_i": index,
                "entry_price": entry,
                "atr_abs": atr_abs,
                "best_price": entry,
                "stop_price": initial_stop,
                "break_even_active": False,
                "trailing_active": False,
                "mae_frac": 0.0,
                "mfe_frac": 0.0,
            }
            self.entries += 1

    def close_remaining(self, index: int, candle: Candle) -> None:
        for model_id in list(self.positions):
            self._close(model_id, index, candle.c, "end_of_test")


def _iso(ts: int) -> str:
    return datetime.fromtimestamp(ts / 1000, timezone.utc).isoformat()


def run_oos(cfg: LabConfig, candles: Optional[List[Candle]] = None,
            train_ratio: float = 0.70, seed: Optional[int] = None) -> dict:
    """Use the first segment as warm-up, then score before each online update.

    The requested API/CSV candle list must already be chronological. Indicators
    are causal; the model starts fresh, learns triple-barrier labels after they
    mature, and keeps learning during holdout only after scoring each current bar.
    """
    if not 0.5 <= train_ratio < 1.0:
        raise ValueError("train_ratio باید در بازهٔ [0.5, 1) باشد")
    if candles is None:
        if cfg.data_mode == "bybit":
            candles = fetch_bybit(cfg, count=cfg.candles,
                                  output_path=cfg.csv_path or None)
        elif cfg.data_mode == "csv":
            candles = csv_candles(cfg)
        else:
            raise ValueError("OOS فقط از دیتای Bybit یا CSV استفاده می‌کند")
    candles = sorted(candles, key=lambda candle: candle.ts)
    if cfg.candles > 0 and len(candles) > cfg.candles:
        candles = candles[-cfg.candles:]
    if len(candles) < 100:
        raise ValueError(f"برای OOS حداقل 100 کندل لازم است؛ دریافت‌شده: {len(candles)}")

    n = len(candles)
    train_end = int(n * train_ratio)
    horizon = max(1, int(cfg.horizon))
    if train_end <= horizon or n - train_end <= horizon:
        raise ValueError("هر دو بخش train و test باید از افق پیش‌بینی بزرگ‌تر باشند")
    seed = seed if seed is not None else (cfg.seeds[0] if cfg.seeds else 42)
    params = _params(cfg)
    snapshots = build_snapshot(candles, params)
    from .regimes import attach_regimes
    attach_regimes(candles, snapshots, params)
    from .hyperliquid_feed import attach_if_available
    hl_feature_rows = attach_if_available(candles, snapshots, cfg)
    models = build_models(params, seed, load_ml_weights=False)
    ml_model = next(model for model in models if isinstance(model, AdaptiveMlModel))
    real_models = [model for model in models if model.id != "random_control"]
    control = next(model for model in models if model.id == "random_control")

    train_heartbeat = ProgressHeartbeat(every=250, seconds=5)
    source = f"{cfg.data_mode.upper()} train segment"
    # Warm and train only on the first, in-time segment.
    for i in range(train_end):
        snap = snapshots[i]
        train_heartbeat.update(i + 1, train_end, candles[i].c,
                               len(ml_model.updates), source)
        if snap is None:
            continue
        prev = snapshots[i - 1] if i else None
        for model in real_models:
            model.maybe_signal(i, candles[i].ts, snap, prev, candles[i].c)
        control.maybe_signal(i, candles[i].ts, snap, prev, candles[i].c)
    train_heartbeat.update(train_end, train_end, candles[train_end - 1].c,
                           len(ml_model.updates), source, force=True)

    os.makedirs(os.path.dirname(os.path.abspath(cfg.ml_weights_path)), exist_ok=True)
    saved_path = ml_model.save_weights(cfg.ml_weights_path)
    test_start_weights = {regime: tuple(values)
                          for regime, values in ml_model.weights.items()}
    updates_before_test = len(ml_model.updates)
    print(f"Training finished: {len(ml_model.updates)} matured ML labels; "
          f"weights saved to {saved_path}", flush=True)

    fee_frac = 2 * cfg.fee_bps / 10_000
    last_fire = defaultdict(lambda: -10**9)
    execution = ManagedExecution(horizon=horizon, fee_frac=fee_frac,
                                 candle_count=n)
    test_signal_count = 0
    test_heartbeat = ProgressHeartbeat(every=250, seconds=5)

    for i in range(train_end, n):
        candle = candles[i]
        snap = snapshots[i]
        test_heartbeat.update(i - train_end + 1, n - train_end,
                              candle.c, execution.entries,
                              f"{cfg.data_mode.upper()} managed online test")
        # Stops, trailing, break-even and time exits do not require indicators.
        if snap is None:
            execution._manage_existing(i, candle)
            continue
        prev = snapshots[i - 1] if i else None
        votes = []
        signals: Dict[str, tuple] = {}
        for model in real_models:
            if isinstance(model, AdaptiveMlModel):
                result = model.predict(i, candle.ts, snap, prev, candle.c)
            else:
                result = model.maybe_signal(i, candle.ts, snap, prev, candle.c)
            if result:
                direction, confidence, reason = result
                votes.append((model.id, model.family, direction, confidence, reason))
                signals[model.id] = (direction, confidence, reason, snap.get("atr_abs", 0.0))

        positive = [vote for vote in votes if vote[2] == 1]
        negative = [vote for vote in votes if vote[2] == -1]
        for k in range(cfg.agree_min, len(real_models) + 1):
            direction, confidence = 0, 0.0
            if len(positive) >= k and len(positive) > len(negative):
                direction = 1
                confidence = sum(v[3] for v in positive) / len(positive)
            elif len(negative) >= k and len(negative) > len(positive):
                direction = -1
                confidence = sum(v[3] for v in negative) / len(negative)
            if direction:
                method_id = f"consensus_k{k}"
                signals[method_id] = (direction, confidence, "agreement",
                                      snap.get("atr_abs", 0.0))

        control_result = control.maybe_signal(i, candle.ts, snap, prev, candle.c)
        if control_result:
            signals[control.id] = (*control_result, snap.get("atr_abs", 0.0))

        entries = set()
        for model_id, signal in signals.items():
            # Reverse exits react to any valid opposite signal; cooldown gates
            # new entries only.
            if i - last_fire[model_id] >= cfg.cooldown:
                last_fire[model_id] = i
                entries.add(model_id)
                test_signal_count += 1

        execution.process_bar(i, candle, snap.get("regime", "range"),
                              signals, entries)
        # Current signal uses the weights before this candle resolves outcomes.
        ml_model.observe(i, snap, candle.c)

    execution.close_remaining(n - 1, candles[-1])
    outcomes = execution.outcomes
    test_heartbeat.update(n - train_end, n - train_end, candles[-1].c,
                          execution.entries,
                          f"{cfg.data_mode.upper()} managed online test", force=True)
    updates_during_test = [update for update in ml_model.updates
                           if update["outcome_i"] >= train_end]
    weights_changed_during_test = (
        {regime: tuple(values) for regime, values in ml_model.weights.items()}
        != test_start_weights)
    if not updates_during_test or not weights_changed_during_test:
        raise AssertionError("Adaptive ML failed to update online during the test segment")
    if any(update["outcome_i"] <= update["source_i"] for update in ml_model.updates):
        raise AssertionError("Adaptive ML used a barrier outcome before the entry candle")
    saved_path = ml_model.save_weights(cfg.ml_weights_path)

    test_metrics = {model_id: metrics(rows) for model_id, rows in outcomes.items()}
    by_regime: Dict[str, Dict[str, List[dict]]] = defaultdict(lambda: defaultdict(list))
    for model_id, rows in outcomes.items():
        for row in rows:
            by_regime[row.get("regime", "range")][model_id].append(row)
    test_metrics_by_regime = {
        regime: {model_id: metrics(by_regime[regime].get(model_id, []))
                 for model_id in test_metrics}
        for regime in ml_model.REGIMES}
    exit_reasons = {
        model_id: {reason: sum(trade["exit_reason"] == reason for trade in rows)
                   for reason in sorted({trade["exit_reason"] for trade in rows})}
        for model_id, rows in outcomes.items()}
    report = {
        "run_id": cfg.run_id,
        "symbol": cfg.symbol,
        "timeframe": cfg.timeframe,
        "source": cfg.data_mode,
        "hyperliquid_features_csv": cfg.hl_features_csv or None,
        "hyperliquid_snapshots_matched": hl_feature_rows,
        "candles_total": n,
        "train_ratio": train_ratio,
        "train_candles": train_end,
        "test_candles": n - train_end,
        "test_regime_candles": {
            regime: sum(1 for snap in snapshots[train_end:]
                       if snap and snap.get("regime") == regime)
            for regime in ml_model.REGIMES},
        "train_start_utc": _iso(candles[0].ts),
        "train_end_utc": _iso(candles[train_end - 1].ts),
        "test_start_utc": _iso(candles[train_end].ts),
        "test_end_utc": _iso(candles[-1].ts),
        "horizon": horizon,
        "execution": {
            "initial_stop_atr": 1.5,
            "break_even_trigger_atr": 1.0,
            "break_even_fee_bps": fee_frac * 10_000,
            "trailing_trigger_atr": 1.5,
            "trailing_distance_atr": 0.8,
            "max_holding_bars": horizon,
            "same_bar_new_stop_policy": "newly activated stops apply from next candle",
        },
        "round_trip_fee_bps": cfg.fee_bps * 2,
        "test_signals": test_signal_count,
        "test_entries": execution.entries,
        "test_trades_closed": sum(len(rows) for rows in outcomes.values()),
        "test_metrics": test_metrics,
        "test_metrics_by_regime": test_metrics_by_regime,
        "exit_reasons_by_model": exit_reasons,
        "ml_training_updates": len(ml_model.updates),
        "ml_training_updates_before_test": updates_before_test,
        "ml_training_updates_during_test": len(updates_during_test),
        "ml_training_updates_by_regime": {
            regime: sum(update["regime"] == regime for update in ml_model.updates)
            for regime in ml_model.REGIMES},
        "ml_test_updates_by_regime": {
            regime: sum(update["regime"] == regime for update in updates_during_test)
            for regime in ml_model.REGIMES},
        "ml_weights_path": saved_path,
        "ml_weights": {
            regime: dict(zip(ml_model.FEATURE_NAMES, values))
            for regime, values in ml_model.weights.items()},
        "ml_weights_frozen_during_test": False,
        "ml_weights_updated_during_test": weights_changed_during_test,
    }
    os.makedirs(cfg.out_dir, exist_ok=True)
    report_path = os.path.join(cfg.out_dir, f"oos_{cfg.run_id}.json")
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    report["report_path"] = report_path
    return report
