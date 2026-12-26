"""Validated, persistent runtime settings for PAPER and locked LIVE preparation."""
from __future__ import annotations

import json
import math
import os
from typing import Any

# This module-level value is retained for older callers; new checks should call
# ``live_unlock_enabled`` so tests and runtime environment changes are observed.
LIVE_TRADING_UNLOCKED = False
FEE_RATE_PER_SIDE = 0.00035  # PAPER estimate: 0.035% per side
LIVE_HARD_MAX_MARGIN_USDT = 20.0
LIVE_HARD_MAX_LEVERAGE = 5.0
LIVE_HARD_MAX_DAILY_LOSS_USDT = 25.0
LIVE_HARD_MAX_OPEN_POSITIONS = 3
LIVE_AUTO_MIN_TRAINED_SAMPLES = 30


def instance_mode(environ: Any = None) -> str:
    """Return the isolated runtime install mode; PAPER is always the default."""
    env = os.environ if environ is None else environ
    mode = str(env.get("HYPERFLOW_INSTANCE_MODE", "PAPER")).strip().upper()
    if mode not in {"PAPER", "LIVE"}:
        raise ValueError("HYPERFLOW_INSTANCE_MODE must be PAPER or LIVE")
    return mode


def live_unlock_enabled(environ: Any = None) -> bool:
    env = os.environ if environ is None else environ
    return str(env.get("HYPERFLOW_LIVE_UNLOCKED", "")).strip().lower() == "true"


