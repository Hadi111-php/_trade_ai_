"""Regime Weight Vault — Phase 12.

Preserves an independent weight & pattern-stat snapshot per market regime so
switching from e.g. TREND_UP -> TREND_DOWN -> TREND_UP never overwrites or
corrupts what a brain already learned in the previous regime.

Covers ALL brains and ALL patterns (non-destructive, versioned snapshots):
  - b3_pattern_weights : Brain 3 per-pattern weights & stats
  - brain_c_weights    : Brain_C 7-criterion confirmation weights
  - v1_flow_weights    : FlowBrain (V1) live weights, bias & update_count
  - pattern_stats      : system-wide per-pattern performance stats

Safety guarantees:
  - UNKNOWN regime never saves over or replaces an active regime profile.
  - Hysteresis (confirm_n consecutive readings, default 3) prevents flapping.
  - Versioned snapshots are append-only in regime_weight_snapshots; nothing is deleted.
  - In LIVE mode (or when regime_vault_enabled=False), the vault operates in
    SHADOW mode only (snapshots current state without mutating live weights).
  - Does NOT modify brainc_market_regimes classifier thresholds or any LIVE gate.
  - Does NOT add new features to V1 or manually tune V1 weights.
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any, Callable

from .settings import DEFAULT_SETTINGS

VALID_REGIMES = frozenset({
    "TREND_UP",
    "TREND_DOWN",
    "RANGE",
    "HIGH_VOLATILITY",
    "TRANSITION",
})

BRAIN_C_WEIGHT_MAP = {
    "price_move": "brain_c_w_price_move",
    "volume_confirm": "brain_c_w_volume",
    "imbalance_align": "brain_c_w_imbalance",
    "mark_mid_consistency": "brain_c_w_mark_mid",
    "basis_behavior": "brain_c_w_basis",
    "funding_compatible": "brain_c_w_funding",
    "oi_compatible": "brain_c_w_oi",
}

SCOPE_B3 = "b3_pattern_weights"
SCOPE_BRAIN_C = "brain_c_weights"
SCOPE_V1 = "v1_flow_weights"
SCOPE_PATTERNS = "pattern_stats"
ALL_SCOPES = (SCOPE_B3, SCOPE_BRAIN_C, SCOPE_V1, SCOPE_PATTERNS)


def normalize_vault_regime(raw: str | None) -> str:
    val = str(raw or "").strip().upper()
    if val in VALID_REGIMES:
        return val
    return "UNKNOWN"


class RegimeWeightVault:
    """Thread-safe regime-scoped weight vault with hysteresis and versioned history."""

    def __init__(
        self,
        db: Any,
        *,
        flow_brain: Any | None = None,
        apply_brain_c_fn: Callable[[dict[str, float], str], None] | None = None,
        is_live_fn: Callable[[], bool] | None = None,
        now_fn: Callable[[], float] | None = None,
    ) -> None:
        self.db = db
        self.flow_brain = flow_brain
        self.apply_brain_c_fn = apply_brain_c_fn
        self.is_live_fn = is_live_fn or (lambda: False)
        self._now = now_fn or time.time
        self._lock = threading.RLock()

        saved_active = normalize_vault_regime(self.db.get_setting("regime_vault_active_regime", "UNKNOWN"))
        self._active_regime: str = saved_active
        self._pending_regime: str | None = None
        self._pending_count: int = 0
        self._last_switch: dict[str, Any] | None = None

    # ---- settings helpers ----

    def is_enabled(self) -> bool:
        val = self.db.get_setting("regime_vault_enabled", 1)
        if isinstance(val, str):
            return val.strip().lower() not in ("0", "false", "no", "off", "")
        return bool(val)

    def confirm_n(self) -> int:
        try:
            n = int(self.db.get_setting("regime_vault_confirm_n", 3) or 3)
        except (TypeError, ValueError):
            n = 3
        return max(1, min(20, n))

    def _is_shadow_only(self) -> bool:
        return bool(self.is_live_fn()) or not self.is_enabled()

    # ---- capture / apply snapshots across all 4 scopes ----

    def capture_scope(self, scope: str) -> tuple[dict[str, Any], int]:
        if scope == SCOPE_B3:
            rows = self.db.b3_get_all_pattern_weights()
            payload = {
                str(r["pattern_id"]): {
                    "schema_version": str(r.get("schema_version") or "1.0"),
                    "weight": float(r.get("weight") or 1.0),
                    "n_trades": int(r.get("n_trades") or 0),
                    "n_wins": int(r.get("n_wins") or 0),
                    "net_pnl": float(r.get("net_pnl") or 0.0),
                }
                for r in rows
            }
            sample_n = sum(v["n_trades"] for v in payload.values())
            return payload, sample_n

        if scope == SCOPE_BRAIN_C:
            payload = {}
            for name, key in BRAIN_C_WEIGHT_MAP.items():
                raw = self.db.get_setting(key)
                val = float(raw if raw is not None else DEFAULT_SETTINGS.get(key, 0.0))
                payload[name] = round(val, 6)
            return payload, len(payload)

        if scope == SCOPE_V1:
            fb = self.flow_brain
            if fb is not None:
                weights = {k: float(v) for k, v in (getattr(fb, "weights", {}) or {}).items()}
                payload = {
                    "weights_key": str(getattr(fb, "weights_key", "flow_brain_weights")),
                    "weights": weights,
                    "bias": float(getattr(fb, "bias", 0.0) or 0.0),
                    "updates": int(getattr(fb, "update_count", 0) or 0),
                }
                return payload, int(payload["updates"])
            saved = self.db.get_settings_by_prefix("flow_brain_weights") or {}
            if saved:
                k = sorted(saved.keys())[0]
                blob = saved.get(k) or {}
                if isinstance(blob, dict):
                    return {
                        "weights_key": k,
                        "weights": dict(blob.get("weights") or {}),
                        "bias": float(blob.get("bias") or 0.0),
                        "updates": int(blob.get("updates") or 0),
                    }, int(blob.get("updates") or 0)
            return {"weights_key": "flow_brain_weights", "weights": {}, "bias": 0.0, "updates": 0}, 0

        if scope == SCOPE_PATTERNS:
            rows = self.db.rv_get_all_pattern_stats()
            payload = {
                str(r["pattern_key"]): {
                    "samples_seen": int(r.get("samples_seen") or 0),
                    "net_return_mean": r.get("net_return_mean"),
                    "flow_exit_samples": int(r.get("flow_exit_samples") or 0),
                    "flow_exit_mean": r.get("flow_exit_mean"),
                }
                for r in rows
            }
            sample_n = sum(v["samples_seen"] for v in payload.values())
            return payload, sample_n

        raise ValueError(f"Unknown regime vault scope: {scope}")

    def apply_scope(self, scope: str, payload: dict[str, Any], source: str) -> None:
        if scope == SCOPE_B3:
            for pattern_id, fields in (payload or {}).items():
                self.db.b3_ensure_pattern_weight(
                    pattern_id,
                    str(fields.get("schema_version") or "1.0"),
                    float(fields.get("weight") or 1.0),
                )
                self.db.b3_update_pattern_weight(pattern_id, {
                    "weight": round(float(fields.get("weight") or 1.0), 6),
                    "n_trades": int(fields.get("n_trades") or 0),
                    "n_wins": int(fields.get("n_wins") or 0),
                    "net_pnl": float(fields.get("net_pnl") or 0.0),
                    "schema_version": str(fields.get("schema_version") or "1.0"),
                })
            return

        if scope == SCOPE_BRAIN_C:
            weights = {name: float(val) for name, val in (payload or {}).items() if name in BRAIN_C_WEIGHT_MAP}
            if not weights:
                return
            if self.apply_brain_c_fn is not None:
                self.apply_brain_c_fn(weights, source)
            else:
                for name, val in weights.items():
                    self.db.set_setting(BRAIN_C_WEIGHT_MAP[name], float(val))
            return

        if scope == SCOPE_V1:
            weights = payload.get("weights") if isinstance(payload, dict) else None
            if not isinstance(weights, dict) or not weights:
                return
            bias = float(payload.get("bias") or 0.0)
            updates = int(payload.get("updates") or 0)
            fb = self.flow_brain
            if fb is not None:
                fb_weights = getattr(fb, "weights", None)
                if isinstance(fb_weights, dict):
                    for k, v in weights.items():
                        if k in fb_weights:
                            fb_weights[k] = float(v)
                if hasattr(fb, "bias"):
                    fb.bias = max(-float(getattr(fb, "bias_limit", 0.35)), min(float(getattr(fb, "bias_limit", 0.35)), bias))
                if hasattr(fb, "update_count"):
                    fb.update_count = updates
                save_fn = getattr(fb, "_save", None)
                if callable(save_fn):
                    save_fn()
            else:
                wk = str(payload.get("weights_key") or "flow_brain_weights")
                self.db.set_setting(wk, {
                    "weights": {str(k): float(v) for k, v in weights.items()},
                    "bias": bias,
                    "updates": updates,
                })
            return

        if scope == SCOPE_PATTERNS:
            if payload:
                self.db.rv_restore_pattern_stats(payload)
            return

        raise ValueError(f"Unknown regime vault scope: {scope}")

    # ---- public API ----

    def save_current_as(self, regime_key: str, *, reason: str = "checkpoint") -> dict[str, int]:
        """Persist a versioned snapshot of all 4 scopes under regime_key (never overwrites with UNKNOWN)."""
        reg = normalize_vault_regime(regime_key)
        if reg == "UNKNOWN":
            return {}
        now = float(self._now())
        saved_versions: dict[str, int] = {}
        with self._lock:
            for scope in ALL_SCOPES:
                payload, sample_n = self.capture_scope(scope)
                ver = self.db.rv_upsert_profile(
                    scope=scope,
                    regime_key=reg,
                    payload=payload,
                    sample_n=sample_n,
                    reason=reason,
                    ts=now,
                )
                saved_versions[scope] = ver
        return saved_versions

    def observe_regime(self, raw_regime: str | None, *, symbol: str | None = None) -> dict[str, Any] | None:
        """Observe a live market_regime reading; switch profiles only after confirm_n consecutive readings."""
        reg = normalize_vault_regime(raw_regime)
        if reg == "UNKNOWN":
            # Never flap or overwrite an active regime profile on missing/UNKNOWN readings.
            return None

        with self._lock:
            if self._active_regime == "UNKNOWN":
                # First valid regime seen — establish baseline without overwriting any pre-saved profile.
                self._active_regime = reg
                self._pending_regime = None
                self._pending_count = 0
                self.db.set_setting("regime_vault_active_regime", reg)
                loaded_scopes: list[str] = []
                forked_scopes: list[str] = []
                shadow = self._is_shadow_only()
                now = float(self._now())
                for scope in ALL_SCOPES:
                    existing = self.db.rv_get_profile(scope, reg)
                    if existing is not None:
                        if not shadow:
                            self.apply_scope(scope, existing["weights"], f"regime_vault_init:{reg}")
                        loaded_scopes.append(scope)
                    else:
                        payload, sample_n = self.capture_scope(scope)
                        self.db.rv_upsert_profile(
                            scope=scope,
                            regime_key=reg,
                            payload=payload,
                            sample_n=sample_n,
                            reason="initial_baseline",
                            ts=now,
                        )
                        forked_scopes.append(scope)
                evt = {
                    "ts": now,
                    "symbol": str(symbol or "").upper() or None,
                    "from_regime": "UNKNOWN",
                    "to_regime": reg,
                    "saved_scopes": [],
                    "loaded_scopes": loaded_scopes,
                    "forked_scopes": forked_scopes,
                    "mode": "SHADOW" if shadow else "ACTIVE",
                    "reason": "initial_regime_attach",
                }
                self.db.rv_log_switch(evt)
                self._last_switch = evt
                return evt

            if reg == self._active_regime:
                self._pending_regime = None
                self._pending_count = 0
                return None

            if self._pending_regime == reg:
                self._pending_count += 1
            else:
                self._pending_regime = reg
                self._pending_count = 1

            if self._pending_count < self.confirm_n():
                return None

            # Confirmed regime transition: from_reg -> to_reg
            from_reg = self._active_regime
            to_reg = reg
            self._pending_regime = None
            self._pending_count = 0
            now = float(self._now())
            shadow = self._is_shadow_only()

            # Step 1: SAVE from_reg snapshot (append-only versioned backup — never lost!)
            saved_scopes: list[str] = []
            for scope in ALL_SCOPES:
                payload, sample_n = self.capture_scope(scope)
                self.db.rv_upsert_profile(
                    scope=scope,
                    regime_key=from_reg,
                    payload=payload,
                    sample_n=sample_n,
                    reason=f"save_before_switch_to_{to_reg}",
                    ts=now,
                )
                saved_scopes.append(scope)

            # Step 2: LOAD existing to_reg profile OR FORK an isolated copy for to_reg
            loaded_scopes = []
            forked_scopes = []
            for scope in ALL_SCOPES:
                existing = self.db.rv_get_profile(scope, to_reg)
                if existing is not None:
                    if not shadow:
                        self.apply_scope(scope, existing["weights"], f"regime_vault_load:{from_reg}->{to_reg}")
                    loaded_scopes.append(scope)
                else:
                    # Fork isolated copy so learning in to_reg NEVER corrupts from_reg's saved weights
                    payload, sample_n = self.capture_scope(scope)
                    self.db.rv_upsert_profile(
                        scope=scope,
                        regime_key=to_reg,
                        payload=payload,
                        sample_n=sample_n,
                        reason=f"forked_from_{from_reg}",
                        ts=now,
                    )
                    forked_scopes.append(scope)

            self._active_regime = to_reg
            self.db.set_setting("regime_vault_active_regime", to_reg)
            evt = {
                "ts": now,
                "symbol": str(symbol or "").upper() or None,
                "from_regime": from_reg,
                "to_regime": to_reg,
                "saved_scopes": saved_scopes,
                "loaded_scopes": loaded_scopes,
                "forked_scopes": forked_scopes,
                "mode": "SHADOW" if shadow else "ACTIVE",
                "reason": f"confirmed_{self.confirm_n()}_readings",
            }
            self.db.rv_log_switch(evt)
            self._last_switch = evt
            return evt

    def status(self, switch_limit: int = 20) -> dict[str, Any]:
        with self._lock:
            profiles = self.db.rv_list_profiles()
            switches = self.db.rv_get_switches(limit=switch_limit)
            by_regime: dict[str, dict[str, Any]] = {}
            for p in profiles:
                rk = p["regime_key"]
                by_regime.setdefault(rk, {})[p["scope"]] = {
                    "version": p["version"],
                    "sample_n": p["sample_n"],
                    "updated_ts": p["updated_ts"],
                    "reason": p["reason"],
                }
            return {
                "enabled": self.is_enabled(),
                "mode": "SHADOW" if self._is_shadow_only() else "ACTIVE",
                "active_regime": self._active_regime,
                "pending_regime": self._pending_regime,
                "pending_count": self._pending_count,
                "confirm_n": self.confirm_n(),
                "regimes_saved": sorted(by_regime.keys()),
                "profiles": by_regime,
                "total_switches": self.db.rv_count_switches(),
                "recent_switches": switches,
                "last_switch": self._last_switch,
            }
