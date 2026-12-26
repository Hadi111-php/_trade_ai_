"""Brain_V2: reversal-capture state machine on Hyperliquid wall events.

Brain_V1 (``core.flow_brain.FlowBrain``) keeps trading its own signals and is
never touched here. Brain_V2 is a second, fully independent brain that turns
SPOOF_TRAP wall removals into timed reversal candidates and only emits an
entry decision at REVERSAL_CONFIRMED, per the six-state machine::

    IDLE -> SUSPICION -> ARMED -> REVERSAL_CONFIRMED
              |           |----> CANCELLED
              |           `----> EXPIRED
              `---------------> CANCELLED / EXPIRED

Measurable SUSPICION -> ARMED criteria (Hyperliquid data only; at least
``v2_armed_min_criteria`` of the *available* criteria must pass):

1. trades-flow rotation - signed aggressor flow from an optional
   ``flow_provider`` (the Hyperliquid ``trades`` channel is not collected by
   the stream yet, so this criterion reports "unavailable" until a provider is
   wired; with it unavailable the remaining criteria must all pass).
2. imbalance slope - ``imbalance_5`` slope over ``v2_imbalance_slope_ticks``
   ticks moving against the spoofed side.
3. OI reaction - ``oi_change_1m`` building while price holds near the level,
   or OI unwinding with price already moving in the candidate direction.

Whale/sub-wallet tracking integrates at two points through ``whale_provider``:

* ARMED trigger - a tracked whale flowing with the candidate side satisfies
  the flow criterion on its own.
* REVERSAL_CONFIRMED filter - a tracked whale flowing against the candidate
  vetoes the entry (transition to CANCELLED).

Both providers are optional callables ``(symbol, now) -> float | None`` and
may return ``None`` to report "no data". Every threshold lives in SQLite
settings (``v2_*`` keys in ``core.settings.DEFAULT_SETTINGS``) so the desk can
retune from the dashboard without code edits. Data source: Hyperliquid only.
"""

from __future__ import annotations

import time
from collections import deque
from typing import Any, Callable

FLOW_PROVIDER = Callable[[str, float], float | None]

REVERSAL_STATES = ("IDLE", "SUSPICION", "ARMED", "REVERSAL_CONFIRMED", "CANCELLED", "EXPIRED")


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return result if result == result and result not in (float("inf"), float("-inf")) else default