DEFAULT_SETTINGS: dict[str, Any] = {
    "margin_usdt": 100.0,
    "leverage": 3.0,
    # Retuned scalp envelope: wider target, tighter initial risk so the
    # Risk/Reward ratio can clear 1.0 instead of averaging 0.66.
    "tp_pct": 1.00,
    "sl_pct": 0.30,
    "trail_start_pct": 0.25,
    "trail_distance_pct": 0.15,
    "exit_mode": "hybrid",
    "break_even_lock_net_pct": 0.20,
    "loss_reduction_sec": 180.0,
    "loss_reduction_factor": 50.0,
    "cooldown_sec": 180.0,
    "min_signal_confidence_pct": 62.0,
    "max_daily_loss_usdt": 25.0,
    "max_open_positions": 2,
    # Auto-close positions that never entered trailing profit within this many
    # minutes; 0 disables the MAX_HOLD_TIMEOUT guard.
    "max_hold_minutes": 20.0,
    # AUTO entries rest a passive maker limit on the book edge instead of
    # crossing the spread as taker.
    "entry_order_type": "maker",
    # PAPER maker-entry fee rate in percent; LIVE venues use maker_fee_pct.
    "entry_maker_fee_pct": 0.01,
    # Pattern entries are auto-blocked (NEGATIVE_PATTERN_BLOCKED) once a key
    # has min_pattern_samples matured outcomes below min_pattern_net_return.
    "min_pattern_net_return": 0.0,
    "min_pattern_samples": 20,
    # Comma-separated pattern blocklist: exact keys, or "prefix*" family match.
    # Entries are blocked with PATTERN_BLOCKLIST_BLOCKED.
    # Pure-zero restart (user decision 2026-12-17): the legacy-era blocklist is
    # emptied — the blocking mechanism stays. Populate via settings only when
    # fresh-era evidence supports blocking a pattern.
    "pattern_blocklist": "",
    # ==== مغز سوم (Brain 3): sessionهای مشاهدهٔ بیت‌یونیکس — فقط نظارت/یادگیری ====
    # فعال‌سازی آسان (پیش‌فرض روشن = مکانیزم نظارتی، بدون مجوز لازم)؛ هرگز سفارش.
    "b3_enabled": True,
    # پنجرهٔ پاسخ (ثانیه) — «سه دقیقه» عدد جادویی نیست؛ این مقدار تنظیم‌محور است.
    "b3_session_window_sec": 900.0,
    # سقف نگه‌داشت session (ثانیه) — بعد از آن بسته و طبقه‌بندی می‌شود.
    "b3_session_expire_sec": 21600.0,
    # آستانهٔ «حرکت معنادار»: max(این درصد، ضریب زیر × spread) — تنظیم‌محور.
    "b3_meaningful_move_pct": 0.05,
    "b3_meaningful_move_spread_mult": 2.0,
    # تأخیر معنادار: پاسخِ دیرتر از این (ثانیه) = DELAYED.
    "b3_delayed_after_sec": 180.0,

    # ==== کیف مجازی مستقل بیت‌یونیکس (Virtual Bitunix Portfolio) ====
    # سیگنال‌های V1/V2/ENS با قیمت بیت‌یونیکس در کیفی جدا ارزیابی می‌شوند؛
    # نتیجهٔ بسته‌شده ورودیِ کالیبراسیون/وزن‌دهی Brain_C است (بدون هیچ سفارش واقعی).
    "bx_enabled": 1,
    "bx_wallet_initial_usdt": 1000.0,
    "bx_position_usdt": 50.0,
    "bx_leverage": 2.0,
    "bx_taker_fee_pct": 0.06,
    "bx_tp_pct": 0.8,
    "bx_sl_pct": 0.4,
    "bx_max_hold_sec": 3600.0,
    "bx_b3_max_hold_sec": 3600.0,
    # Phase 10: comma-separated B3 pattern IDs skipped from virtual wallet execution (signals still logged).
    "b3_disabled_patterns": "BX_MOMENTUM_BURST",
    "bx_trailing_enabled": 1,
    "bx_trail_activate_pct": 0.4,
    "bx_trail_distance_pct": 0.3,
    "bx_stale_quote_sec": 60.0,
    "bx_weight_min_samples": 20,
    "bx_weight_min_batch_weight": 12,
    "bx_weight_max_step_pct": 10.0,
    "bx_weight_alpha": 0.25,
    "bx_weight_min_abs_diff": 0.05,
    "bx_fill_model": "conservative",
    "bx_assumed_spread_pct": 0.04,
    "bx_slippage_pct": 0.02,
    "bx_maker_fee_pct": 0.02,
    "bx_fill_confirm_bps": 2.0,
    "b4_enabled": 1,
    "b4_min_brains_agree": 2,
    "b4_conflict_veto": 1,
    "b4_max_age_sec": 90.0,
    "b4_min_confidence": 0.5,
    "b4_agreement_bonus": 1.15,
    "b4_single_brain_allowed": 1,
    # Patterns whose last pattern_recent_window closed trades win less than
    # min_pattern_recent_win_rate_pct are blocked (PATTERN_RECENT_WIN_RATE);
    # 0 disables the rolling gate and the window must be full before it binds.
    "min_pattern_recent_win_rate_pct": 55.0,
    "pattern_recent_window": 10,
    # Per-symbol entry rules (JSON object keyed by symbol). Supported rule
    # keys: sl_pct, min_signal_confidence_pct, cooldown_sec, max_daily_trades,
    # pattern_allow (list of pattern-key prefixes), pattern_deny (prefixes).
    "symbol_rules": {
        "SOL": {
            "sl_pct": 0.25,
            "min_signal_confidence_pct": 70.0,
            "cooldown_sec": 300.0,
            "pattern_allow": ["I5+_I20+"],
        },
        "ETH": {
            "max_daily_trades": 3,
            "pattern_deny": ["I5+_I200"],
        },
    },
    # Raise the confidence gate by this many percentage points while the
    # SPOOF_TRAP risk flag is active.
    "spoof_trap_confidence_boost_pct": 15.0,
    # Block entries when at least this many SPOOF_TRAP wall events appear
    # within the window (0 disables the flood gate).
    "spoof_trap_event_block_count": 5,
    "spoof_trap_event_window_sec": 60.0,
    # Signed order-book imbalance flips that trigger the FLOW_REVERSAL exit.
    "flow_reversal_imbalance_5_threshold": 0.25,
    "flow_reversal_imbalance_20_threshold": 0.10,
    # `venue` is retained for the historical market-data selection setting.
    "venue": "hyperliquid",
    "margin_mode": "isolated",
    "execution_venue": "paper",
    "taker_fee_pct": 0.06,
    "maker_fee_pct": 0.02,
    "live_max_margin_usdt": LIVE_HARD_MAX_MARGIN_USDT,
    "live_max_leverage": LIVE_HARD_MAX_LEVERAGE,
    "live_max_daily_loss_usdt": LIVE_HARD_MAX_DAILY_LOSS_USDT,
    "auto_enabled_persist": False,
    # ---- Dual-brain arena: Brain_V2 reversal capture (independent portfolio) ----
    # Brain_V1 (the current flow brain) is untouched and keeps its own signals,
    # trades and cooldowns. Brain_V2 is the six-state spoof-reversal machine
    # (IDLE/SUSPICION/ARMED/REVERSAL_CONFIRMED/CANCELLED/EXPIRED) documented in
    # analysis/hyperflow-brain-v2-gap-analysis.md. 0 disables Brain_V2.
    "v2_enabled": 1,
    # Only SPOOF_TRAP wall removals at or below this lifetime (seconds) start a
    # SUSPICION; 0 accepts every SPOOF_TRAP event.
    "v2_spoof_max_lifetime_sec": 6.0,
    # Trigger filter: wall-event notional in USD (price*size) must reach this;
    # 0 disables the filter.
    "v2_min_wall_notional": 50_000.0,
    # SUSPICION -> ARMED window and how many measurable criteria must pass.
    "v2_armed_window_sec": 15.0,
    "v2_armed_min_criteria": 2,
    # Criterion 1: trades-flow rotation |flow_delta| threshold (0..1). The
    # trades channel is not collected yet, so this criterion only becomes
    # available when a flow provider is wired in.
    "v2_flow_delta_min": 0.35,
    # Criterion 2: imbalance_5 slope per tick over this many ticks.
    "v2_imbalance_slope_min": 0.08,
    "v2_imbalance_slope_ticks": 3,
    # Criterion 3: OI reaction (|oi_change_1m| %, price-still band in %).
    "v2_oi_abs_pct_min": 0.10,
    "v2_oi_price_still_pct": 0.05,
    # ARMED -> REVERSAL_CONFIRMED window and the price-break definition.
    "v2_confirm_window_sec": 15.0,
    "v2_confirm_break_ticks": 2,
    "v2_confirm_break_spread_mult": 1.0,
    # Structure-based risk: SL beyond the wall level by k*spread; TP at R:R.
    "v2_sl_spread_mult": 2.0,
    "v2_rr_ratio": 1.5,
    "v2_min_confidence_pct": 65.0,
    # Brain_V2 portfolio limits (independent from Brain_V1).
    "v2_cooldown_sec": 120.0,
    "v2_max_daily_trades": 4,
    "v2_max_open_positions": 1,
    # Whale/sub-wallet tracking (Hyperliquid public positions per address):
    # flow confirms ARMED and vetoes REVERSAL_CONFIRMED against the candidate.
    "v2_whale_enabled": 0,
    "v2_whale_addresses": "[]",
    "v2_whale_flow_min": 0.5,
    # Public Hyperliquid WebSocket (trades + l2Book) — no wallet/API key needed.
    "hl_ws_enabled": 1,
    "hl_whale_min_notional": 50_000.0,
    # Hyperliquid Live Trading standby switch (OFF by default; keys ONLY via env).
    "hl_live_enabled": 0,
    # Bitunix ONE_WAY position-mode hard lock (prevents dual-side hedge conflicts).
    "bitunix_force_one_way": 1,
    # Separate dashboard Alert & Sound toggles (both default OFF).
    "alert_sound_bitunix": 0,
    "alert_sound_hyperliquid": 0,
    # Brain4Meta free learning in Paper mode (records conflict/weak instead of vetoing).
    "b4_paper_free_learning": 1,
    # Phase 4 two-phase architecture (PAPER free learning / LIVE selective exploitation):
    # Lowered ONLY in PAPER so weak signals are observed; LIVE keeps min_signal_confidence_pct (62%).
    "paper_min_signal_confidence_pct": 45.0,
    # LIVE selective filter defaults (mechanism only; LIVE execution remains hard-locked OFF).
    "b4_live_fee_mult_k": 4.0,
    "b4_live_min_cell_n": 30,
    "b4_live_min_win_rate": 0.55,
    # Phase 5 owner decisions (PAPER cap raised to 100 USDT; LIVE remains strictly 25 USDT).
    "max_daily_loss_usdt_paper": 100.0,
    "orderbook_alignment_threshold_live": 0.10,
    "max_daily_trades_live": 2,
    "max_daily_trades_paper": None,
    # Phase 8 EPM Shadow-Mode integration (default OFF; overridable via settings table).
    "epm_enabled": False,
    "epm_trigger_check_every_n": 10,
    "epm_rank_every_n": 30,
    # Phase 9 Part A: calibrated whale_regime thresholds (overridable via settings table).
    "whale_regime_wall_cancellation_spoof_threshold": 0.895,
    "whale_regime_absorption_imb5": 0.764,
    "whale_regime_absorption_oi1m_abs": 0.01625,
    "whale_regime_accumulation_oi5m": 0.1486,
    "whale_regime_accumulation_imb5": 0.15,
    "whale_regime_distribution_oi5m": -0.1486,
    "whale_regime_distribution_imb5": -0.15,
    "whale_regime_liquidity_sweep_oi1m_abs": 0.0998,
    "whale_regime_liquidity_sweep_imb5": 0.764,
    # Phase 9 Part B: V1 online SGD learning rate (bias_limit stays 0.35).
    "flow_brain_lr": 0.02,
    # Whale defense behavior on Bitunix PAPER wallet (protect_sl moves SL to BE+fee instead of early close).
    "bx_whale_defense_mode": "protect_sl",
    "bx_whale_defense_directional": True,
    "bx_whale_defense_min_net_pct": 0.0,
    # Unified risk-parity settings for BitunixPortfolio (matching TradeEngine).
    "bx_max_open_positions": 2,
    "bx_cooldown_sec": 120.0,
    "bx_break_even_lock_net_pct": 0.20,
    # Ensemble combination of the two brains (off|and|or|blend) driving its
    # own third portfolio ("ens") so V1 vs V2 vs combined stay comparable.
    "ensemble_mode": "off",
    "ensemble_v1_weight": 0.5,
    "ensemble_v2_weight": 0.5,
    "ensemble_min_confidence_pct": 65.0,
    "ensemble_cooldown_sec": 120.0,
    "ensemble_max_daily_trades": 3,
    # Brain_C — Bitunix market intelligence brain (observation only; reports
    # and storage, never orders — see core/brain_c.py). Off by default: it is
    # started only when brain_c_enabled is turned on.
    "brain_c_enabled": 1,
    "brain_c_symbols": "BTC,ETH,SOL",
    "brain_c_poll_sec": 15,
    "brain_c_stale_sec": 30,
    "brain_c_sync_window_sec": 5,
    "brain_c_confirm_window_sec": 60,
    "brain_c_confirm_min_score": 0.7,
    "brain_c_partial_min_score": 0.4,
    "brain_c_wall_ratio": 5.0,
    "brain_c_ws_enabled": 0,
    # ---- Signal-criteria parameters (معیارهای سیگنال‌ساز مغزها) ----
    # These are the thresholds/weights/percentages that take part in signal
    # decisions. Everything here is dashboard-editable and applied at runtime.
    # Internal algorithm constants (model internals, safety windows, buffers)
    # are deliberately NOT here: changing them would destabilize the system.
    # Brain_V1 entry guards (گاردهای ورود مغز اول):
    "stop_hunt_fast_move_pct": 0.20,    # 1-minute mark move (%) that flags STOP_HUNT
    "spoof_score_penalty": 0.20,        # probability penalty when a same-side spoof trap opposes the signal
    "wall_min_age_sec": 6.0,            # wall must live this long to count as "persistent" in features
    # Brain_C confirmation weights (وزن‌های موتور تأیید مغز سوم — نسبی و خودنرمال‌شونده):
    "brain_c_w_price_move": 0.28,
    "brain_c_w_volume": 0.14,
    "brain_c_w_imbalance": 0.16,
    "brain_c_w_mark_mid": 0.10,
    "brain_c_w_basis": 0.12,
    "brain_c_w_funding": 0.10,
    "brain_c_w_oi": 0.10,
    "brain_c_group_cap": 0.45,          # max effective weight of the correlated price/volume group
    # Brain_C judgment scales (مقیاس‌های قضاوت مغز سوم):
    "brain_c_price_move_full_pct": 0.15,  # % move that counts as full price confirmation
    "brain_c_mark_mid_sanity_pct": 1.0,   # mark/mid divergence beyond this -> DATA_INVALID
    "brain_c_basis_sanity_pct": 5.0,      # basis beyond this -> DATA_INVALID
    # Brain_C regime discriminators (جداکننده‌های رژیم بازار):
    "brain_c_regime_adx_trend": 25.0,     # ADX at/above = trend evidence
    "brain_c_regime_atr_vol_pct": 1.2,    # ATR% at/above = HIGH_VOLATILITY evidence
    "brain_c_regime_bb_vol_pct": 3.5,     # Bollinger width% at/above = volatility evidence
    "brain_c_regime_spread_thin_pct": 0.12,  # spread% above = LOW_LIQUIDITY evidence
    # ==== داشبورد نظارتی «BrainScope» (observer dashboard, port 8081) ====
    # توقف/ادامه مستقل هر مغز (true=فعال). یادگیری ادامه می‌یابد؛ فقط صدور
    # سیگنال/بازکردن معامله همان مغز متوقف می‌شود (BRAIN_PAUSED).
    "brain_active_v1": True,
    "brain_active_v2": True,
    "brain_active_ens": True,
    # یادگیری کالیبراسیونی مغزها: نرخ برد تجربی هر سطح اطمینان از پیامد
    # واقعی معاملات (از جمله مغز سوم روی قیمت‌های بیت‌یونیکس).
    "brain_c_calibration_enabled": True,
    # اثر انگشت الگو (fingerprint): زیرالگوهای با عملکرد معکوس از والد جدا
    # می‌شوند. حداقل نمونه برای پرچم واگرایی + لیست تفکیک/مسدودسازی.
    "fingerprint_min_samples": 8,
    "fingerprint_split_list": "",    # fingerprintهای تفکیک‌شده به الگوی مستقل
    "fingerprint_blocklist": "",     # مسدود دقیق یا خانواده با پسوند *
    # آستانه‌های هشدار داشبورد نظارتی (پنل قرمز هشدارها):
    "alert_min_win_rate_pct": 35.0,   # نرخ برد زیر این = هشدار
    "alert_max_drawdown_pct": 25.0,   # افت سرمایه بیش از این = هشدار
    "alert_max_block_rate_pct": 80.0, # نرخ مسدودشدن سیگنال‌ها بالای این = هشدار
    "alert_min_dir_acc_pct": 50.0,    # دقت جهت زیر این با n کافی = هشدار
    "alert_min_n": 20,                # حداقل نمونه برای فعال‌شدن هشدارها
}

