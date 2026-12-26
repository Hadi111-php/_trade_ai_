"""Central mode-aware gate helper for the Phase 4 two-phase architecture.

PAPER mode (Free Learning):
  - Strategy gates return allowed=True with rich tags ("would_be_blocked_by_*")
    so the brain observes losing patterns across every regime.
  - Safety gates (kill switch, max_open_positions, STOP_HUNT, SPOOF_TRAP,
    missing critical data, STALE_QUOTE, etc.) ALWAYS remain enforced.

LIVE mode (Selective Exploitation):
  - Both strategy gates AND safety gates are strictly enforced.
"""
from __future__ import annotations

from typing import Any

STRATEGY_GATES = frozenset({
    "NEGATIVE_PATTERN_BLOCKED",
    "ORDERBOOK_ALIGNMENT",
    "SYMBOL_PATTERN_RULE",
    "PATTERN_BLOCKLIST_BLOCKED",
    "PATTERN_RECENT_WIN_RATE",
    "MIN_SIGNAL_CONFIDENCE",
})

SAFETY_GATES = frozenset({
    "STOP_HUNT",
    "SPOOF_TRAP",
    "SPOOF_TRAP_FLOOD",
    "DERIVATIVES_DATA_MISSING",
    "DAILY_LOSS_KILL_SWITCH",
    "MAX_OPEN_POSITIONS",
    "SYMBOL_ALREADY_OPEN",
    "STALE_QUOTE",
    "NO_BITUNIX_QUOTE",
})

GATE_TAG_KEY = {
    "NEGATIVE_PATTERN_BLOCKED": "would_be_blocked_by_negative_pattern",
    "ORDERBOOK_ALIGNMENT": "would_be_blocked_by_orderbook",
    "SYMBOL_PATTERN_RULE": "would_be_blocked_by_symbol_rule",
    "PATTERN_BLOCKLIST_BLOCKED": "would_be_blocked_by_pattern_blocklist",
    "PATTERN_RECENT_WIN_RATE": "would_be_blocked_by_recent_win_rate",
    "MIN_SIGNAL_CONFIDENCE": "would_be_blocked_by_min_confidence_live",
}


def evaluate_gate(
    name: str,
    triggered: bool,
    context: dict[str, Any] | None = None,
    mode: str = "LIVE",
) -> dict[str, Any]:
    """Evaluate a single named gate in PAPER (tag-only for strategy) or LIVE (enforce).

    Returns:
      {"allowed": bool, "reason": str | None, "tags": dict[str, Any]}
    """
    gate = str(name or "").upper()
    norm_mode = str(mode or "LIVE").upper()
    ctx = dict(context or {})
    tag_key = GATE_TAG_KEY.get(gate, f"would_be_blocked_by_{gate.lower()}")
    tags: dict[str, Any] = {
        tag_key: bool(triggered),
        f"{gate.lower()}_detail": ctx,
    }
    if not triggered:
        return {"allowed": True, "reason": None, "tags": tags}
    if gate in STRATEGY_GATES and norm_mode == "PAPER":
        return {"allowed": True, "reason": None, "tags": tags}
    return {"allowed": False, "reason": gate, "tags": tags}


def regime_family(market_regime: str | None) -> str:
    """Map a fine-grained market regime into its coarser fallback family."""
    raw = str(market_regime or "").strip().upper()
    if not raw or raw in {"UNKNOWN", "UNCERTAIN", "MISSING"}:
        return "UNKNOWN"
    if "TREND" in raw or "BULL" in raw or "BEAR" in raw:
        return "TREND"
    if "RANGE" in raw or "CHOP" in raw or "SIDE" in raw:
        return "RANGE"
    if "VOL" in raw or "HIGH" in raw or "BREAKOUT" in raw:
        return "HIGH_VOL"
    if "LOW" in raw or "QUIET" in raw:
        return "LOW_LIQ"
    return raw.split("_", 1)[0]