class BrainV2:
    """Per-symbol reversal FSM emitting independent entry predictions."""

    def __init__(
        self,
        db: Any,
        flow_provider: FLOW_PROVIDER | None = None,
        whale_provider: FLOW_PROVIDER | None = None,
        sweep_provider: Callable[[str, float], dict[str, Any] | None] | None = None,
    ) -> None:
        self.db = db
        self.flow_provider = flow_provider
        self.whale_provider = whale_provider
        self.sweep_provider = sweep_provider
        self._states: dict[str, dict[str, Any]] = {}
        self._handled_event_ts: dict[str, float] = {}
        self._state_changes: list[dict[str, Any]] = []

    # ------------------------------------------------------------------ utils

    def _setting(self, key: str, default: float) -> float:
        try:
            return _safe_float(self.db.get_setting(key, default), default)
        except Exception:
            return default

    def _new_state(self, now: float) -> dict[str, Any]:
        return {
            "state": "IDLE",
            "since": now,
            "candidate_side": None,
            "spoof_side": None,
            "level": None,
            "event_ts": None,
            "lifetime": None,
            "notional": None,
            "armed_ts": None,
            "criteria": {"flow": None, "slope": None, "oi": None},
            "confirm_ticks": 0,
            "imb": deque(maxlen=12),
        }

    def _transition(
        self,
        symbol: str,
        st: dict[str, Any],
        to_state: str,
        ts: float,
        reason: str,
        extra: dict[str, Any] | None = None,
    ) -> None:
        change = {
            "symbol": symbol,
            "from_state": st["state"],
            "to_state": to_state,
            "ts": ts,
            "reason": reason,
            "candidate_side": st.get("candidate_side"),
            "spoof_side": st.get("spoof_side"),
            "level": st.get("level"),
            "event_ts": st.get("event_ts"),
            "criteria": dict(st.get("criteria") or {}),
        }
        if extra:
            change.update(extra)
        self._state_changes.append(change)
        st["state"] = to_state
        st["since"] = ts
        if to_state == "ARMED":
            st["armed_ts"] = ts
            st["confirm_ticks"] = 0

    def drain_state_changes(self) -> list[dict[str, Any]]:
        changes, self._state_changes = self._state_changes, []
        return changes

    def arena_state(self) -> dict[str, Any]:
        """Compact per-symbol FSM snapshot for the dashboard/API."""
        result: dict[str, Any] = {}
        for symbol, st in self._states.items():
            result[symbol] = {
                "state": st["state"],
                "since": st["since"],
                "candidate_side": st["candidate_side"],
                "spoof_side": st["spoof_side"],
                "level": st["level"],
                "event_ts": st["event_ts"],
                "armed_ts": st["armed_ts"],
                "criteria": dict(st["criteria"] or {}),
            }
        return result

    # ------------------------------------------------------------- inspection

    @staticmethod
    def _spread_of(snapshot: dict[str, Any], level: float) -> float:
        spread = _safe_float(snapshot.get("spread"), 0.0)
        if spread > 0:
            return spread
        best_bid = _safe_float(snapshot.get("best_bid"), 0.0)
        best_ask = _safe_float(snapshot.get("best_ask"), 0.0)
        if best_bid > 0 and best_ask > best_bid:
            return best_ask - best_bid
        return max(level * 0.0005, 1e-9)

    @staticmethod
    def _mid_of(snapshot: dict[str, Any]) -> float:
        mid = _safe_float(snapshot.get("mid"), 0.0)
        if mid > 0:
            return mid
        return _safe_float(snapshot.get("mark_price"), 0.0)

    def _provider_value(self, provider: FLOW_PROVIDER | None, symbol: str, now: float) -> float | None:
        if provider is None:
            return None
        try:
            value = provider(symbol, now)
        except Exception:
            return None
        if value is None:
            return None
        value = _safe_float(value, float("nan"))
        if value != value:  # NaN
            return None
        return max(-1.0, min(1.0, value))

    # --------------------------------------------------------------- triggers

    def _scan_triggers(self, symbol: str, st: dict[str, Any], snapshot: dict[str, Any], ts: float) -> bool:
        max_lifetime = self._setting("v2_spoof_max_lifetime_sec", 6.0)
        min_notional = self._setting("v2_min_wall_notional", 50_000.0)
        last_handled = self._handled_event_ts.get(symbol, float("-inf"))
        best: dict[str, Any] | None = None
        for event in snapshot.get("wall_events") or []:
            if not isinstance(event, dict) or str(event.get("status", "")).upper() != "SPOOF_TRAP":
                continue
            event_ts = _safe_float(event.get("event_ts"), ts)
            if event_ts <= last_handled:
                continue  # re-reported window copy; already handled
            lifetime = _safe_float(event.get("lifetime_seconds"), 0.0)
            if max_lifetime > 0 and lifetime > max_lifetime:
                continue
            notional = _safe_float(event.get("notional"), 0.0)
            if notional <= 0:
                notional = _safe_float(event.get("price"), 0.0) * _safe_float(event.get("size"), 0.0)
            if min_notional > 0 and notional < min_notional:
                continue
            if best is None or event_ts > _safe_float(best.get("event_ts"), 0.0):
                best = event
        if best is None:
            return False
        event_ts = _safe_float(best.get("event_ts"), ts)
        self._handled_event_ts[symbol] = max(last_handled, event_ts)
        spoof_side = str(best.get("side", "")).upper()
        if spoof_side not in ("BID", "ASK"):
            return False
        st["candidate_side"] = "SHORT" if spoof_side == "BID" else "LONG"
        st["spoof_side"] = spoof_side
        st["level"] = _safe_float(best.get("price"), 0.0)
        st["event_ts"] = event_ts
        st["lifetime"] = _safe_float(best.get("lifetime_seconds"), 0.0)
        st["notional"] = _safe_float(best.get("notional"), 0.0)
        st["criteria"] = {"flow": None, "slope": None, "oi": None}
        st["confirm_ticks"] = 0
        self._transition(symbol, st, "SUSPICION", ts, f"SPOOF_TRAP_{spoof_side}")
        return True

    def _wall_reappeared(self, st: dict[str, Any], snapshot: dict[str, Any]) -> bool:
        level = _safe_float(st.get("level"), 0.0)
        spoof_side = str(st.get("spoof_side") or "")
        if level <= 0 or not spoof_side:
            return False
        tolerance = self._spread_of(snapshot, level)
        for wall in snapshot.get("walls") or []:
            if not isinstance(wall, dict):
                continue
            if str(wall.get("side", "")).upper() != spoof_side:
                continue
            if abs(_safe_float(wall.get("price")) - level) <= tolerance:
                return True
        return False

    # ------------------------------------------------------------- ARMED gate

    def _armed_criteria(self, st: dict[str, Any], snapshot: dict[str, Any], ts: float) -> tuple[int, int]:
        """Evaluate the three measurable ARMED criteria; returns (ok, available)."""
        side = str(st.get("candidate_side") or "")
        level = _safe_float(st.get("level"), 0.0)
        criteria = st.setdefault("criteria", {"flow": None, "slope": None, "oi": None})
        ok = 0
        available = 0

        # 1) trades-flow rotation (optional provider) + whale confirmation
        flow = self._provider_value(self.flow_provider, str(snapshot.get("symbol", "")).upper(), ts)
        whale = self._provider_value(self.whale_provider, str(snapshot.get("symbol", "")).upper(), ts)
        flow_min = self._setting("v2_flow_delta_min", 0.35)
        whale_min = self._setting("v2_whale_flow_min", 0.5)
        if flow is not None or whale is not None:
            available += 1
            flow_ok = False
            if side == "SHORT":
                flow_ok = (flow is not None and flow >= flow_min) or (whale is not None and whale >= whale_min)
            elif side == "LONG":
                flow_ok = (flow is not None and flow <= -flow_min) or (whale is not None and whale <= -whale_min)
            criteria["flow"] = flow_ok
            if flow_ok:
                ok += 1

        # 2) imbalance slope against the spoofed side
        slope_min = self._setting("v2_imbalance_slope_min", 0.08)
        slope_ticks = int(self._setting("v2_imbalance_slope_ticks", 3))
        history = list(st.get("imb") or [])
        if len(history) >= max(2, slope_ticks):
            recent = history[-max(2, slope_ticks):]
            span = max(1, len(recent) - 1)
            slope = (_safe_float(recent[-1][1]) - _safe_float(recent[0][1])) / span
            slope_ok = (slope <= -slope_min) if side == "SHORT" else (slope >= slope_min) if side == "LONG" else False
            available += 1
            criteria["slope"] = slope_ok
            if slope_ok:
                ok += 1
        else:
            criteria["slope"] = None

        # 3) OI reaction: quiet position building, or unwinding with price moving
        oi = snapshot.get("oi_change_1m")
        if oi is not None:
            available += 1
            oi_value = _safe_float(oi, 0.0)
            oi_min = self._setting("v2_oi_abs_pct_min", 0.10)
            still = self._setting("v2_oi_price_still_pct", 0.05)
            price_change = _safe_float(snapshot.get("price_change_1m_pct"), 0.0)
            building = oi_value >= oi_min and abs(price_change) <= still
            if side == "SHORT":
                unwinding = oi_value <= -oi_min and price_change <= -still
            else:
                unwinding = oi_value <= -oi_min and price_change >= still
            oi_ok = building or unwinding
            criteria["oi"] = oi_ok
            if oi_ok:
                ok += 1
        else:
            criteria["oi"] = None

        return ok, available

    # ----------------------------------------------------------- entry output

    def _build_prediction(
        self,
        symbol: str,
        st: dict[str, Any],
        snapshot: dict[str, Any],
        ts: float,
        satisfied: int,
        confirm_type: str,
    ) -> dict[str, Any]:
        side = str(st["candidate_side"])
        level = _safe_float(st.get("level"), 0.0)
        entry = self._mid_of(snapshot)
        spread = self._spread_of(snapshot, level)
        sl_mult = self._setting("v2_sl_spread_mult", 2.0)
        rr = self._setting("v2_rr_ratio", 1.5)
        if side == "LONG":
            sl_price = level - sl_mult * spread
            risk = entry - sl_price
            tp_price = entry + rr * risk
        else:
            sl_price = level + sl_mult * spread
            risk = sl_price - entry
            tp_price = entry - rr * risk

        conf = min(0.95, 0.55 + 0.10 * satisfied + (0.05 if confirm_type == "BREAK" else 0.0))
        prob_up = 0.5 + conf / 2.0 if side == "LONG" else 0.5 - conf / 2.0
        min_conf = self._setting("v2_min_confidence_pct", 65.0)

        block_reason = None
        level_invalid_detail: dict[str, Any] | None = None
        invalid_checks = [
            name for name, bad in (
                ("risk<=0", risk <= 0),
                ("entry<=0", entry <= 0),
                ("sl_price<=0", sl_price <= 0),
                ("tp_price<=0", tp_price <= 0),
            ) if bad
        ]
        if invalid_checks:
            block_reason = "V2_LEVEL_INVALID"
            level_invalid_detail = {
                "conditions": invalid_checks,
                "entry": entry,
                "level": level,
                "spread": spread,
                "sl_price": sl_price,
                "tp_price": tp_price,
                "risk": risk,
                "side": side,
                "confirm_type": confirm_type,
            }
        elif conf * 100.0 < min_conf:
            block_reason = "V2_INSUFFICIENT_CONFIDENCE"

        # پروتکل چشم سایه نهنگ: وسط شکست اولیه وارد نشو؛ پس از Reclaim با اهرم کنترل‌شده
        sweep_info: dict[str, Any] = {}
        if self.sweep_provider is not None:
            try:
                raw_sweep = self.sweep_provider(symbol, ts)
                if isinstance(raw_sweep, dict):
                    sweep_info = dict(raw_sweep)
            except Exception:
                sweep_info = {}
        sweep_status = str(sweep_info.get("status") or "IDLE").upper()
        if block_reason is None and sweep_status == "SWEEPING":
            block_reason = "WHALE_SWEEP_WAIT_RECLAIM"
        rec_lev = 3.0 if sweep_status == "RECLAIM_CONFIRMED" else None

        spoof_side = str(st.get("spoof_side") or "?")
        pattern_key = f"V2_{spoof_side}PULL_{confirm_type}"
        prediction: dict[str, Any] = {
            "prob_up": prob_up,
            "raw_prob_up": prob_up,
            "score": prob_up - 0.5,
            "confidence": max(prob_up, 1.0 - prob_up),
            "min_signal_confidence_pct": min_conf,
            "side": side,
            "pattern_key": pattern_key,
            "features": {
                "v2_confidence": conf,
                "v2_criteria": float(satisfied),
                "v2_lifetime": _safe_float(st.get("lifetime"), 0.0),
                "v2_spoof_notional": _safe_float(st.get("notional"), 0.0),
            },
            "risk_flags": list(snapshot.get("risk_flags") or []),
            "entry_blocked": block_reason is not None,
            "block_reason": block_reason,
            "trained_samples": 0,
            "horizon_seconds": 0.0,
            "sl_price": sl_price,
            "tp_price": tp_price,
            "whale_attack": sweep_status in ("SWEEPING", "RECLAIM_CONFIRMED"),
            "recommended_leverage": rec_lev,
            "v2": {
                "state": "REVERSAL_CONFIRMED",
                "confirm_type": confirm_type,
                "spoof_side": spoof_side,
                "level": level,
                "event_ts": st.get("event_ts"),
                "lifetime_seconds": st.get("lifetime"),
                **({"level_invalid_detail": level_invalid_detail} if level_invalid_detail else {}),
                "armed_ts": st.get("armed_ts"),
                "criteria": dict(st.get("criteria") or {}),
                "sweep_status": sweep_status,
            },
        }
        return prediction

    # ------------------------------------------------------------------- tick

    def process_tick(self, snapshot: dict[str, Any]) -> dict[str, Any] | None:
        """Advance the FSM; return an entry prediction only at REVERSAL_CONFIRMED."""
        symbol = str(snapshot.get("symbol", "")).upper()
        if not symbol:
            return None
        ts = _safe_float(snapshot.get("ts"), time.time())
        if ts <= 0:
            ts = time.time()
        st = self._states.setdefault(symbol, self._new_state(ts))

        mid = self._mid_of(snapshot)
        if mid > 0:
            st["imb"].append((ts, _safe_float(snapshot.get("imbalance_5"), 0.0)))

        # Terminal states rest for one tick, then return to IDLE.
        if st["state"] in ("REVERSAL_CONFIRMED", "CANCELLED", "EXPIRED"):
            self._transition(symbol, st, "IDLE", ts, f"RESET_FROM_{st['state']}")
            st["candidate_side"] = None
            st["armed_ts"] = None

        prediction: dict[str, Any] | None = None

        if st["state"] == "IDLE":
            self._scan_triggers(symbol, st, snapshot, ts)

        elif st["state"] == "SUSPICION":
            if self._wall_reappeared(st, snapshot):
                self._transition(symbol, st, "CANCELLED", ts, "WALL_REAPPEARED")
            elif ts - _safe_float(st.get("since"), ts) > self._setting("v2_armed_window_sec", 15.0):
                self._transition(symbol, st, "EXPIRED", ts, "ARMED_WINDOW_ELAPSED")
            else:
                satisfied, available = self._armed_criteria(st, snapshot, ts)
                min_needed = int(self._setting("v2_armed_min_criteria", 2.0))
                if available < min_needed:
                    missing = [k for k, v in (st.get("criteria") or {}).items() if v is None]
                    self._transition(
                        symbol, st, "IDLE", ts, "INSUFFICIENT_DATA",
                        extra={"available": available, "missing_criteria": missing},
                    )
                    st["candidate_side"] = None
                    st["armed_ts"] = None
                elif satisfied >= min_needed:
                    self._transition(symbol, st, "ARMED", ts, f"CRITERIA_{satisfied}")

        elif st["state"] == "ARMED":
            whale = self._provider_value(self.whale_provider, symbol, ts)
            side = str(st.get("candidate_side") or "")
            whale_min = self._setting("v2_whale_flow_min", 0.5)
            whale_veto = (
                (side == "SHORT" and whale is not None and whale <= -whale_min)
                or (side == "LONG" and whale is not None and whale >= whale_min)
            )
            if whale_veto:
                self._transition(symbol, st, "CANCELLED", ts, "WHALE_VETO")
            elif self._wall_reappeared(st, snapshot):
                self._transition(symbol, st, "CANCELLED", ts, "WALL_REAPPEARED")
            elif ts - _safe_float(st.get("armed_ts"), ts) > self._setting("v2_confirm_window_sec", 15.0):
                self._transition(symbol, st, "EXPIRED", ts, "CONFIRM_WINDOW_ELAPSED")
            else:
                level = _safe_float(st.get("level"), 0.0)
                spread = self._spread_of(snapshot, level)
                mult = self._setting("v2_confirm_break_spread_mult", 1.0)
                broke = False
                if mid > 0 and level > 0:
                    if side == "SHORT" and mid <= level - mult * spread:
                        broke = True
                    elif side == "LONG" and mid >= level + mult * spread:
                        broke = True
                st["confirm_ticks"] = int(st.get("confirm_ticks", 0)) + (1 if broke else 0)
                flow_continues = bool((st.get("criteria") or {}).get("flow"))
                confirm_type = None
                if flow_continues:
                    confirm_type = "FLOW"
                elif st["confirm_ticks"] >= int(self._setting("v2_confirm_break_ticks", 2.0)):
                    confirm_type = "BREAK"
                if confirm_type:
                    satisfied = sum(1 for value in (st.get("criteria") or {}).values() if value)
                    self._transition(symbol, st, "REVERSAL_CONFIRMED", ts, f"CONFIRM_{confirm_type}")
                    st["candidate_side"] = side
                    prediction = self._build_prediction(symbol, st, snapshot, ts, satisfied, confirm_type)

        return prediction