SYMBOL_RULE_KEYS = {
    "sl_pct", "min_signal_confidence_pct", "cooldown_sec", "max_daily_trades",
    "pattern_allow", "pattern_deny",
}


def normalize_symbol_rules(value: Any) -> dict[str, dict[str, Any]]:
    """Validate and normalize the per-symbol entry-rules setting."""
    import json as _json

    if isinstance(value, str):
        text = value.strip()
        if not text:
            return {}
        try:
            value = _json.loads(text)
        except ValueError:
            raise ValueError("symbol_rules must be a JSON object") from None
    if not isinstance(value, dict):
        raise ValueError("symbol_rules must be a JSON object")
    result: dict[str, dict[str, Any]] = {}
    for raw_symbol, raw_rules in value.items():
        symbol = str(raw_symbol).strip().upper()
        if not symbol or len(symbol) > 32:
            raise ValueError("symbol_rules keys must be valid symbols")
        if not isinstance(raw_rules, dict):
            raise ValueError(f"symbol_rules[{symbol}] must be an object")
        unknown = sorted(set(raw_rules) - SYMBOL_RULE_KEYS)
        if unknown:
            raise ValueError(f"Unknown symbol_rules[{symbol}] key: {unknown[0]}")
        rules: dict[str, Any] = {}
        for key in ("sl_pct", "min_signal_confidence_pct", "cooldown_sec"):
            if key in raw_rules:
                rules[key] = _number(raw_rules[key], f"symbol_rules[{symbol}].{key}")
        if "max_daily_trades" in raw_rules:
            parsed = _number(raw_rules["max_daily_trades"], f"symbol_rules[{symbol}].max_daily_trades")
            if not parsed.is_integer() or parsed < 1:
                raise ValueError(f"symbol_rules[{symbol}].max_daily_trades must be a positive whole number")
            rules["max_daily_trades"] = int(parsed)
        for key in ("pattern_allow", "pattern_deny"):
            if key not in raw_rules:
                continue
            entries = raw_rules[key]
            if not isinstance(entries, (list, tuple)) or not entries:
                raise ValueError(f"symbol_rules[{symbol}].{key} must be a non-empty list of pattern prefixes")
            cleaned = []
            for entry in entries:
                text = str(entry).strip()
                if not text or len(text) > 64:
                    raise ValueError(f"symbol_rules[{symbol}].{key} entries must be 1-64 characters")
                cleaned.append(text)
            rules[key] = cleaned[:20]
        if not rules:
            raise ValueError(f"symbol_rules[{symbol}] has no supported rules")
        if "sl_pct" in rules and not 0.01 <= rules["sl_pct"] <= 50.0:
            raise ValueError(f"symbol_rules[{symbol}].sl_pct must be between 0.01 and 50")
        if "min_signal_confidence_pct" in rules and not 50.0 <= rules["min_signal_confidence_pct"] <= 99.0:
            raise ValueError(f"symbol_rules[{symbol}].min_signal_confidence_pct must be between 50 and 99")
        if "cooldown_sec" in rules and not 0.0 <= rules["cooldown_sec"] <= 86_400.0:
            raise ValueError(f"symbol_rules[{symbol}].cooldown_sec must be between 0 and 86400")
        result[symbol] = rules
    return result


def symbol_rule_for(symbol_rules: Any, symbol: str) -> dict[str, Any]:
    """Return the normalized rule entry for one symbol ({} when absent)."""
    try:
        rules = normalize_symbol_rules(symbol_rules)
    except ValueError:
        return {}
    return rules.get(str(symbol).strip().upper(), {})


def pattern_blocklist_matches(blocklist: Any, pattern_key: str) -> bool:
    """Exact match, or prefix match for entries ending in '*'."""
    key = str(pattern_key)
    if not key:
        return False
    for raw in str(blocklist or "").split(","):
        entry = raw.strip()
        if not entry:
            continue
        if entry.endswith("*"):
            if key.startswith(entry[:-1]):
                return True
        elif key == entry:
            return True
    return False


def _number(value: Any, field: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{field} must be a number")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{field} must be a number") from None
    if not math.isfinite(result):
        raise ValueError(f"{field} must be finite")
    return result


def validate_settings_patch(
    current: dict[str, Any], patch: dict[str, Any]
) -> dict[str, Any]:
    """Return a fully validated merged settings map; reject unknown keys."""
    if not isinstance(patch, dict):
        raise ValueError("Settings body must be a JSON object")
    allowed = set(DEFAULT_SETTINGS)
    unknown = sorted(set(patch) - allowed)
    if unknown:
        raise ValueError(f"Unknown or locked setting: {unknown[0]}")

    result = {**DEFAULT_SETTINGS, **current}
    for key, value in patch.items():
        if key in {
            "margin_usdt", "leverage", "tp_pct", "sl_pct", "trail_start_pct",
            "trail_distance_pct", "break_even_lock_net_pct", "loss_reduction_sec",
            "loss_reduction_factor", "cooldown_sec", "min_signal_confidence_pct",
            "max_daily_loss_usdt", "live_max_margin_usdt", "live_max_leverage",
            "live_max_daily_loss_usdt", "taker_fee_pct", "maker_fee_pct",
            "max_hold_minutes", "entry_maker_fee_pct", "min_pattern_net_return",
            "v2_spoof_max_lifetime_sec", "v2_min_wall_notional",
            "v2_armed_window_sec", "v2_flow_delta_min", "v2_imbalance_slope_min",
            "v2_oi_abs_pct_min", "v2_oi_price_still_pct", "v2_confirm_window_sec",
            "v2_confirm_break_spread_mult", "v2_sl_spread_mult", "v2_rr_ratio",
            "v2_min_confidence_pct", "v2_cooldown_sec", "v2_whale_flow_min",
            "ensemble_v1_weight", "ensemble_v2_weight",
            "ensemble_min_confidence_pct", "ensemble_cooldown_sec",
            "brain_c_confirm_min_score", "brain_c_partial_min_score",
            "brain_c_wall_ratio",
            "stop_hunt_fast_move_pct", "spoof_score_penalty", "wall_min_age_sec",
            "brain_c_w_price_move", "brain_c_w_volume", "brain_c_w_imbalance",
            "brain_c_w_mark_mid", "brain_c_w_basis", "brain_c_w_funding",
            "brain_c_w_oi", "brain_c_group_cap", "brain_c_price_move_full_pct",
            "brain_c_mark_mid_sanity_pct", "brain_c_basis_sanity_pct",
            "brain_c_regime_adx_trend", "brain_c_regime_atr_vol_pct",
            "brain_c_regime_bb_vol_pct", "brain_c_regime_spread_thin_pct",
            "b3_session_window_sec", "b3_session_expire_sec",
            "b3_meaningful_move_pct", "b3_meaningful_move_spread_mult",
            "b3_delayed_after_sec",
            "hl_whale_min_notional", "bx_cooldown_sec", "bx_break_even_lock_net_pct",
        }:
            result[key] = _number(value, key)
        elif key in {
            "v2_enabled", "v2_whale_enabled", "v2_armed_min_criteria",
            "v2_imbalance_slope_ticks", "v2_confirm_break_ticks",
            "v2_max_daily_trades", "v2_max_open_positions",
            "ensemble_max_daily_trades",
            "brain_c_enabled", "brain_c_poll_sec", "brain_c_stale_sec",
            "brain_c_sync_window_sec", "brain_c_confirm_window_sec",
            "brain_c_ws_enabled",
            "hl_ws_enabled", "hl_live_enabled", "bitunix_force_one_way",
            "alert_sound_bitunix", "alert_sound_hyperliquid",
            "b4_paper_free_learning", "bx_max_open_positions",
        }:
            if isinstance(value, bool):
                raise ValueError(f"{key} must be a whole number")
            parsed = _number(value, key)
            if not parsed.is_integer():
                raise ValueError(f"{key} must be a whole number")
            result[key] = int(parsed)
        elif key == "max_open_positions":
            if isinstance(value, bool):
                raise ValueError("max_open_positions must be an integer from 1 to 50")
            parsed = _number(value, key)
            if not parsed.is_integer():
                raise ValueError("max_open_positions must be a whole number")
            result[key] = int(parsed)
        elif key == "min_pattern_samples":
            if isinstance(value, bool):
                raise ValueError("min_pattern_samples must be a non-negative whole number")
            parsed = _number(value, key)
            if not parsed.is_integer():
                raise ValueError("min_pattern_samples must be a whole number")
            result[key] = int(parsed)
        elif key == "pattern_recent_window":
            if isinstance(value, bool):
                raise ValueError("pattern_recent_window must be a whole number")
            parsed = _number(value, key)
            if not parsed.is_integer():
                raise ValueError("pattern_recent_window must be a whole number")
            result[key] = int(parsed)
        elif key == "spoof_trap_event_block_count":
            if isinstance(value, bool):
                raise ValueError("spoof_trap_event_block_count must be a whole number")
            parsed = _number(value, key)
            if not parsed.is_integer():
                raise ValueError("spoof_trap_event_block_count must be a whole number")
            result[key] = int(parsed)
        elif key == "pattern_blocklist":
            if not isinstance(value, str):
                raise ValueError("pattern_blocklist must be a comma-separated string")
            if len(value) > 2_000:
                raise ValueError("pattern_blocklist is too long")
            for entry in value.split(","):
                entry = entry.strip()
                if entry and (len(entry) > 64 or any(ch.isspace() for ch in entry)):
                    raise ValueError("pattern_blocklist entries must be single pattern keys (optionally ending in *)")
            result[key] = value.strip()
        elif key in {"fingerprint_split_list", "fingerprint_blocklist"}:
            if not isinstance(value, str):
                raise ValueError(f"{key} must be a comma-separated string")
            if len(value) > 4_000:
                raise ValueError(f"{key} is too long")
            for entry in value.split(","):
                entry = entry.strip()
                if entry and (len(entry) > 128 or any(ch.isspace() for ch in entry)):
                    raise ValueError(f"{key} entries must be single fingerprints (optionally ending in *)")
            result[key] = value.strip()
        elif key in {"fingerprint_min_samples", "alert_min_n"}:
            if isinstance(value, bool):
                raise ValueError(f"{key} must be a whole number")
            parsed = _number(value, key)
            if not parsed.is_integer():
                raise ValueError(f"{key} must be a whole number")
            result[key] = int(parsed)
        elif key in {"brain_active_v1", "brain_active_v2", "brain_active_ens", "brain_c_calibration_enabled", "b3_enabled"}:
            if not isinstance(value, bool):
                raise ValueError(f"{key} must be true or false")
            result[key] = value
        elif key == "symbol_rules":
            result[key] = normalize_symbol_rules(value)
        elif key in {
            "spoof_trap_confidence_boost_pct", "spoof_trap_event_window_sec",
            "min_pattern_recent_win_rate_pct",
            "flow_reversal_imbalance_5_threshold", "flow_reversal_imbalance_20_threshold",
            "alert_min_win_rate_pct", "alert_max_drawdown_pct",
            "alert_max_block_rate_pct", "alert_min_dir_acc_pct",
        }:
            result[key] = _number(value, key)
        elif key == "venue":
            if not isinstance(value, str) or value.lower() not in {"hyperliquid", "bybit"}:
                raise ValueError("venue must be hyperliquid or bybit")
            result[key] = value.lower()
        elif key == "execution_venue":
            if not isinstance(value, str) or value.lower() not in {"paper", "bitunix", "lbank"}:
                raise ValueError("execution_venue must be paper, bitunix, or lbank")
            result[key] = value.lower()
        elif key == "margin_mode":
            if not isinstance(value, str) or value.lower() not in {"isolated", "cross"}:
                raise ValueError("margin_mode must be isolated or cross")
            result[key] = value.lower()
        elif key == "exit_mode":
            if not isinstance(value, str) or value.lower() not in {
                "hybrid", "price_trail", "flow_reversal",
            }:
                raise ValueError("exit_mode must be hybrid, price_trail, or flow_reversal")
            result[key] = value.lower()
        elif key == "bx_fill_model":
            if not isinstance(value, str) or value.lower() not in {
                "conservative", "optimistic", "exact",
            }:
                raise ValueError("bx_fill_model must be conservative, optimistic, or exact")
            result[key] = value.lower()
        elif key == "entry_order_type":
            if not isinstance(value, str) or value.lower() not in {"maker", "taker"}:
                raise ValueError("entry_order_type must be maker or taker")
            result[key] = value.lower()
        elif key == "ensemble_mode":
            if not isinstance(value, str) or value.lower() not in {"off", "and", "or", "blend"}:
                raise ValueError("ensemble_mode must be off, and, or, or blend")
            result[key] = value.lower()
        elif key == "brain_c_symbols":
            if not isinstance(value, str):
                raise ValueError("brain_c_symbols must be a comma-separated string")
            cleaned = []
            for entry in value.split(","):
                entry = entry.strip().upper()
                if not entry:
                    continue
                if not entry.isalnum() or not 1 <= len(entry) <= 16:
                    raise ValueError("brain_c_symbols entries must be plain symbol names")
                if entry not in cleaned:
                    cleaned.append(entry)
            if not cleaned or len(cleaned) > 10:
                raise ValueError("brain_c_symbols requires 1-10 unique symbols")
            result[key] = ",".join(cleaned)
        elif key == "v2_whale_addresses":
            if isinstance(value, str):
                text = value.strip()
                if len(text) > 4_000:
                    raise ValueError("v2_whale_addresses is too long")
                try:
                    parsed = json.loads(text) if text else []
                except ValueError:
                    raise ValueError("v2_whale_addresses must be a JSON list of addresses") from None
            else:
                parsed = value
            if not isinstance(parsed, list) or len(parsed) > 50:
                raise ValueError("v2_whale_addresses must be a JSON list of at most 50 addresses")
            cleaned = []
            for item in parsed:
                address = str(item).strip()
                if not address or len(address) > 64:
                    raise ValueError("v2_whale_addresses entries must be 1-64 characters")
                if address not in cleaned:
                    cleaned.append(address)
            result[key] = json.dumps(cleaned)
        elif key == "auto_enabled_persist":
            if not isinstance(value, bool):
                raise ValueError("auto_enabled_persist must be true or false")
            result[key] = value

    ranges = {
        "margin_usdt": (0.01, 1_000_000.0),
        "leverage": (1.0, 50.0),
        "tp_pct": (0.0, 50.0),  # zero means no fixed take-profit target
        "sl_pct": (0.01, 50.0),
        "trail_start_pct": (0.01, 50.0),
        "trail_distance_pct": (0.01, 50.0),
        "break_even_lock_net_pct": (0.0, 50.0),
        "loss_reduction_sec": (0.0, 86_400.0),
        "loss_reduction_factor": (0.0, 100.0),
        "cooldown_sec": (0.0, 86_400.0),
        "min_signal_confidence_pct": (50.0, 99.0),
        "max_daily_loss_usdt": (0.01, 1_000_000.0),
        "live_max_margin_usdt": (0.01, LIVE_HARD_MAX_MARGIN_USDT),
        "live_max_leverage": (1.0, LIVE_HARD_MAX_LEVERAGE),
        "live_max_daily_loss_usdt": (0.01, LIVE_HARD_MAX_DAILY_LOSS_USDT),
        "taker_fee_pct": (0.0, 5.0),
        "maker_fee_pct": (0.0, 5.0),
        "max_hold_minutes": (0.0, 1_440.0),
        "entry_maker_fee_pct": (0.0, 5.0),
        "min_pattern_net_return": (-50.0, 50.0),
        "spoof_trap_confidence_boost_pct": (0.0, 50.0),
        "spoof_trap_event_window_sec": (1.0, 3_600.0),
        "min_pattern_recent_win_rate_pct": (0.0, 100.0),
        "flow_reversal_imbalance_5_threshold": (0.01, 1.0),
        "flow_reversal_imbalance_20_threshold": (0.01, 1.0),
        "v2_spoof_max_lifetime_sec": (0.0, 600.0),
        "v2_min_wall_notional": (0.0, 1_000_000_000.0),
        "v2_armed_window_sec": (1.0, 300.0),
        "v2_flow_delta_min": (0.01, 1.0),
        "v2_imbalance_slope_min": (0.001, 1.0),
        "v2_oi_abs_pct_min": (0.0, 10.0),
        "v2_oi_price_still_pct": (0.0, 5.0),
        "v2_confirm_window_sec": (1.0, 300.0),
        "v2_confirm_break_spread_mult": (0.0, 10.0),
        "v2_sl_spread_mult": (0.1, 20.0),
        "v2_rr_ratio": (0.1, 10.0),
        "v2_min_confidence_pct": (50.0, 99.0),
        "v2_cooldown_sec": (0.0, 86_400.0),
        "v2_whale_flow_min": (0.01, 1.0),
        "hl_whale_min_notional": (1_000.0, 50_000_000.0),
        "bx_max_open_positions": (1.0, 3.0),
        "bx_cooldown_sec": (0.0, 86_400.0),
        "bx_break_even_lock_net_pct": (0.0, 5.0),
        "ensemble_v1_weight": (0.0, 1.0),
        "ensemble_v2_weight": (0.0, 1.0),
        "ensemble_min_confidence_pct": (50.0, 99.0),
        "ensemble_cooldown_sec": (0.0, 86_400.0),
        "brain_c_enabled": (0.0, 1.0),
        "brain_c_poll_sec": (5.0, 600.0),
        "brain_c_stale_sec": (10.0, 600.0),
        "brain_c_sync_window_sec": (1.0, 120.0),
        "brain_c_confirm_window_sec": (10.0, 600.0),
        "brain_c_confirm_min_score": (0.0, 1.0),
        "brain_c_partial_min_score": (0.0, 1.0),
        "brain_c_wall_ratio": (2.0, 20.0),
        "brain_c_ws_enabled": (0.0, 1.0),
        "stop_hunt_fast_move_pct": (0.02, 5.0),
        "spoof_score_penalty": (0.0, 0.5),
        "wall_min_age_sec": (0.0, 120.0),
        "brain_c_w_price_move": (0.0, 1.0),
        "brain_c_w_volume": (0.0, 1.0),
        "brain_c_w_imbalance": (0.0, 1.0),
        "brain_c_w_mark_mid": (0.0, 1.0),
        "brain_c_w_basis": (0.0, 1.0),
        "brain_c_w_funding": (0.0, 1.0),
        "brain_c_w_oi": (0.0, 1.0),
        "brain_c_group_cap": (0.1, 1.0),
        "brain_c_price_move_full_pct": (0.01, 5.0),
        "bx_enabled": (0.0, 1.0),
        "bx_wallet_initial_usdt": (10.0, 10_000_000.0),
        "bx_position_usdt": (1.0, 1_000_000.0),
        "bx_leverage": (1.0, 50.0),
        "bx_taker_fee_pct": (0.0, 5.0),
        "bx_tp_pct": (0.0, 50.0),
        "bx_sl_pct": (0.01, 50.0),
        "bx_max_hold_sec": (60.0, 604800.0),
        "bx_trailing_enabled": (0.0, 1.0),
        "bx_trail_activate_pct": (0.0, 50.0),
        "bx_trail_distance_pct": (0.05, 50.0),
        "bx_b3_max_hold_sec": (60.0, 86400.0),
        "bx_stale_quote_sec": (5.0, 600.0),
        "bx_weight_min_samples": (6.0, 10000.0),
        "bx_weight_min_batch_weight": (1.0, 1000.0),
        "bx_weight_max_step_pct": (1.0, 50.0),
        "bx_weight_alpha": (0.01, 1.0),
        "bx_weight_min_abs_diff": (0.0, 0.5),
        "bx_assumed_spread_pct": (0.0, 5.0),
        "bx_slippage_pct": (0.0, 5.0),
        "bx_maker_fee_pct": (0.0, 5.0),
        "bx_fill_confirm_bps": (0.0, 100.0),
        "b4_enabled": (0.0, 1.0),
        "b4_min_brains_agree": (1.0, 4.0),
        "b4_conflict_veto": (0.0, 1.0),
        "b4_max_age_sec": (10.0, 3600.0),
        "b4_min_confidence": (0.0, 1.0),
        "b4_agreement_bonus": (1.0, 3.0),
        "b4_single_brain_allowed": (0.0, 1.0),
        "brain_c_mark_mid_sanity_pct": (0.05, 20.0),
        "brain_c_basis_sanity_pct": (0.25, 50.0),
        "brain_c_regime_adx_trend": (5.0, 60.0),
        "brain_c_regime_atr_vol_pct": (0.05, 20.0),
        "brain_c_regime_bb_vol_pct": (0.1, 50.0),
        "brain_c_regime_spread_thin_pct": (0.005, 5.0),
        "alert_min_win_rate_pct": (0.0, 100.0),
        "alert_max_drawdown_pct": (1.0, 100.0),
        "alert_max_block_rate_pct": (0.0, 100.0),
        "alert_min_dir_acc_pct": (0.0, 100.0),
        "fingerprint_min_samples": (2, 500),
        "alert_min_n": (2, 500),
    }
    for key, (minimum, maximum) in ranges.items():
        value = float(result[key])
        if value < minimum or value > maximum:
            if key == "live_max_margin_usdt":
                raise ValueError(f"{key} must be between 0.01 and the hard LIVE cap of {maximum:g} USDT")
            if key == "live_max_leverage":
                raise ValueError(f"{key} must be between 1x and the hard LIVE cap of {maximum:g}x")
            if key == "live_max_daily_loss_usdt":
                raise ValueError(f"{key} cannot exceed the hard LIVE daily loss cap of {maximum:g} USDT")
            if key == "tp_pct":
                raise ValueError("tp_pct must be 0 (unlimited) or between 0 and 50")
            if key in {"taker_fee_pct", "maker_fee_pct", "entry_maker_fee_pct"}:
                raise ValueError(f"{key} must be between 0 and {maximum:g} percent")
            if key == "max_hold_minutes":
                raise ValueError("max_hold_minutes must be 0 (disabled) or between 1 and 1440")
            raise ValueError(f"{key} must be between {minimum:g} and {maximum:g}")
    if not 1 <= int(result["max_open_positions"]) <= 50:
        raise ValueError("max_open_positions must be between 1 and 50")
    if not 0 <= int(result["min_pattern_samples"]) <= 1_000_000:
        raise ValueError("min_pattern_samples must be between 0 and 1000000")
    if not 0 <= int(result["pattern_recent_window"]) <= 1_000:
        raise ValueError("pattern_recent_window must be between 0 and 1000")
    if not 0 <= int(result["spoof_trap_event_block_count"]) <= 1_000:
        raise ValueError("spoof_trap_event_block_count must be between 0 and 1000")
    if int(result["v2_enabled"]) not in (0, 1):
        raise ValueError("v2_enabled must be 0 or 1")
    if int(result["v2_whale_enabled"]) not in (0, 1):
        raise ValueError("v2_whale_enabled must be 0 or 1")
    for flag_key in (
        "hl_ws_enabled", "hl_live_enabled", "bitunix_force_one_way",
        "alert_sound_bitunix", "alert_sound_hyperliquid", "b4_paper_free_learning",
    ):
        if int(result[flag_key]) not in (0, 1):
            raise ValueError(f"{flag_key} must be 0 or 1")
    if not 1 <= int(result["v2_armed_min_criteria"]) <= 3:
        raise ValueError("v2_armed_min_criteria must be between 1 and 3")
    if not 2 <= int(result["v2_imbalance_slope_ticks"]) <= 20:
        raise ValueError("v2_imbalance_slope_ticks must be between 2 and 20")
    if not 1 <= int(result["v2_confirm_break_ticks"]) <= 10:
        raise ValueError("v2_confirm_break_ticks must be between 1 and 10")
    if not 0 <= int(result["v2_max_daily_trades"]) <= 100:
        raise ValueError("v2_max_daily_trades must be between 0 and 100")
    if not 1 <= int(result["v2_max_open_positions"]) <= 10:
        raise ValueError("v2_max_open_positions must be between 1 and 10")
    if not 0 <= int(result["ensemble_max_daily_trades"]) <= 100:
        raise ValueError("ensemble_max_daily_trades must be between 0 and 100")

    result["max_open_positions"] = int(result["max_open_positions"])
    result["min_pattern_samples"] = int(result["min_pattern_samples"])
    result["pattern_recent_window"] = int(result["pattern_recent_window"])
    result["spoof_trap_event_block_count"] = int(result["spoof_trap_event_block_count"])
    for key in (
        "v2_enabled", "v2_whale_enabled", "v2_armed_min_criteria",
        "v2_imbalance_slope_ticks", "v2_confirm_break_ticks",
        "v2_max_daily_trades", "v2_max_open_positions", "ensemble_max_daily_trades",
        "hl_ws_enabled", "hl_live_enabled", "bitunix_force_one_way",
        "alert_sound_bitunix", "alert_sound_hyperliquid", "b4_paper_free_learning",
        "bx_max_open_positions",
    ):
        result[key] = int(result[key])
    for key in ranges:
        result[key] = float(result[key])
    result["auto_enabled_persist"] = bool(result["auto_enabled_persist"])
    result["symbol_rules"] = normalize_symbol_rules(result.get("symbol_rules", {}))
    return result
