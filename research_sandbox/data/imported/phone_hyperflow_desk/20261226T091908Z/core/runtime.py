"""Orchestrates the stream, learning brain, paper engine, and dashboard state."""
from __future__ import annotations

import copy
import json
import math
import os
import secrets
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .alerts import AlertDispatcher
from .audit import AuditLog
from .brain_v2 import BrainV2
from .brain3_sessions import Brain3SessionManager, build_trade_closed_hook
from .bx_portfolio import BitunixPortfolio
from .brain4_meta import Brain4Meta
from .brain3_independent import Brain3Independent
from .brain_c import BrainC
from .epm import (
    PROJECT_ID as EPM_PROJECT_ID,
    EvolutionaryPatternMemory,
    evaluate_version_trigger,
    infer_whale_regime,
    normalize_market_regime,
)
from .regime_vault import RegimeWeightVault
from .wall_hunter_shadow import RawBitunixL2Tracker, WallHunterShadow
from .intel_store import IntelStore
from .db import Database
from .flow_brain import FlowBrain, spoof_trap_blocks_side, spoof_trap_sides
from .hyperliquid_stream import (
    HyperliquidStream,
    MAX_WATCHLIST_SYMBOLS,
    SOURCE_TAG,
    SYMBOL_RE,
    SYMBOLS,
)
from .hyperliquid_ws import HyperliquidWhaleWS
from .settings import (
    DEFAULT_SETTINGS,
    FEE_RATE_PER_SIDE,
    LIVE_AUTO_MIN_TRAINED_SAMPLES,
    LIVE_HARD_MAX_DAILY_LOSS_USDT,
    LIVE_HARD_MAX_LEVERAGE,
    LIVE_HARD_MAX_MARGIN_USDT,
    LIVE_HARD_MAX_OPEN_POSITIONS,
    live_unlock_enabled,
    instance_mode as resolve_instance_mode,
    validate_settings_patch,
)
from .exchanges import ExchangeError, LiveTradingLocked, make_exchange_adapter
from .whale_tracker import HyperliquidWhaleTracker, parse_address_list
from .trade_engine import (
    BREAK_EVEN_MIN_NET_MARGIN_RETURN,
    EARLY_BREAK_EVEN_LOCK_FRACTION,
    EARLY_BREAK_EVEN_TRIGGER_FRACTION,
    TradeEngine,
    TradeError,
)

# ==== RISK GUARDS / گاردهای ریسک ورود ====
# پنجره‌های مرجع STOP_HUNT با ویژگی 1m مدل گره خورده‌اند (ساختار مدل) و ثابت
# می‌مانند؛ اما «اندازه حرکت سریع» معیار سیگنالی است و از تنظیمات می‌آید:
# stop_hunt_fast_move_pct (پیش‌فرض 0.20 = بیش از 0.20% حرکت mark در یک دقیقه).
STOP_HUNT_WINDOW_SECONDS = 60.0
STOP_HUNT_MAX_REFERENCE_AGE = 90.0
STOP_HUNT_FAST_MOVE_PCT = 0.20  # default for the stop_hunt_fast_move_pct setting
LIVE_TICK_POLL_SECONDS = 2.0
LIVE_FLOW_SIGNAL_MAX_AGE_SECONDS = 15.0
BALANCE_TEST_FRESH_SECONDS = 120.0


def _market_connection_error(state: str, online: bool, detail: str) -> dict[str, str] | None:
    """Describe why market data is unavailable without disguising it as healthy."""
    if online:
        return None
    normalized = str(state or "UNKNOWN").upper()
    if normalized == "ONLINE":
        code = "MARKET_DATA_STALE"
    elif normalized in {"OFFLINE", "DEGRADED"}:
        code = "MARKET_CONNECTION_UNAVAILABLE"
    else:
        code = "MARKET_CONNECTION_PENDING"
    return {
        "code": code,
        "stage": "hyperliquid_public_info",
        "message": "Fresh Hyperliquid market data is unavailable",
        "detail": str(detail or ""),
    }


def _resolve_build_identity() -> tuple[str, str]:
    """Resolve immutable source/build identifiers without requiring Git in production."""
    git_sha = next((
        os.environ.get(name, "").strip()
        for name in ("HYPERFLOW_GIT_SHA", "GIT_SHA", "GITHUB_SHA")
        if os.environ.get(name, "").strip()
    ), "")
    if not git_sha:
        try:
            result = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=Path(__file__).resolve().parents[1],
                check=True,
                capture_output=True,
                text=True,
                timeout=1.0,
            )
            candidate = result.stdout.strip()
            if len(candidate) >= 7 and all(
                character in "0123456789abcdefABCDEF" for character in candidate
            ):
                git_sha = candidate
        except (OSError, subprocess.SubprocessError):
            pass
    git_sha = git_sha[:128] or "unknown"
    build_id = next((
        os.environ.get(name, "").strip()
        for name in ("HYPERFLOW_BUILD_ID", "BUILD_ID")
        if os.environ.get(name, "").strip()
    ), "")
    if not build_id:
        build_id = git_sha[:12] if git_sha != "unknown" else "unknown"
    return git_sha, build_id[:128]


class Runtime:
    # How long a resting post-only LIVE entry may wait for a fill before it is
    # cancelled cleanly (selftests shrink these to stay instant).
    LIVE_ENTRY_FILL_WAIT_SECONDS = 10.0
    LIVE_ENTRY_FILL_POLL_SECONDS = 0.5

    def __init__(
        self,
        db_path: str | Path = "data/hyperflow.sqlite3",
        horizon_seconds: float = 300.0,
        sample_interval: float = 8.0,
        start_balance: float = 10_000.0,
        stream: HyperliquidStream | None = None,
        audit_path: str | Path | None = None,
        allow_synthetic: bool = False,
        instance_mode: str | None = None,
    ) -> None:
        self.instance_mode = (
            resolve_instance_mode({"HYPERFLOW_INSTANCE_MODE": instance_mode})
            if instance_mode is not None else resolve_instance_mode()
        )
        self.git_sha, self.build_id = _resolve_build_identity()
        if audit_path is None:
            db_parent = Path(db_path).expanduser().parent if str(db_path) != ":memory:" else Path("data")
            audit_path = db_parent / "logs" / "hyperflow.jsonl"
        if (
            str(db_path) != ":memory:"
            and Path(db_path).expanduser().resolve() == Path(audit_path).expanduser().resolve()
        ):
            raise ValueError("HYPERFLOW_DB and HYPERFLOW_AUDIT must use separate files")
        self.db = Database(db_path)
        try:
            self.db.bind_instance_mode(self.instance_mode)
        except Exception:
            self.db.close()
            raise
        self.audit = AuditLog(audit_path)
        try:
            self.audit.bind_instance_mode(self.instance_mode)
        except Exception:
            self.db.close()
            raise
        self.allow_synthetic = bool(allow_synthetic)
        self.brain = FlowBrain(
            self.db,
            horizon_seconds=horizon_seconds,
            sample_interval=sample_interval,
        )
        self.trade_engine = TradeEngine(
            self.db, starting_balance=start_balance,
            git_sha=self.git_sha, build_id=self.build_id,
        )
        # ==== مغز سوم (Brain 3): sessionهای مشاهدهٔ بیت‌یونیکس — سایه/یادگیری ====
        # فقط مشاهده؛ هیچ تأثیری بر ترید/مغزها نیست و خرابی‌اش بی‌اثر است.
        self.b3 = Brain3SessionManager(self.db)
        # کیف مجازی مستقل بیت‌یونیکس (ارزیابی سیگنال‌ها روی قیمت Bitunix + وزن‌دهی Brain_C)
        self.bx = BitunixPortfolio(self.db)
        self.bx.weights_apply = self._apply_brain_c_weights_live
        # مغز ۴: فرادهنده/دستیار + دروازهٔ شفاف ENS — تصمیم هر سیگنال با دلیل ثبت می‌شود
        self.b4 = Brain4Meta(self.db, now_fn=time.time)
        # مغز ۳ مستقل: کشف الگوی بومیِ بیت‌یونیکس + سیگنال/معامله/یادگیریِ خودش (Path A)
        self.b3i = Brain3Independent(self.db, self.bx, now_fn=time.time)
        self.b3i.on_signal_emitted = self._b3_signal_observed_by_b4
        self.bx.on_wallet_trade_closed = self._bx_wallet_trade_closed
        # توصیه‌های فعال مغز ۴ (فقط برای سیگنال‌های آینده)
        for _rec in self.db.b4_get_recommendations(100):
            if str(_rec.get("status") or "active") == "active":
                self.b3i.add_recommendation(_rec)
        self.db.add_trade_closed_hook(build_trade_closed_hook(self.b3))
        self.db.add_trade_closed_hook(self._b4_ingest_trade_closed)
        # Phase 8: Evolutionary Pattern Memory (Shadow Mode only, default OFF via settings).
        self.epm = EvolutionaryPatternMemory(self.db, shadow_mode=True)
        self._epm_closed_count = 0
        self._epm_last_regime: dict[str, str] = {}
        self.db.add_trade_closed_hook(self._epm_ingest_trade_closed)
        if self._epm_is_enabled():
            try:
                self.epm.rebuild_if_empty()
                self.epm.sync_v1_weights_on_startup()
            except Exception as _epm_exc:
                self._epm_safe_log_error("EPM_STARTUP_ERROR", _epm_exc)
        # Phase 12: Regime Weight Vault — preserves independent learned weights & pattern stats per market regime.
        # In LIVE mode it operates in SHADOW mode only (never mutates live weights).
        self.regime_vault = RegimeWeightVault(
            self.db,
            flow_brain=self.brain,
            apply_brain_c_fn=self._apply_brain_c_weights_live,
            is_live_fn=lambda: str(self.instance_mode).upper() == "LIVE",
        )
        # Phase 13: WALL HUNTER SHADOW — Persistent Pattern Library, Fast Recall & isolated Shadow Learning.
        # Strict SHADOW/PAPER intelligence layer: never places live orders or weakens safety gates.
        self.whs = WallHunterShadow(self.db)
        self.whs_l2 = RawBitunixL2Tracker()
        self._whs_last_recall: dict[str, dict[str, Any]] = {}
        # LIVE AUTO always starts disarmed on every process restart.
        # PAPER AUTO also starts disarmed unless explicitly opted in via
        # HYPERFLOW_AUTO_PAPER_DEFAULT=1 (used by start-all-brains.sh).
        auto_paper_env = os.environ.get("HYPERFLOW_AUTO_PAPER_DEFAULT", "").strip().lower() in ("1", "true", "yes")
        self.trade_engine.set_auto_enabled(bool(self.instance_mode == "PAPER" and auto_paper_env))
        self.trade_engine.strategy_gates_tag_only = (self.instance_mode == "PAPER")
        self._live_auto_enabled = False
        self._live_auto_order_inflight = False
        self._live_auto_disabled_reason = "LIVE AUTO has not been explicitly enabled in this session"
        self._lock = threading.RLock()
        self._latest: dict[str, dict[str, Any]] = self.db.latest_ticks()
        self._predictions: dict[str, dict[str, Any]] = {}
        self._v2_predictions: dict[str, dict[str, Any]] = {}
        # Dual-brain arena: Brain_V2 is fully independent of Brain_V1 and only
        # trades its own paper portfolio (see core/brain_v2.py).
        self.alerts = AlertDispatcher(self.db.get_setting)
        self.hl_ws: HyperliquidWhaleWS | None = None
        self.brain_v2 = BrainV2(
            self.db,
            flow_provider=self._hl_flow_provider,
            whale_provider=self._whale_flow_provider,
            sweep_provider=self._hl_sweep_provider,
        )
        # Brain_C (Bitunix market intelligence): observation/reporting only.
        # Built and started explicitly via start_brain_c() (opt-in); it never
        # places orders and never touches Brain_V1/Brain_V2 logic.
        self.brain_c: BrainC | None = None
        self._brain_c_thread: threading.Thread | None = None
        self._brain_c_stop = threading.Event()
        # آخرین خروجی مغز سوم per symbol — برای snapshot لحظه کشف سیگنال و
        # کالیبراسیون (داشبورد نظارتی). فقط مشاهده؛ هیچ تأثیری بر مغزها ندارد.
        self._brain_c_latest: dict[str, dict[str, Any]] = {}
        # ==== DIGEST / دایجست مختصر-مفید (کنار لاگ کامل JSONL) ====
        self._last_digest_ts = 0.0
        self._whale_tracker: HyperliquidWhaleTracker | None = None
        self._whale_tracker_key: tuple | None = None
        self._last_signal: dict[str, tuple[float, str, str]] = {}
        self._active_risk_flags: dict[str, set[str]] = {}
        self._stream_state = "CONNECTING"
        self._stream_detail = "Waiting for first market poll"
        self._stream_updated_at = time.time()
        self._audit_failure = False
        self._audit_failure_detail = ""
        self._daily_kill_switch_observed = False
        self._closed = False
        self._close_complete = False
        self._shutdown_requested = False
        saved_watchlist = self.db.get_setting("watchlist", list(SYMBOLS))
        if not isinstance(saved_watchlist, list):
            saved_watchlist = list(SYMBOLS)
        normalized_watchlist = tuple(dict.fromkeys(
            str(item).strip().upper() for item in saved_watchlist
            if isinstance(item, str) and SYMBOL_RE.fullmatch(str(item).strip().upper())
        ))
        self._watchlist = normalized_watchlist[:MAX_WATCHLIST_SYMBOLS] or SYMBOLS
        self._exchange_test_state: dict[str, dict[str, Any]] = {}
        self._live_armed_venue: str | None = None
        self._live_reconciliation_required = bool(
            self.db.get_setting("live_reconciliation_required", False)
        )
        self._live_price_cache: dict[str, dict[str, Any]] = {}
        self._live_last_poll: dict[str, float] = {}
        self._live_close_pending: set[int] = set()
        self._live_execution_lock = threading.RLock()
        self._live_close_lock = threading.RLock()
        self._live_monitor_stop = threading.Event()
        self._live_monitor_thread: threading.Thread | None = None
        self.stream = stream or HyperliquidStream(
            self.on_market_snapshot, self.on_stream_status, symbols=self._watchlist
        )
        if stream is not None and hasattr(stream, "set_symbols"):
            try:
                stream.set_symbols(self._watchlist)
            except (TypeError, ValueError):
                pass
        self.audit_event("runtime_start", {
            "service": "hyperflow-desk",
            "source": SOURCE_TAG,
            "synthetic_data_allowed": self.allow_synthetic,
            "instance_mode": self.instance_mode,
            "database": self.db.path,
            "git_sha": self.git_sha,
            "build_id": self.build_id,
        })
        self.refresh_daily_loss_kill_switch()

    def audit_event(self, event: str, payload: Any, ts: float | None = None) -> None:
        try:
            self.audit.write(event, payload, ts=ts)
        except Exception as exc:
            detail = f"Audit persistence failure: {type(exc).__name__}: {exc}"[:280]
            with self._lock:
                self._audit_failure = True
                self._audit_failure_detail = detail
                self._stream_state = "DEGRADED"
                self._stream_detail = detail
                self._stream_updated_at = time.time()
                self._live_auto_enabled = False
                self._live_auto_disabled_reason = "Audit persistence failed; LIVE AUTO fails closed"
            print(detail, file=sys.stderr)
        # Brain_C observes emitted signals (observation only). This hook only
        # forwards a copy; Brain_A/V1/V2 behaviour is unchanged and a Brain_C
        # failure can never affect trading or the audit stream.
        if event == "signal" and self.brain_c is not None and isinstance(payload, dict):
            try:
                payload_lite = {key: value for key, value in payload.items() if key != "snapshot"}
                payload_lite.setdefault("created_ts", ts if ts is not None else time.time())
                payload_lite.setdefault("brain_id", payload.get("brain_id", "v1"))
                self.brain_c.on_signal(payload_lite)
            except Exception:
                pass
        # مغز سوم (Brain 3): با همین رویداد سیگنال، session مشاهدهٔ بیت‌یونیکس
        # باز می‌کند (انتساب قطعی به سیگنال/الگو). مستقل از brain_c؛ فقط سایه.
        if event == "signal" and isinstance(payload, dict):
            try:
                self.b3.on_signal(payload, ts=ts)
            except Exception:
                pass

    def _set_live_reconciliation_required(self, required: bool) -> None:
        selected = bool(required)
        changed = selected != self._live_reconciliation_required
        self._live_reconciliation_required = selected
        if changed or self.db.get_setting("live_reconciliation_required", None) is None:
            self.db.set_setting("live_reconciliation_required", selected)
        if selected:
            self._live_armed_venue = None

    # ------------------------------------------------------------- Brain_C

    def start_brain_c(
        self,
        feed: Any | None = None,
        hyperliquid_provider: Any | None = None,
    ) -> dict[str, Any]:
        """Start the Brain_C observation loop (opt-in via brain_c_enabled).

        Observation only: public market data, storage and reports. There is
        no order code path in Brain_C at all. ``feed``/``hyperliquid_provider``
        exist for deterministic offline selftests only.
        """
        with self._lock:
            if self.brain_c is not None:
                return {"started": False, "reason": "already running"}
            enabled = bool(self.db.get_setting("brain_c_enabled", False))
            if not enabled:
                return {"started": False, "reason": "brain_c_enabled is off"}
            symbols = [
                str(item).strip().upper()
                for item in str(self.db.get_setting("brain_c_symbols", "BTC,ETH,SOL")).split(",")
                if str(item).strip()
            ]
            config = {
                "symbols": symbols,
                "poll_sec": max(5, int(self.db.get_setting("brain_c_poll_sec", 15))),
                "stale_sec": max(10, int(self.db.get_setting("brain_c_stale_sec", 30))),
                "sync_window_sec": max(1, int(self.db.get_setting("brain_c_sync_window_sec", 5))),
                "confirm_window_sec": max(10, int(self.db.get_setting("brain_c_confirm_window_sec", 60))),
                "confirm_min_score": float(self.db.get_setting("brain_c_confirm_min_score", 0.7)),
                "partial_min_score": float(self.db.get_setting("brain_c_partial_min_score", 0.4)),
                "wall_ratio": float(self.db.get_setting("brain_c_wall_ratio", 5.0)),
                # ==== signal-criteria parameters (معیارهای سیگنالی از تنظیمات) ====
                "weights": {
                    "price_move": float(self.db.get_setting("brain_c_w_price_move", 0.28)),
                    "volume_confirm": float(self.db.get_setting("brain_c_w_volume", 0.14)),
                    "imbalance_align": float(self.db.get_setting("brain_c_w_imbalance", 0.16)),
                    "mark_mid_consistency": float(self.db.get_setting("brain_c_w_mark_mid", 0.10)),
                    "basis_behavior": float(self.db.get_setting("brain_c_w_basis", 0.12)),
                    "funding_compatible": float(self.db.get_setting("brain_c_w_funding", 0.10)),
                    "oi_compatible": float(self.db.get_setting("brain_c_w_oi", 0.10)),
                },
                "group_cap": float(self.db.get_setting("brain_c_group_cap", 0.45)),
                "price_move_full_pct": float(self.db.get_setting("brain_c_price_move_full_pct", 0.15)),
                "mark_mid_sanity_pct": float(self.db.get_setting("brain_c_mark_mid_sanity_pct", 1.0)),
                "basis_sanity_pct": float(self.db.get_setting("brain_c_basis_sanity_pct", 5.0)),
                "regime_adx_trend": float(self.db.get_setting("brain_c_regime_adx_trend", 25.0)),
                "regime_atr_vol_pct": float(self.db.get_setting("brain_c_regime_atr_vol_pct", 1.2)),
                "regime_bb_vol_pct": float(self.db.get_setting("brain_c_regime_bb_vol_pct", 3.5)),
                "regime_spread_thin_pct": float(self.db.get_setting("brain_c_regime_spread_thin_pct", 0.12)),
            }
            store_path = Path(self.db.path).resolve().parent / "brain_c_intel.sqlite3"
            store = IntelStore(store_path)
            brain = BrainC(
                store, feed=feed, hyperliquid_provider=hyperliquid_provider, config=config,
                bitunix_tick_hook=self._bitunix_tick_router,
            )
            # Experimental WebSocket stays OFF; REST polling is the validated
            # path until live verification succeeds (see core/bitunix_ws.py).
            if bool(self.db.get_setting("brain_c_ws_enabled", False)):
                self.audit_event("brain_c_ws_requested", {
                    "status": "EXPERIMENTAL_NOT_CONNECTED",
                    "note": "WS codec is experimental; REST polling remains active",
                })
            self.brain_c = brain
            self._brain_c_stop.clear()
            self._brain_c_thread = threading.Thread(
                target=self._brain_c_loop, name="brain-c-intel", daemon=True,
            )
            self._brain_c_thread.start()
            self.audit_event("brain_c_start", {
                "mode": "OBSERVE_ONLY", "symbols": symbols, "store": str(store_path),
            })
            return {"started": True, "symbols": symbols}

    def _brain_c_loop(self) -> None:
        from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError, as_completed
        brain = self.brain_c
        if brain is None:
            return
        while not self._brain_c_stop.is_set() and not self._closed:
            symbols = list(brain.config.get("symbols", []))
            if symbols:
                workers = min(4, max(1, len(symbols)))
                stale_sec = float(self.db.get_setting("bx_stale_quote_sec", 60.0) or 60.0)
                cycle_timeout = max(5.0, min(20.0, stale_sec / 3.0))

                def _poll_one(sym: str) -> tuple[str, dict[str, Any]]:
                    return sym, brain.run_cycle(sym)

                pool = ThreadPoolExecutor(max_workers=workers)
                futures = {pool.submit(_poll_one, sym): sym for sym in symbols}
                completed: set[Any] = set()
                try:
                    for fut in as_completed(futures, timeout=cycle_timeout):
                        completed.add(fut)
                        sym = futures[fut]
                        if self._brain_c_stop.is_set() or self._closed:
                            break
                        try:
                            _, output = fut.result()
                            self._brain_c_latest[str(sym).upper()] = output
                            # Phase 13+: Fast Inference recall on raw Bitunix Futures L2 deltas (SHADOW only).
                            try:
                                sym_u = str(sym).upper()
                                tick = self._latest.get(sym_u) or {}
                                ob = output.get("orderbook") or {}
                                cx = output.get("cross_exchange") or {}
                                px = output.get("price") or {}
                                whs_obs = self.whs_l2.ingest_orderbook(
                                    sym_u,
                                    ob,
                                    mid_price=float(px.get("mid") or px.get("last") or 0.0),
                                    market_regime=str(output.get("market_regime") or "UNKNOWN"),
                                    basis_pct=float(cx.get("basis_pct") or 0.0),
                                    oi_change_1m=tick.get("oi_change_1m"),
                                    oi_change_5m=tick.get("oi_change_5m"),
                                    ts=output.get("timestamp"),
                                )
                                self._whs_last_recall[sym_u] = self.whs.recognize_and_recall(
                                    whs_obs,
                                    symbol=sym_u,
                                    data_source="bitunix_futures",
                                    market_type="FUTURES",
                                    ts=output.get("timestamp"),
                                )
                            except Exception:
                                pass
                            self.audit_event("brain_c_cycle", {
                                "symbol": output.get("symbol"),
                                "market_regime": output.get("market_regime"),
                                "data_quality": output.get("data_quality"),
                                "basis_pct": (output.get("cross_exchange") or {}).get("basis_pct"),
                                "spoof_like_score": (output.get("orderbook") or {}).get("spoof_like_score"),
                                "confirmation": (output.get("confirmation") or {}).get("status"),
                                "action": output.get("action"),
                            }, ts=output.get("timestamp"))
                        except Exception as exc:
                            self.audit_event("brain_c_cycle_error", {
                                "symbol": sym, "error": f"{type(exc).__name__}: {exc}"[:200],
                            })
                    # Phase 12: update Regime Weight Vault once per cycle using consensus market regime (BTC-weighted).
                    try:
                        rv_reg = self._consensus_market_regime()
                        rv_evt = self.regime_vault.observe_regime(rv_reg, symbol="MARKET")
                        if rv_evt is not None:
                            self.audit_event("regime_vault_switch", rv_evt)
                    except Exception:
                        pass
                except FuturesTimeoutError:
                    for fut, sym in futures.items():
                        if fut not in completed:
                            self.audit_event("brain_c_cycle_error", {
                                "symbol": sym,
                                "error": f"CYCLE_TIMEOUT({cycle_timeout:.1f}s)",
                            })
                finally:
                    # Do NOT block the loop waiting for a hung symbol; let fast symbols proceed.
                    pool.shutdown(wait=False, cancel_futures=True)
            self._brain_c_stop.wait(max(2, int(brain.config.get("poll_sec", 15))))

    def _stop_brain_c(self) -> None:
        self._brain_c_stop.set()
        thread = self._brain_c_thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=10)
        self._brain_c_thread = None
        brain = self.brain_c
        self.brain_c = None
        if brain is not None:
            try:
                brain.store.close()
            except Exception:
                pass

    def refresh_daily_loss_kill_switch(self) -> dict[str, Any]:
        """Re-evaluate the isolated install's P&L and latch the appropriate cap."""
        mode = "LIVE" if self.instance_mode == "LIVE" else "PAPER"
        status = self.trade_engine.enforce_daily_loss_kill_switch(mode=mode)
        with self._lock:
            should_log = status["kill_switch_active"] and not self._daily_kill_switch_observed
            self._daily_kill_switch_observed = bool(status["kill_switch_active"])
            if self.instance_mode == "LIVE" and status["kill_switch_active"]:
                self._live_armed_venue = None
                if self._live_auto_enabled:
                    self._live_auto_enabled = False
                    self._live_auto_disabled_reason = "LIVE daily loss Kill-Switch is active"
                    self.audit_event("live_auto_disabled", {
                        "reason": self._live_auto_disabled_reason,
                        "daily_pnl_usdt": status["daily_pnl_usdt"],
                        "max_daily_loss_usdt": status["max_daily_loss_usdt"],
                    })
        if should_log:
            self.audit_event("daily_loss_kill_switch", status)
        return status

    def start(self) -> None:
        self.stream.start()
        self._ensure_hl_ws()
        if self.instance_mode == "LIVE" and self._live_monitor_thread is None:
            self._live_monitor_stop.clear()
            self._live_monitor_thread = threading.Thread(
                target=self._live_monitor_loop, name="hyperflow-live-execution-monitor", daemon=True
            )
            self._live_monitor_thread.start()

    def on_stream_status(self, state: str, detail: str) -> None:
        normalized_state = str(state).upper()
        normalized_detail = str(detail)[:300]
        auto_disabled = False
        with self._lock:
            if self._audit_failure:
                self._stream_state = "DEGRADED"
                self._stream_detail = self._audit_failure_detail
            else:
                self._stream_state = normalized_state
                self._stream_detail = normalized_detail
            self._stream_updated_at = time.time()
            if self.instance_mode == "LIVE" and normalized_state != "ONLINE" and self._live_auto_enabled:
                self._live_auto_enabled = False
                self._live_auto_disabled_reason = "Market data connection degraded; explicit re-enable is required"
                auto_disabled = True
        self.audit_event("connection_status", {
            "state": normalized_state,
            "detail": normalized_detail,
        })
        if auto_disabled:
            self.audit_event("live_auto_disabled", {
                "reason": self._live_auto_disabled_reason,
                "connection_state": normalized_state,
            })

    @property
    def symbols(self) -> tuple[str, ...]:
        return self._watchlist

    def add_symbol(self, symbol: str) -> list[str]:
        """Append an active Hyperliquid perpetual to the dashboard watchlist."""
        if self._closed or self._shutdown_requested:
            raise LiveTradingLocked("Runtime is shutting down; the watchlist cannot be changed")
        normalized = str(symbol).strip().upper()
        if not SYMBOL_RE.fullmatch(normalized):
            raise ValueError("Invalid perpetual symbol")
        if normalized in self._watchlist:
            return list(self._watchlist)
        if len(self._watchlist) >= MAX_WATCHLIST_SYMBOLS:
            raise ValueError(f"The watchlist is limited to {MAX_WATCHLIST_SYMBOLS} symbols")
        add_symbol = getattr(self.stream, "add_symbol", None)
        if not callable(add_symbol):
            raise ValueError("The market stream cannot validate new symbols right now")
        new_symbols = tuple(add_symbol(normalized))
        self._watchlist = new_symbols
        self.db.set_setting("watchlist", list(new_symbols))
        self.audit_event("watchlist_symbol_added", {"symbol": normalized, "symbols": list(new_symbols)})
        return list(new_symbols)

    def remove_symbol(self, symbol: str) -> list[str]:
        """Remove a market from the watchlist without deleting its stored history."""
        normalized = str(symbol).strip().upper()
        if not SYMBOL_RE.fullmatch(normalized):
            raise ValueError("Invalid perpetual symbol")
        with self._live_execution_lock, self._lock, self.trade_engine._entry_lock:
            if self._closed or self._shutdown_requested:
                raise LiveTradingLocked("Runtime is shutting down; the watchlist cannot be changed")
            current = self._watchlist
            if normalized not in current:
                raise ValueError(f"{normalized} is not in the active watchlist")
            if len(current) <= 1:
                raise ValueError("At least one market symbol must remain in the watchlist")
            if self.db.get_open_trades(normalized):
                raise TradeError(f"Cannot remove {normalized} while it has an open position; close it first")
            set_symbols = getattr(self.stream, "set_symbols", None)
            if not callable(set_symbols):
                raise ValueError("The market stream cannot update the active watchlist")
            new_symbols = tuple(item for item in current if item != normalized)
            set_symbols(new_symbols)
            self._watchlist = new_symbols
            self._latest.pop(normalized, None)
            self._predictions.pop(normalized, None)
            self._last_signal.pop(normalized, None)
            self._active_risk_flags.pop(normalized, None)
            self._live_price_cache.pop(normalized, None)
            self._live_last_poll.pop(normalized, None)
            self.db.set_setting("watchlist", list(new_symbols))
        self.audit_event("watchlist_symbol_removed", {
            "symbol": normalized, "symbols": list(new_symbols),
            "history_preserved": True,
        })
        return list(new_symbols)

    def request_shutdown(self, confirm_live_positions: bool = False) -> dict[str, Any]:
        """Quiesce new entries, drain in-flight LIVE execution, and audit shutdown."""
        if not isinstance(confirm_live_positions, bool):
            raise ValueError("confirm_live_positions must be true or false")
        with self._lock:
            if self._closed or self._shutdown_requested:
                raise LiveTradingLocked("Runtime shutdown is already in progress")
            self._shutdown_requested = True
            auto_was_enabled = bool(self._live_auto_enabled)
            self._live_auto_enabled = False
            self._live_auto_disabled_reason = (
                "Dashboard shutdown requested; explicitly re-enable LIVE AUTO if shutdown is cancelled"
            )
        if auto_was_enabled:
            self.audit_event("live_auto_disabled", {
                "reason": "Dashboard shutdown requested",
            })

        try:
            # Wait for any in-flight order/reconciliation before checking the
            # exchange-backed local position ledger or allowing HTTP shutdown.
            with self._live_execution_lock, self.trade_engine._entry_lock:
                open_live = [
                    trade for trade in self.db.get_open_trades()
                    if str(trade.get("mode", "")).upper() == "LIVE"
                ]
                reconciliation_unresolved = bool(
                    self._live_reconciliation_required or self._live_close_pending
                )
                requires_live_confirmation = bool(open_live or reconciliation_unresolved)
                if requires_live_confirmation and not confirm_live_positions:
                    self.audit_event("shutdown_confirmation_required", {
                        "open_live_trade_count": len(open_live),
                        "reconciliation_required": self._live_reconciliation_required,
                        "pending_live_close_count": len(self._live_close_pending),
                    })
                    raise LiveTradingLocked(
                        "LIVE positions or unresolved exchange reconciliation exist; confirm that you verified Bitunix native TP/SL and accept stopping the local monitor"
                    )
                self._live_armed_venue = None
                result = {
                    "open_live_trade_count": len(open_live),
                    "reconciliation_required": self._live_reconciliation_required,
                    "pending_live_close_count": len(self._live_close_pending),
                    "live_auto_was_enabled": auto_was_enabled,
                }
                self.audit_event("shutdown_requested", {
                    "instance_mode": self.instance_mode, **result,
                })
                return result
        except Exception:
            with self._lock:
                if not self._closed:
                    self._shutdown_requested = False
            raise

    @staticmethod
    def _position_quantity(position: dict[str, Any]) -> float:
        try:
            quantity = abs(float(position.get("qty", 0) or 0))
            return quantity if quantity == quantity and quantity != float("inf") else 0.0
        except (TypeError, ValueError, OverflowError):
            return 0.0

    @staticmethod
    def _normalize_contract_symbol(value: Any) -> str:
        key = "".join(character for character in str(value or "").upper() if character.isalnum())
        # Dashboard/watchlist symbols are base assets (BTC); Bitunix positions
        # report the USDT-margined contract (BTCUSDT). Normalize both to BTC.
        return key[:-4] if key.endswith("USDT") and len(key) > 4 else key

    def _fresh_bitunix_ticker(self, adapter: Any, symbol: str) -> dict[str, Any]:
        """Read and validate a recent Bitunix mark before using it for LIVE risk."""
        ticker = adapter.get_live_ticker(symbol)
        if not isinstance(ticker, dict):
            raise ExchangeError("Bitunix returned an invalid ticker")
        try:
            timestamp = float(ticker.get("ts") or 0.0)
            price = float(ticker.get("price") or 0.0)
            mark_raw = ticker.get("mark_price")
            mark_price = price if mark_raw in (None, "") else float(mark_raw)
        except (TypeError, ValueError, OverflowError):
            raise ExchangeError("Bitunix returned invalid ticker values") from None
        if (
            not math.isfinite(timestamp) or timestamp <= 0
            or abs(time.time() - timestamp) > 10.0
            or str(ticker.get("venue", "")).lower() != "bitunix"
            or self._normalize_contract_symbol(ticker.get("symbol"))
            != self._normalize_contract_symbol(symbol)
            or not math.isfinite(price) or price <= 0
            or not math.isfinite(mark_price) or mark_price <= 0
        ):
            raise ExchangeError("Bitunix returned a stale, invalid, or mismatched ticker")
        return {**ticker, "price": price, "mark_price": mark_price, "ts": timestamp}

    @classmethod
    def _verified_open_positions(cls, rows: Any) -> list[dict[str, Any]]:
        """Validate every non-flat exchange position; never silently drop unknown rows."""
        if not isinstance(rows, list):
            raise ExchangeError("Bitunix returned an invalid positions list")
        positions: list[dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, dict):
                raise ExchangeError("Bitunix returned a malformed position row")
            raw_qty = row.get("qty")
            try:
                quantity = float(raw_qty)
            except (TypeError, ValueError, OverflowError):
                raise ExchangeError("Bitunix returned a position without a valid quantity") from None
            if not quantity == quantity or abs(quantity) == float("inf") or quantity < 0:
                raise ExchangeError("Bitunix returned an invalid position quantity")
            if quantity == 0:
                continue
            position_id = str(row.get("positionId") or "").strip()
            symbol = cls._normalize_contract_symbol(row.get("symbol"))
            side = str(row.get("side") or "").upper()
            position_mode = str(row.get("positionMode") or "").upper()
            if not position_id or not symbol or side not in {"LONG", "SHORT"}:
                raise ExchangeError("Bitunix returned an open position without a valid ID, symbol, or side")
            if position_mode not in {"ONE_WAY", "HEDGE"}:
                raise ExchangeError("Bitunix returned an open position with an unknown position mode")
            positions.append(row)
        return positions

    def _assert_live_positions_reconciled(self, adapter: Any) -> list[dict[str, Any]]:
        try:
            exchange_positions = self._verified_open_positions(adapter.get_open_positions())
            local_trades = [
                trade for trade in self.db.get_open_trades()
                if str(trade.get("mode", "")).upper() == "LIVE"
            ]
            local_by_id: dict[str, dict[str, Any]] = {}
            for trade in local_trades:
                position_id = self._position_id(trade)
                if not position_id or position_id in local_by_id:
                    raise LiveTradingLocked("The LIVE database has a missing or duplicate Bitunix position ID")
                local_by_id[position_id] = trade
            balance = self._exchange_test_state.get("bitunix", {}).get("balance", {})
            expected_position_mode = str(
                balance.get("position_mode") if isinstance(balance, dict) else ""
            ).upper()
            exchange_by_id: dict[str, dict[str, Any]] = {}
            for position in exchange_positions:
                if expected_position_mode in {"ONE_WAY", "HEDGE"} and str(
                    position.get("positionMode") or ""
                ).upper() != expected_position_mode:
                    raise LiveTradingLocked("Bitunix position mode differs from the verified account mode")
                position_id = str(position["positionId"])
                if position_id in exchange_by_id:
                    raise LiveTradingLocked("Bitunix returned a duplicate position ID; reconcile the account manually")
                exchange_by_id[position_id] = position
            if set(exchange_by_id) != set(local_by_id):
                raise LiveTradingLocked(
                    "Bitunix open positions do not exactly match this LIVE database; reconcile before arming or opening"
                )
            for position_id, trade in local_by_id.items():
                position = exchange_by_id[position_id]
                try:
                    exchange_qty = float(position["qty"])
                    local_qty = float(trade["quantity"])
                except (TypeError, ValueError, OverflowError):
                    raise LiveTradingLocked("A LIVE position quantity is invalid; reconcile the account manually") from None
                tolerance = max(1e-12, abs(exchange_qty) * 1e-8)
                if (
                    self._normalize_contract_symbol(position.get("symbol"))
                    != self._normalize_contract_symbol(trade.get("symbol"))
                    or str(position.get("side", "")).upper() != str(trade.get("side", "")).upper()
                    or not abs(exchange_qty - local_qty) <= tolerance
                ):
                    raise LiveTradingLocked(
                        "Bitunix position ID, symbol, side, size, or verified position mode differs from the LIVE database"
                    )
            return exchange_positions
        except Exception:
            self._set_live_reconciliation_required(True)
            raise

    @staticmethod
    def _position_id(trade: dict[str, Any]) -> str | None:
        execution = (trade.get("snapshot") or {}).get("execution", {})
        value = execution.get("position_id") if isinstance(execution, dict) else None
        return str(value) if value not in (None, "") else None

    def _mark_live_trade(self, trade: dict[str, Any], price: float) -> None:
        """Refresh a LIVE mark without running exits or changing native protection."""
        try:
            quantity = float(trade["quantity"])
            entry = float(trade["entry_price"])
            mark = float(price)
        except (KeyError, TypeError, ValueError, OverflowError):
            raise TradeError("LIVE mark or position size is invalid") from None
        if not all(math.isfinite(value) and value > 0 for value in (quantity, entry, mark)):
            raise TradeError("LIVE mark or position size is invalid")
        side = str(trade.get("side", "")).upper()
        if side not in {"LONG", "SHORT"}:
            raise TradeError("LIVE position side is invalid")
        direction = 1.0 if side == "LONG" else -1.0
        fees = quantity * (entry + mark) * self.trade_engine.fee_rate_per_side("LIVE")
        unrealized = (mark - entry) * quantity * direction - fees
        self.db.update_trade_mark(
            int(trade["id"]), mark, float(trade["sl_price"]),
            float(trade["peak_price"]), bool(trade.get("break_even")),
            bool(trade.get("tp_enabled", True)), unrealized, fees,
        )

    def _refresh_live_risk_marks(self, adapter: Any) -> None:
        """Use fresh Bitunix prices for all local LIVE P&L before risk decisions."""
        trades = [
            trade for trade in self.db.get_open_trades()
            if str(trade.get("mode", "")).upper() == "LIVE"
        ]
        try:
            for trade in trades:
                symbol = str(trade["symbol"]).upper()
                ticker = self._fresh_bitunix_ticker(adapter, symbol)
                self._mark_live_trade(trade, float(ticker["price"]))
                with self._lock:
                    self._live_price_cache[symbol] = dict(ticker)
        except Exception:
            self._set_live_reconciliation_required(True)
            self._live_armed_venue = None
            raise
        self.refresh_daily_loss_kill_switch()

    def _clear_live_reconciliation_after_confirmed_close(self, adapter: Any) -> bool:
        """Clear the durable close latch only after local/exchange state matches."""
        if self._live_close_pending:
            return False
        try:
            self._assert_live_positions_reconciled(adapter)
            if adapter.get_pending_orders():
                raise LiveTradingLocked("Bitunix has pending orders after the confirmed close")
        except Exception as exc:
            self._set_live_reconciliation_required(True)
            self.audit_event("live_post_close_reconciliation_required", {
                "venue": "bitunix",
                "error": f"{type(exc).__name__}: {str(exc)[:120]}",
            })
            return False
        self._set_live_reconciliation_required(False)
        return True

    @staticmethod
    def _safe_balance(balance: dict[str, Any]) -> dict[str, Any]:
        allowed = (
            "asset", "available", "frozen", "margin", "equity",
            "cross_unrealized_pnl", "isolated_unrealized_pnl", "position_mode",
        )
        return {key: balance[key] for key in allowed if key in balance}

    def exchange_status(self, venue: str | None = None) -> dict[str, Any]:
        selected = str(venue or self.db.get_setting("execution_venue", "paper")).lower()
        if selected not in {"paper", "bitunix", "lbank"}:
            selected = "paper"
        cached = self._exchange_test_state.get(selected, {})
        checked_at = float(cached.get("checked_at") or 0.0)
        balance_age = time.time() - checked_at
        fresh = bool(
            cached.get("balance_verified")
            and 0.0 <= balance_age <= BALANCE_TEST_FRESH_SECONDS
        )
        unlocked = live_unlock_enabled()
        if selected == "paper":
            return {
                "venue": "paper", "instance_mode": self.instance_mode,
                "credentials_configured": False, "balance_verified": False,
                "armed": False, "live_unlock_required": True,
                "live_unlocked": unlocked, "live_trading_supported": False,
                "reconciliation_required": self._live_reconciliation_required,
                "note": "PAPER sends no orders to an exchange.",
                "last_test_ok": False,
            }
        adapter = make_exchange_adapter(selected)
        supported = selected == "bitunix" and self.instance_mode == "LIVE"
        if selected == "lbank":
            note = "LBank Futures prices are public/read-only; private balance tests and every LIVE order remain disabled."
        elif self.instance_mode != "LIVE":
            note = "Bitunix balance/price checks are available, but order execution requires a separate LIVE installation."
        else:
            note = "Bitunix Futures is supported; LIVE needs environment unlock, a fresh balance test, reconciliation, and dashboard arming. LIVE AUTO still needs a separate session opt-in and mature model samples."
        return {
            "venue": selected,
            "instance_mode": self.instance_mode,
            "credentials_configured": adapter.credentials_configured,
            "balance_verified": fresh,
            "balance": cached.get("balance") if fresh else None,
            "checked_at": checked_at or None,
            "armed": bool(
                self._live_armed_venue == selected and selected == "bitunix"
                and self.instance_mode == "LIVE" and unlocked and fresh
                and adapter.credentials_configured
                and not self._live_reconciliation_required
                and not self._live_close_pending
            ),
            "live_unlock_required": True,
            "live_unlocked": unlocked,
            "live_trading_supported": supported,
            "reconciliation_required": self._live_reconciliation_required,
            "note": (
                "Manual reconciliation is required after an uncertain exchange action; re-test the balance and arm only after positions and orders match."
                if self._live_reconciliation_required else note
            ),
            "last_test_ok": bool(cached.get("ok")),
            "last_error": cached.get("error"),
        }

    def live_auto_status(self, execution_status: dict[str, Any] | None = None) -> dict[str, Any]:
        """Expose the opt-in LIVE AUTO gate and the exact bounded order sizing."""
        risk = self.trade_engine.daily_loss_status(mode="LIVE")
        status = execution_status or self.exchange_status("bitunix")
        saved = self.db.get_settings(DEFAULT_SETTINGS.keys(), DEFAULT_SETTINGS)
        try:
            margin = min(
                float(saved["margin_usdt"]),
                float(saved["live_max_margin_usdt"]),
                LIVE_HARD_MAX_MARGIN_USDT,
            )
            leverage = max(1, min(
                int(math.floor(float(saved["leverage"]))),
                int(math.floor(float(saved["live_max_leverage"]))),
                LIVE_HARD_MAX_LEVERAGE,
            ))
            position_limit = max(1, min(
                int(saved["max_open_positions"]), LIVE_HARD_MAX_OPEN_POSITIONS
            ))
        except (KeyError, TypeError, ValueError, OverflowError):
            margin, leverage, position_limit = 1.0, 1, 1
        with self._lock:
            stream_state = self._stream_state
            latest_ts = max(
                (float(item.get("ts", 0)) for item in self._latest.values()), default=0.0
            )
        market_age = max(0.0, time.time() - latest_ts) if latest_ts else None
        market_online = (
            stream_state == "ONLINE" and market_age is not None and market_age <= 15.0
        )
        checks = (
            (not self._closed and not self._shutdown_requested, "Runtime is shutting down"),
            (self.instance_mode == "LIVE", "LIVE AUTO requires the separate LIVE installation"),
            (live_unlock_enabled(), "Set HYPERFLOW_LIVE_UNLOCKED=true in the LIVE process environment"),
            (str(saved.get("execution_venue", "paper")).lower() == "bitunix", "Select Bitunix Futures as execution venue"),
            (bool(status.get("armed")), "Run a fresh balance test, reconcile, and arm Bitunix LIVE"),
            (not self._live_reconciliation_required, "Bitunix reconciliation is required before AUTO can be enabled"),
            (not self._live_close_pending, "A LIVE close is still pending confirmation"),
            (not risk.get("kill_switch_active"), "LIVE daily-loss Kill-Switch is active"),
            (self.brain.update_count >= LIVE_AUTO_MIN_TRAINED_SAMPLES,
             f"At least {LIVE_AUTO_MIN_TRAINED_SAMPLES} mature training samples are required"),
            (market_online, "Live Hyperliquid market data must be fresh and online"),
        )
        ready_reason = next((reason for passed, reason in checks if not passed), None)
        enabled = bool(self._live_auto_enabled)
        order_inflight = bool(self._live_auto_order_inflight)
        if enabled and ready_reason and not order_inflight:
            self._live_auto_enabled = False
            self._live_auto_disabled_reason = ready_reason
            enabled = False
            self.audit_event("live_auto_disabled", {
                "reason": ready_reason, "source": "readiness_check",
            })
        return {
            "enabled": enabled,
            "order_inflight": order_inflight,
            "can_enable": ready_reason is None,
            "ready": ready_reason is None,
            "readiness_reason": ready_reason,
            "reason": ready_reason if order_inflight and enabled else (None if enabled else (ready_reason or self._live_auto_disabled_reason)),
            "trained_samples": int(self.brain.update_count),
            "minimum_trained_samples": LIVE_AUTO_MIN_TRAINED_SAMPLES,
            "market_data_online": market_online,
            "market_data_age_seconds": market_age,
            "venue": "bitunix" if self.instance_mode == "LIVE" else None,
            "auto_order_settings": {
                "margin_usdt": margin,
                "leverage": leverage,
                "tp_pct": float(saved.get("tp_pct", 0.0)),
                "sl_pct": float(saved.get("sl_pct", 0.0)),
                "max_open_positions": position_limit,
                "max_margin_hard_cap_usdt": LIVE_HARD_MAX_MARGIN_USDT,
                "max_leverage_hard_cap": LIVE_HARD_MAX_LEVERAGE,
                "max_daily_loss_hard_cap_usdt": LIVE_HARD_MAX_DAILY_LOSS_USDT,
                "max_open_positions_hard_cap": LIVE_HARD_MAX_OPEN_POSITIONS,
            },
        }

    def set_live_auto_enabled(
        self, enabled: bool, confirmation: str | None = None
    ) -> dict[str, Any]:
        """Enable session-only LIVE AUTO after explicit confirmation and all gates."""
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be true or false")
        with self._live_execution_lock, self.trade_engine._entry_lock:
            if self._closed or self._shutdown_requested:
                raise LiveTradingLocked("Runtime is shutting down; LIVE AUTO cannot be changed")
            if not enabled:
                was_enabled = self._live_auto_enabled
                self._live_auto_enabled = False
                self._live_auto_disabled_reason = "Disabled by operator"
                if was_enabled:
                    self.audit_event("live_auto_disabled", {
                        "reason": self._live_auto_disabled_reason,
                    })
                return self.live_auto_status()
            if confirmation != "ENABLE LIVE AUTO":
                raise LiveTradingLocked("Type ENABLE LIVE AUTO in the dashboard confirmation to activate real automatic orders")
            self.refresh_daily_loss_kill_switch()
            readiness = self.live_auto_status()
            if not readiness["can_enable"]:
                raise LiveTradingLocked(str(readiness["reason"]))
            self._live_auto_enabled = True
            self._live_auto_disabled_reason = ""
            self.audit_event("live_auto_enabled", {
                "venue": "bitunix",
                "watchlist": list(self._watchlist),
                "trained_samples": self.brain.update_count,
                "order_settings": readiness["auto_order_settings"],
                "session_only": True,
                "per_order_confirmation": False,
            })
            return self.live_auto_status()

    def market_price(self, venue: str, symbol: str) -> dict[str, Any]:
        """Fetch a fresh public futures ticker from the selected execution venue."""
        selected = str(venue).strip().lower()
        if selected not in {"bitunix", "lbank"}:
            raise ValueError("market price venue must be Bitunix or LBank")
        normalized = str(symbol).strip().upper()
        if normalized not in self._watchlist:
            raise ValueError("symbol must be in the active Hyperliquid watchlist")
        adapter = make_exchange_adapter(selected)
        ticker = adapter.get_live_ticker(normalized)
        if selected == "bitunix":
            ticker["symbol"] = normalized
        if selected == "bitunix":
            with self._lock:
                self._live_price_cache[normalized] = dict(ticker)
        return ticker

    def test_exchange_connection(self, venue: str | None = None) -> dict[str, Any]:
        with self._live_execution_lock, self.trade_engine._entry_lock:
            return self._test_exchange_connection_locked(venue)

    def _test_exchange_connection_locked(self, venue: str | None = None) -> dict[str, Any]:
        """Read account balance only; this check never submits or changes an order."""
        if self._closed or self._shutdown_requested:
            raise LiveTradingLocked("Runtime is shutting down; exchange checks are unavailable")
        if self._live_auto_enabled:
            self._live_auto_enabled = False
            self._live_auto_disabled_reason = "A balance test was requested; re-arm and explicitly re-enable LIVE AUTO"
            self.audit_event("live_auto_disabled", {"reason": self._live_auto_disabled_reason})
        selected = str(venue or self.db.get_setting("execution_venue", "paper")).lower()
        if selected not in {"bitunix", "lbank"}:
            raise ValueError("Choose Bitunix or LBank to run the read-only account test")
        if self.instance_mode != "LIVE":
            raise LiveTradingLocked("Run private balance tests only in the separate LIVE installation")
        if selected == "lbank":
            message = "LBank Futures is read-only; private balance tests and orders are disabled"
            self._exchange_test_state[selected] = {
                "ok": False, "balance_verified": False, "error": message, "checked_at": time.time(),
            }
            self._live_armed_venue = None
            raise LiveTradingLocked(message)
        adapter = make_exchange_adapter(selected)
        if not adapter.credentials_configured:
            message = (
                "Set BITUNIX_API_KEY and BITUNIX_API_SECRET in the process environment"
                if selected == "bitunix" else
                "Set LBANK_API_KEY and LBANK_API_SECRET in the process environment"
            )
            self._exchange_test_state[selected] = {
                "ok": False, "balance_verified": False, "error": message, "checked_at": time.time(),
            }
            self._live_armed_venue = None
            raise ExchangeError(message)
        try:
            # Exactly one private GET: account balance. No leverage/margin
            # mutation, order query, or order endpoint is touched here.
            balance = adapter.get_account_balance("USDT")
            safe_balance = self._safe_balance(balance)
            checked_at = time.time()
            self._exchange_test_state[selected] = {
                "ok": True, "balance_verified": True, "balance": safe_balance,
                "checked_at": checked_at,
            }
            self.audit_event("exchange_balance_verified", {
                "venue": selected, "asset": safe_balance.get("asset"),
                "available": safe_balance.get("available"), "equity": safe_balance.get("equity"),
            })
            return {"ok": True, "venue": selected, "balance": safe_balance, "checked_at": checked_at}
        except Exception as exc:
            message = str(exc)[:200]
            self._exchange_test_state[selected] = {
                "ok": False, "balance_verified": False, "error": message, "checked_at": time.time(),
            }
            self._live_armed_venue = None
            self.audit_event("exchange_balance_test_failed", {"venue": selected, "error": message})
            raise

    def arm_live(self, venue: str, enabled: bool = True) -> dict[str, Any]:
        with self._live_execution_lock, self.trade_engine._entry_lock:
            return self._arm_live_locked(venue, enabled)

    def _arm_live_locked(self, venue: str, enabled: bool = True) -> dict[str, Any]:
        if self._closed or self._shutdown_requested:
            raise LiveTradingLocked("Runtime is shutting down; LIVE cannot be armed")
        if self._live_auto_enabled:
            self._live_auto_enabled = False
            self._live_auto_disabled_reason = "LIVE arming state changed; explicitly re-enable AUTO after arming"
            self.audit_event("live_auto_disabled", {"reason": self._live_auto_disabled_reason})
        selected = str(venue).strip().lower()
        if not enabled:
            self._live_armed_venue = None
            self.audit_event("live_disarmed", {"venue": selected})
            return self.exchange_status(selected)
        # Any failed re-arm attempt must leave the entry path disarmed.
        self._live_armed_venue = None
        if self.instance_mode != "LIVE":
            raise LiveTradingLocked("LIVE arming requires a separate HYPERFLOW_INSTANCE_MODE=LIVE installation")
        if not live_unlock_enabled():
            raise LiveTradingLocked("LIVE is hard-locked; HYPERFLOW_LIVE_UNLOCKED must be true")
        if selected != "bitunix":
            raise LiveTradingLocked("Only Bitunix Futures LIVE is currently supported; LBank remains read-only")
        if self.db.get_setting("execution_venue", "paper") != selected:
            raise LiveTradingLocked("Select Bitunix as execution_venue before arming LIVE")
        status = self._exchange_test_state.get(selected, {})
        balance_age = time.time() - float(status.get("checked_at") or 0.0)
        if (
            not status.get("balance_verified")
            or balance_age < 0.0 or balance_age > BALANCE_TEST_FRESH_SECONDS
        ):
            raise LiveTradingLocked("Run a successful balance-only API test immediately before arming LIVE")
        balance = status.get("balance") if isinstance(status.get("balance"), dict) else {}
        pos_mode = str(balance.get("position_mode") or "").upper()
        if pos_mode not in {"ONE_WAY", "HEDGE"}:
            raise LiveTradingLocked("Bitunix balance test did not confirm a supported position mode")
        if bool(int(self.db.get_setting("bitunix_force_one_way", 1) or 0)) and pos_mode != "ONE_WAY":
            raise LiveTradingLocked(
                f"Bitunix live execution is locked to ONE_WAY mode (detected {pos_mode}); "
                "switch account position mode to ONE_WAY before arming LIVE."
            )
        adapter = make_exchange_adapter(selected)
        if not adapter.credentials_configured:
            raise LiveTradingLocked("Bitunix API credentials are not configured")

        self._assert_live_positions_reconciled(adapter)
        try:
            pending_orders = adapter.get_pending_orders()
        except Exception as exc:
            self._set_live_reconciliation_required(True)
            self._live_armed_venue = None
            self.audit_event("live_pending_orders_check_failed", {
                "venue": "bitunix", "error": f"{type(exc).__name__}: {str(exc)[:120]}",
            })
            raise LiveTradingLocked("Bitunix pending orders could not be verified; LIVE remains disarmed") from None
        if pending_orders:
            self._set_live_reconciliation_required(True)
            raise LiveTradingLocked("Bitunix has pending orders; cancel or reconcile them before arming")
        self._refresh_live_risk_marks(adapter)
        for trade in self.db.get_open_trades():
            if str(trade.get("mode", "")).upper() != "LIVE":
                continue
            if not self._sync_live_protection(
                trade, float(trade["sl_price"]), bool(trade.get("tp_enabled", True))
            ):
                self._set_live_reconciliation_required(True)
                raise LiveTradingLocked("Bitunix native TP/SL protection could not be verified for every open LIVE position")
        # Re-read the entire account after mark/protection work. A prior
        # uncertain close can be cleared only through this explicit operator
        # balance-test + reconciliation + re-arm path.
        verified_positions = self._assert_live_positions_reconciled(adapter)
        try:
            final_pending_orders = adapter.get_pending_orders()
        except Exception as exc:
            self._set_live_reconciliation_required(True)
            self._live_armed_venue = None
            self.audit_event("live_pending_orders_check_failed", {
                "venue": "bitunix", "phase": "final_arm_reconciliation",
                "error": f"{type(exc).__name__}: {str(exc)[:120]}",
            })
            raise LiveTradingLocked("Bitunix pending orders could not be re-verified; LIVE remains disarmed") from None
        if final_pending_orders:
            self._set_live_reconciliation_required(True)
            raise LiveTradingLocked("Bitunix has pending orders after protection verification; LIVE remains disarmed")
        risk_status = self.refresh_daily_loss_kill_switch()
        if risk_status["kill_switch_active"]:
            self._live_armed_venue = None
            raise LiveTradingLocked("LIVE daily loss Kill-Switch is active; no new entries can be armed today")
        self._live_close_pending.clear()
        self._set_live_reconciliation_required(False)
        self._live_armed_venue = selected
        self.audit_event("live_armed", {
            "venue": selected, "auto_requires_separate_explicit_opt_in": True,
            "open_position_count": len(verified_positions),
        })
        return self.exchange_status(selected)

    def _sync_live_protection(
        self, trade: dict[str, Any], stop_price: float, tp_enabled: bool
    ) -> bool:
        try:
            position_id = self._position_id(trade)
            if not position_id:
                raise ExchangeError("Local LIVE trade has no Bitunix position ID")
            adapter = make_exchange_adapter("bitunix")
            symbol = str(trade["symbol"])
            tp_price = trade.get("tp_price") if tp_enabled else None
            if tp_enabled and tp_price is None:
                raise ExchangeError("LIVE TP state is missing its price")

            def read_matching() -> list[dict[str, Any]]:
                rows = adapter.get_pending_position_tpsl(symbol, position_id)
                expected_symbol = self._normalize_contract_symbol(symbol)
                if (
                    not isinstance(rows, list)
                    or any(not isinstance(row, dict) for row in rows)
                    or any(
                        str(row.get("positionId") or "") != position_id
                        or self._normalize_contract_symbol(row.get("symbol")) != expected_symbol
                        for row in rows
                    )
                ):
                    raise ExchangeError("Bitunix returned malformed or mismatched pending TP/SL state")
                return rows

            def price_matches(actual: Any, expected: float | None) -> bool:
                if expected is None:
                    return actual in (None, "", 0, "0", 0.0)
                try:
                    value = float(actual)
                    target = float(expected)
                except (TypeError, ValueError, OverflowError):
                    return False
                return (
                    value > 0 and target > 0
                    and abs(value - target) <= max(1e-8, abs(target) * 1e-8)
                )

            def verified(rows: list[dict[str, Any]]) -> bool:
                return (
                    len(rows) == 1
                    and price_matches(rows[0].get("tpPrice"), tp_price)
                    and price_matches(rows[0].get("slPrice"), float(stop_price))
                )

            pending = read_matching()
            if len(pending) > 1:
                raise ExchangeError("Bitunix returned multiple protection orders for one position")
            if not verified(pending):
                if tp_enabled:
                    if pending:
                        adapter.modify_position_tpsl(symbol, position_id, tp_price, stop_price)
                    else:
                        adapter.place_position_tpsl(symbol, position_id, tp_price, stop_price)
                elif pending and price_matches(pending[0].get("tpPrice"), None):
                    # When TP is already absent, update only SL to avoid any
                    # protection gap while the trailing stop advances.
                    adapter.modify_position_tpsl(symbol, position_id, sl_price=stop_price)
                else:
                    # Bitunix exposes one combined order per position but no
                    # documented TP-clear field. Cancel, verify absence, then
                    # install the stop-only order; never assume cancel success.
                    for item in pending:
                        order_id = item.get("id") or item.get("orderId")
                        if not order_id:
                            raise ExchangeError("Bitunix TP/SL order has no cancellation ID")
                        adapter.cancel_position_tpsl(symbol, str(order_id))
                    absent = False
                    for attempt in range(3):
                        if not read_matching():
                            absent = True
                            break
                        if attempt < 2:
                            time.sleep(0.1)
                    if not absent:
                        raise ExchangeError("Bitunix TP/SL cancellation was not confirmed")
                    adapter.place_position_tpsl(symbol, position_id, sl_price=stop_price)

            for attempt in range(3):
                if verified(read_matching()):
                    self.audit_event("live_protection_synced", {
                        "trade_id": trade.get("id"), "venue": "bitunix",
                        "sl_price": stop_price, "tp_price": tp_price,
                        "tp_enabled": bool(tp_enabled),
                    })
                    return True
                if attempt < 2:
                    time.sleep(0.1)
            raise ExchangeError("Bitunix TP/SL state did not match the requested protective prices")
        except Exception as exc:
            self._set_live_reconciliation_required(True)
            self.audit_event("live_protection_sync_failed", {
                "trade_id": trade.get("id"), "venue": "bitunix",
                "error": f"{type(exc).__name__}: {str(exc)[:120]}",
            })
            return False

    def _close_live_position(
        self, trade: dict[str, Any], reason: str, mark_price: float | None = None,
        *, allow_reconciliation: bool = False,
    ) -> dict[str, Any] | None:
        trade_id = int(trade["id"])
        position_id = self._position_id(trade)
        symbol = str(trade["symbol"]).upper()
        if self._live_reconciliation_required and not allow_reconciliation:
            raise LiveTradingLocked(
                "LIVE close is blocked by an unresolved reconciliation latch; re-test balance, reconcile positions/orders, and re-arm before another close"
            )
        if not position_id:
            self._set_live_reconciliation_required(True)
            raise LiveTradingLocked("LIVE close requires the exact Bitunix positionId stored on the trade")
        adapter = make_exchange_adapter("bitunix")
        if not adapter.credentials_configured:
            raise LiveTradingLocked("Bitunix API credentials are not configured; LIVE close could not be sent")
        with self._live_close_lock:
            if trade_id in self._live_close_pending:
                return None
            try:
                # Reconcile by positionId across the whole account before any
                # close. A symbol-filtered lookup could make a still-open ID
                # look absent if exchange data is inconsistent.
                positions = self._verified_open_positions(adapter.get_open_positions())
            except Exception:
                self._set_live_reconciliation_required(True)
                raise
            matched = [row for row in positions if str(row.get("positionId")) == position_id]
            if not matched:
                self._live_close_pending.discard(trade_id)
                self._set_live_reconciliation_required(True)
                cached = self._live_price_cache.get(symbol, {})
                price = mark_price or cached.get("price") or trade.get("current_price")
                self.audit_event("live_position_reconciled_absent", {
                    "trade_id": trade_id, "venue": "bitunix", "reason": reason,
                    "position_id": position_id,
                    "other_exchange_positions": len(positions),
                })
                return {"confirmed": True, "positionId": position_id, "price": price, "already_closed": True}
            if len(matched) != 1:
                self._set_live_reconciliation_required(True)
                raise LiveTradingLocked("Bitunix positionId is ambiguous; refusing to send a close")
            position = matched[0]
            try:
                exchange_qty = float(position["qty"])
                local_qty = float(trade["quantity"])
            except (TypeError, ValueError, OverflowError):
                self._set_live_reconciliation_required(True)
                raise LiveTradingLocked("Bitunix position quantity is invalid; refusing to send a close") from None
            tolerance = max(1e-12, abs(exchange_qty) * 1e-8)
            if (
                self._normalize_contract_symbol(position.get("symbol"))
                != self._normalize_contract_symbol(symbol)
                or str(position.get("side", "")).upper() != str(trade.get("side", "")).upper()
                or not abs(exchange_qty - local_qty) <= tolerance
            ):
                self._set_live_reconciliation_required(True)
                raise LiveTradingLocked("Bitunix positionId, side, symbol, or size differs from the local trade; refusing to close")
            try:
                pending_orders = adapter.get_pending_orders()
            except Exception as exc:
                self._set_live_reconciliation_required(True)
                self.audit_event("live_close_pending_orders_check_failed", {
                    "trade_id": trade_id, "venue": "bitunix",
                    "error": f"{type(exc).__name__}: {str(exc)[:120]}",
                })
                raise LiveTradingLocked("Bitunix pending orders could not be verified; no close was sent") from None
            if pending_orders:
                self._set_live_reconciliation_required(True)
                raise LiveTradingLocked("Bitunix has pending orders; reconcile them before closing this LIVE position")

            self._live_close_pending.add(trade_id)
            # Persist the reconciliation latch before sending. If the process
            # dies after the exchange receives the close but before our read-back,
            # a restarted monitor must not issue the same close a second time.
            self._set_live_reconciliation_required(True)
            try:
                # Flash close takes only the exact positionId. The local row
                # remains OPEN until a follow-up read confirms it disappeared.
                adapter.close_futures_order(position_id)
                after = self._verified_open_positions(adapter.get_open_positions())
            except Exception as exc:
                self._set_live_reconciliation_required(True)
                self.audit_event("live_close_outcome_uncertain", {
                    "trade_id": trade_id, "venue": "bitunix", "reason": reason,
                    "position_id": position_id,
                    "error": f"{type(exc).__name__}: {str(exc)[:120]}",
                    "automatic_retry": False,
                })
                raise LiveTradingLocked(
                    "Bitunix close outcome is uncertain; do not retry until the positionId is reconciled"
                ) from None
            if any(str(row.get("positionId")) == position_id for row in after):
                self._set_live_reconciliation_required(True)
                self.audit_event("live_close_pending", {
                    "trade_id": trade_id, "venue": "bitunix", "reason": reason,
                    "position_id": position_id,
                })
                return None
            self._live_close_pending.discard(trade_id)
            cached = self._live_price_cache.get(symbol, {})
            price = mark_price or cached.get("price") or trade.get("current_price")
            self.audit_event("live_position_closed_at_exchange", {
                "trade_id": trade_id, "venue": "bitunix", "reason": reason,
                "position_id": position_id,
            })
            return {"confirmed": True, "positionId": position_id, "price": price}

    def _poll_live_symbol(self, symbol: str) -> None:
        with self._live_execution_lock:
            self._poll_live_symbol_locked(symbol)

    def _poll_live_symbol_locked(self, symbol: str) -> None:
        if self._live_monitor_stop.is_set():
            return
        if self.instance_mode != "LIVE" or str(self.db.get_setting("execution_venue", "paper")).lower() != "bitunix":
            return
        adapter = make_exchange_adapter("bitunix")
        if not adapter.credentials_configured:
            self._set_live_reconciliation_required(True)
            self._live_armed_venue = None
            return
        try:
            ticker = self._fresh_bitunix_ticker(adapter, symbol)
        except Exception:
            self._set_live_reconciliation_required(True)
            self._live_armed_venue = None
            raise
        ticker["symbol"] = symbol
        ticker["source"] = "bitunix_futures_rest"
        ticker["mid"] = ticker.get("price")
        ticker["mark_price"] = ticker.get("mark_price") or ticker.get("price")
        with self._lock:
            latest_flow = copy.deepcopy(self._latest.get(symbol))
        if latest_flow is not None:
            try:
                flow_age = time.time() - float(latest_flow.get("ts") or 0.0)
            except (TypeError, ValueError, OverflowError):
                flow_age = float("inf")
            if 0.0 <= flow_age <= LIVE_FLOW_SIGNAL_MAX_AGE_SECONDS:
                for field in ("imbalance_5", "imbalance_20"):
                    ticker[field] = latest_flow.get(field)
        with self._lock:
            self._live_price_cache[symbol] = dict(ticker)

        exchange_positions = self._verified_open_positions(adapter.get_open_positions())
        exchange_by_id: dict[str, dict[str, Any]] = {}
        for position in exchange_positions:
            position_id = str(position["positionId"])
            if position_id in exchange_by_id:
                self._set_live_reconciliation_required(True)
                raise LiveTradingLocked("Bitunix returned duplicate position IDs; LIVE monitor paused")
            exchange_by_id[position_id] = position
        all_local = [
            trade for trade in self.db.get_open_trades()
            if str(trade.get("mode", "")).upper() == "LIVE"
        ]
        local_by_id: dict[str, dict[str, Any]] = {}
        for trade in all_local:
            position_id = self._position_id(trade)
            if not position_id or position_id in local_by_id:
                self._set_live_reconciliation_required(True)
                raise LiveTradingLocked("LIVE database has missing or duplicate position IDs; monitor paused")
            local_by_id[position_id] = trade
        extra_ids = set(exchange_by_id) - set(local_by_id)
        missing_ids = set(local_by_id) - set(exchange_by_id)
        local_mismatch = False
        mismatched_ids: set[str] = set()
        cached_balance = self._exchange_test_state.get("bitunix", {}).get("balance", {})
        expected_position_mode = str(
            cached_balance.get("position_mode") if isinstance(cached_balance, dict) else ""
        ).upper()
        for position_id in set(local_by_id) & set(exchange_by_id):
            trade = local_by_id[position_id]
            position = exchange_by_id[position_id]
            try:
                exchange_qty = float(position["qty"])
                local_qty = float(trade["quantity"])
            except (TypeError, ValueError, OverflowError):
                local_mismatch = True
                mismatched_ids.add(position_id)
                continue
            if (
                self._normalize_contract_symbol(position.get("symbol"))
                != self._normalize_contract_symbol(trade.get("symbol"))
                or str(position.get("side", "")).upper() != str(trade.get("side", "")).upper()
                or (
                    expected_position_mode in {"ONE_WAY", "HEDGE"}
                    and str(position.get("positionMode") or "").upper() != expected_position_mode
                )
                or abs(exchange_qty - local_qty) > max(1e-12, abs(exchange_qty) * 1e-8)
            ):
                local_mismatch = True
                mismatched_ids.add(position_id)
        if extra_ids or missing_ids or local_mismatch:
            self._set_live_reconciliation_required(True)
            self.audit_event("live_account_reconciliation_required", {
                "symbol": symbol, "untracked_exchange_position_count": len(extra_ids),
                "missing_local_position_count": len(missing_ids),
                "position_mismatch": local_mismatch,
            })

        # Keep P&L current from Bitunix even while the durable latch blocks
        # mutations. Mark-only updates never change stops or submit orders.
        for position_id in (set(local_by_id) & set(exchange_by_id)) - mismatched_ids:
            trade = local_by_id[position_id]
            if self._normalize_contract_symbol(trade.get("symbol")) != self._normalize_contract_symbol(symbol):
                continue
            try:
                self._mark_live_trade(trade, float(ticker["price"]))
            except Exception:
                self._set_live_reconciliation_required(True)
                raise

        # A confirmed-absent local position is reconciled at the current Bitunix
        # mark. If the position still exists with different size/side, pause this
        # symbol rather than closing or re-sizing an ambiguous exchange position.
        for position_id in missing_ids:
            trade = local_by_id[position_id]
            if str(trade.get("symbol", "")).upper() != symbol:
                continue
            try:
                closed_trade = self.trade_engine.close_live_trade_after_ack(
                    int(trade["id"]),
                    {"confirmed": True, "price": ticker["price"]},
                    "EXCHANGE_POSITION_CLOSED",
                )
                self._live_close_pending.discard(int(trade["id"]))
                self.audit_event("trade_closed", {
                    "reason": "EXCHANGE_POSITION_CLOSED", "trade": closed_trade,
                    "pnl_estimate": True, "venue": "bitunix",
                }, ts=float(ticker.get("ts") or time.time()))
            except TradeError as exc:
                self.audit_event("live_reconciliation_failed", {
                    "trade_id": trade["id"], "error": str(exc)[:160],
                })

        try:
            pending_orders = adapter.get_pending_orders()
        except Exception as exc:
            self._set_live_reconciliation_required(True)
            self.audit_event("live_pending_orders_check_failed", {
                "symbol": symbol, "venue": "bitunix",
                "error": f"{type(exc).__name__}: {str(exc)[:120]}",
            })
            raise
        if pending_orders:
            self._set_live_reconciliation_required(True)
            self.audit_event("live_pending_orders_detected", {
                "symbol": symbol, "venue": "bitunix",
                "message": "New entries remain disarmed until pending orders are reconciled.",
            })

        # A persisted reconciliation latch represents an uncertain or mismatched
        # exchange state. Continue read-only polling and confirmed-absence
        # reconciliation, but never submit another automatic close/protection
        # mutation until the operator balance-tests and explicitly re-arms.
        reconciliation_problem = bool(extra_ids or missing_ids or local_mismatch)
        safe_to_manage = not (
            self._live_reconciliation_required
            or self._live_close_pending
            or reconciliation_problem
            or pending_orders
            or self._live_monitor_stop.is_set()
        )
        if safe_to_manage:
            def close_callback(trade: dict[str, Any], reason: str) -> dict[str, Any] | None:
                if self._live_monitor_stop.is_set():
                    return None
                return self._close_live_position(
                    trade, reason, mark_price=float(ticker["price"])
                )

            def protection_callback(
                trade: dict[str, Any], stop_price: float, tp_enabled: bool
            ) -> bool:
                if self._live_monitor_stop.is_set():
                    return False
                return self._sync_live_protection(trade, stop_price, tp_enabled)

            closed = self.trade_engine.on_tick(
                ticker, mode_filter="LIVE", close_callback=close_callback,
                stop_update_callback=protection_callback,
            )
            for trade in closed:
                self._live_close_pending.discard(int(trade["id"]))
                self.audit_event("trade_closed", {
                    "reason": trade.get("close_reason"), "trade": trade,
                    "pnl_estimate": True, "venue": "bitunix",
                }, ts=float(ticker.get("ts") or time.time()))
            if closed:
                self._clear_live_reconciliation_after_confirmed_close(adapter)
        self.refresh_daily_loss_kill_switch()

    def _live_monitor_loop(self) -> None:
        while not self._live_monitor_stop.is_set():
            try:
                open_trades = [
                    trade for trade in self.db.get_open_trades()
                    if str(trade.get("mode", "")).upper() == "LIVE"
                ]
                now = time.monotonic()
                for symbol in sorted({str(trade["symbol"]).upper() for trade in open_trades}):
                    if self._live_monitor_stop.is_set():
                        break
                    previous = self._live_last_poll.get(symbol, 0.0)
                    if now - previous < LIVE_TICK_POLL_SECONDS:
                        continue
                    self._live_last_poll[symbol] = now
                    try:
                        self._poll_live_symbol(symbol)
                    except Exception as exc:
                        self.audit_event("live_market_poll_failed", {
                            "symbol": symbol,
                            "error": f"{type(exc).__name__}: {str(exc)[:140]}",
                        })
            except Exception as exc:
                self.audit_event("live_monitor_failed", {
                    "error": f"{type(exc).__name__}: {str(exc)[:140]}",
                })
            self._live_monitor_stop.wait(0.5)

    @staticmethod
    def _oi_delta(current: Any, previous: float | None) -> float | None:
        try:
            value = float(current)
            if previous is None or previous == 0:
                return None
            return (value - previous) / previous * 100.0
        except (TypeError, ValueError, OverflowError):
            return None

    # ==== داشبورد نظارتی: هویت الگو (fingerprint) + snapshot لحظه کشف ====

    def _brain_active(self, brain_id: str) -> bool:
        """آیا این مغز فعال است؟ (توقف/ادامه مستقل از داشبورد نظارتی — BrainScope).

        توقف = فقط سیگنال/معامله همان مغز متوقف می‌شود؛ جریان داده و یادگیری
        ادامه دارد تا با ادامه، آمار و آموزش‌ها بی‌جهت قطع نشوند.
        """
        return bool(self.db.get_setting(f"brain_active_{brain_id}", True))

    def _signal_identity(
        self, symbol: str, prediction: dict[str, Any]
    ) -> tuple[str, float | None]:
        """(fingerprint الگو، امتیاز مغز سوم در لحظه کشف) برای سیگنال جدید.

        fingerprint زیرالگو را جدا می‌کند تا تغییرات جزئی رفتار (دیوار جعلی و ...)
        با آمار الگوی والد قاطی نشود؛ امتیاز مغز سوم برای یادگیری کالیبراسیونی
        («اگر با همان قیمت بیت‌یونیکس سیگنال می‌زد چه می‌شد») ثبت می‌شود.
        """
        from .pattern_fingerprint import compute_fingerprint

        features = (
            prediction.get("features") if isinstance(prediction.get("features"), dict) else {}
        )
        bc_latest = self._brain_c_latest.get(str(symbol).upper())
        regime = (bc_latest or {}).get("market_regime")
        fingerprint = compute_fingerprint(
            str(prediction.get("pattern_key", "")), features, regime
        )
        bc_score: float | None = None
        if bc_latest:
            conf = bc_latest.get("confirmation") or {}
            raw = conf.get("score")
            if raw is None:
                raw = bc_latest.get("confidence")
            try:
                bc_score = float(raw) if raw is not None else None
            except (TypeError, ValueError, OverflowError):
                bc_score = None
        return fingerprint, bc_score

    def _store_signal_snapshot(
        self,
        snapshot: dict[str, Any],
        prediction: dict[str, Any],
        brain_id: str,
        signal_id: int,
        fingerprint: str,
        bc_score: float | None,
    ) -> None:
        """ذخیره «قیمت‌ها و ویژگی‌های بازار در لحظه کشف سیگنال» (dedupe per signal)."""
        from .signal_snapshot import build_signal_snapshot
        from .calibration import calibrated_from_rows

        calibrated = None
        if bc_score is not None and bool(
            self.db.get_setting("brain_c_calibration_enabled", True)
        ):
            calibrated = calibrated_from_rows(
                self.db.calibration_rows("brain_c"), "brain_c", bc_score
            )
        payload = build_signal_snapshot(
            snapshot,
            prediction,
            brain_id,
            brain_c_latest=self._brain_c_latest.get(str(snapshot.get("symbol", "")).upper()),
            calibrated_conf=calibrated,
        )
        payload["signal_id"] = int(signal_id)
        payload["fingerprint"] = str(fingerprint or "")
        self.db.insert_signal_snapshot(payload)

    # ==== کیف مجازی بیت‌یونیکس: مسیر قیمت + بازکردن از سیگنال + وزن‌های زنده ====

    def _bitunix_tick_router(
        self,
        symbol: str,
        price: float,
        ts: float,
        mark_price: float | None = None,
        spread_pct: float | None = None,
        source: str = "bitunix_public_rest",
        quality: str = "OK",
    ) -> None:
        """هر مظنهٔ بیت‌یونیکس هم به مغز سوم (مشاهده) می‌رود هم به کیف مجازی (ارزیابی)."""
        try:
            self.b3.on_bitunix_tick(
                symbol, price, ts, mark_price=mark_price,
                spread_pct=spread_pct, source=source, quality=quality,
            )
        except Exception:
            pass
        try:
            self.bx.on_quote(symbol, price, ts, mark_price=mark_price,
                             spread_pct=spread_pct, source=source, quality=quality)
        except Exception:
            pass
        try:
            self.b4.record_price_tick("bitunix", symbol, float(price), float(ts))
        except Exception:
            pass
        try:
            self.b3i.on_bitunix_tick(
                symbol, float(price), float(ts),
                mark_price=mark_price, spread_pct=spread_pct,
                source=str(source or "bitunix_public_rest"), quality=str(quality or "OK"),
            )
        except Exception:
            pass

    @staticmethod
    def _directional_confidence(prediction: dict[str, Any], side: str) -> float:
        """Convert prediction prob_up into directional confidence for side.

        LONG -> prob_up; SHORT -> 1.0 - prob_up. Never pass raw prob_up for SHORT.
        """
        raw = prediction.get("prob_up")
        prob_up = 0.5 if raw is None else float(raw)
        if not math.isfinite(prob_up):
            prob_up = 0.5
        conf = (1.0 - prob_up) if str(side or "").upper() == "SHORT" else prob_up
        return max(0.0, min(1.0, conf))

    def _record_rejected_signal(
        self,
        signal_id: int,
        brain_id: str,
        symbol: str,
        side: str,
        confidence: float,
        pattern_key: str,
        reason: str,
        ts: float | None = None,
    ) -> None:
        """Record a blocked/rejected signal for Brain 4 observation WITHOUT opening."""
        sym = str(symbol).upper()
        sd = str(side).upper()
        why = str(reason or "ENTRY_BLOCKED")
        obs = {
            "signal_id": int(signal_id),
            "brain_id": str(brain_id),
            "symbol": sym,
            "side": sd,
            "confidence": round(float(confidence), 4),
            "pattern_key": str(pattern_key or ""),
            "state": "entry_rejected",
            "reason": why,
        }
        self.b4.record_observation(obs)
        self.audit_event("entry_rejected", {
            "signal_id": int(signal_id),
            "brain": str(brain_id),
            "symbol": sym,
            "side": sd,
            "reason": why,
            "confidence": round(float(confidence), 4),
            "pattern_key": str(pattern_key or ""),
        }, ts=ts)
        self.audit_event("meta_observation_recorded", {
            "signal_id": int(signal_id),
            "brain": str(brain_id),
            "symbol": sym,
            "side": sd,
            "state": "entry_rejected",
            "reason": why,
            "confidence": round(float(confidence), 4),
            "permission_to_open": False,
        }, ts=ts)
        self.audit_event("b4_decision", {
            "signal_id": int(signal_id),
            "brain": str(brain_id),
            "action": "OBSERVE_ONLY",
            "agreement_type": "entry_rejected",
            "reason": f"entry rejected ({why}): observed only, not eligible to open",
        }, ts=ts)

    def _bx_open_from_signal(
        self, signal_id: int, brain_id: str, symbol: str, side: str,
        probability: float | None, pattern_key: str,
        *, entry_blocked: bool = False, block_reason: str | None = None,
    ) -> None:
        """برای هر سیگنال مجاز (غیرمسدود): قضاوت مغز ۴ (شفاف) + ارزیابی مجازی روی بیت‌یونیکس.

        probability باید اطمینان جهتی باشد (برای SHORT قبلاً 1 - prob_up شده).
        کیف ENS — هر معامله برچسب کامل دارد: کدام مغز، کدام الگو، آیا توافق چندمغز.
        وتو/ضعف مغز ۴ = SKIP صادقانه با دلیل (هرگز سکوت).
        """
        try:
            if signal_id is None or side not in ("LONG", "SHORT"):
                return
            if entry_blocked:
                self._record_rejected_signal(
                    int(signal_id), str(brain_id), symbol, side,
                    float(probability if probability is not None else 0.5),
                    str(pattern_key or ""), str(block_reason or "ENTRY_BLOCKED"),
                )
                return
            symbol = str(symbol).upper()
            recent: list = []
            try:
                # B4 needs only the latest 50 signals.  Do not decode the
                # complete signal history (including snapshot JSON) on every
                # paper opening; reverse the bounded DESC query for chronology.
                raw_recent = list(reversed(self.db.get_signals(50, symbol)))
                for row in raw_recent:
                    row_copy = dict(row)
                    row_side = str(row_copy.get("side") or "").upper()
                    row_p = row_copy.get("probability")
                    if row_p is not None and row_side in ("LONG", "SHORT"):
                        try:
                            p_val = float(row_p)
                            row_copy["probability"] = (1.0 - p_val) if row_side == "SHORT" else p_val
                        except (TypeError, ValueError, OverflowError):
                            pass
                    recent.append(row_copy)
            except Exception:
                recent = []
            decision = self.b4.evaluate(
                symbol=symbol, side=side, probability=probability,
                brain_id=str(brain_id), pattern_key=str(pattern_key or ""),
                ts=time.time(), recent=recent,
            )
            if decision.get("action") == "VETO":
                skip_reason = f"B4_{str(decision.get('agreement_type') or '').upper()}"
                self.bx.skip_with_reason(
                    signal_id=int(signal_id), brain_id=str(brain_id),
                    symbol=symbol, side=side,
                    pattern_key=str(pattern_key or ""), probability=probability,
                    reason=skip_reason,
                    wallet_id="ENS",
                    evidence={"b4": {k: decision.get(k) for k in
                                     ("agreement_type", "reason", "confidence", "brain_ids", "members")}},
                )
                self.audit_event("b4_decision", {
                    "signal_id": signal_id, "action": "VETO",
                    "agreement_type": decision.get("agreement_type"),
                    "reason": decision.get("reason"),
                })
                self.audit_event("paper_opening_skipped", {
                    "signal_id": int(signal_id), "brain": str(brain_id),
                    "wallet_id": "ENS", "symbol": symbol, "side": side,
                    "reason": skip_reason,
                })
                return
            bc_latest = self._brain_c_latest.get(symbol) or {}
            conf = bc_latest.get("confirmation") or {}
            det = conf.get("details") if isinstance(conf.get("details"), dict) else {}
            if not det and bc_latest:
                # Derive strictly real entry-time criteria from live Brain_C state (never fabricates oi_compatible)
                ob = bc_latest.get("orderbook") or {}
                cx = bc_latest.get("cross_exchange") or {}
                tf = bc_latest.get("trade_flow") or {}
                sign = 1.0 if side == "LONG" else -1.0
                imb = ob.get("imbalance")
                bv = float(tf.get("buy_volume") or 0.0)
                sv = float(tf.get("sell_volume") or 0.0)
                tot_v = bv + sv
                vol_c = max(0.0, min(1.0, ((bv / tot_v if side == "LONG" else sv / tot_v) - 0.5) * 2.0)) if tot_v > 0 else None
                imb_c = max(0.0, min(1.0, (float(imb) * sign + 0.2) / 0.7)) if imb is not None else None
                mb = cx.get("mark_basis_pct")
                mm_c = (1.0 if abs(float(mb)) < 0.05 else max(0.0, 1.0 - abs(float(mb)) * 2.0)) if mb is not None else None
                bp = cx.get("basis_pct")
                bas_c = max(0.0, min(1.0, 0.5 - float(bp) * sign * 0.5)) if bp is not None else None
                fc = cx.get("funding_bitunix_pct")
                fun_c = (0.6 if (float(fc) * sign) <= 0 else 0.4) if fc is not None else None
                # price_move only populated when mark_basis/mid price move is present; otherwise leave None
                det_real = {
                    "price_move": round(max(0.0, min(1.0, 0.5 + (float(imb) * sign * 0.5))), 3) if imb is not None else None,
                    "volume_confirm": round(vol_c, 3) if vol_c is not None else None,
                    "imbalance_align": round(imb_c, 3) if imb_c is not None else None,
                    "mark_mid_consistency": round(mm_c, 3) if mm_c is not None else None,
                    "basis_behavior": round(bas_c, 3) if bas_c is not None else None,
                    "funding_compatible": round(fun_c, 3) if fun_c is not None else None,
                    "oi_compatible": None,
                    "criteria_source": "runtime_entry_bc_latest",
                }
                if any(det_real.get(k) is not None for k in ("volume_confirm", "imbalance_align", "mark_mid_consistency", "basis_behavior", "funding_compatible")):
                    det = det_real
            criteria = {
                "score": conf.get("score"),
                "details": det or {},
                "market_regime": bc_latest.get("market_regime"),
            }
            # Pre-check SYMBOL_ALREADY_OPEN before emitting paper_opening_attempted
            # so repeated signals on an already-open ENS symbol do not waste attempts.
            open_ens = [
                t for t in self.db.bx_get_open_trades()
                if str(t.get("wallet_id") or "ENS").upper() == "ENS"
            ]
            if any(str(t.get("symbol") or "").upper() == symbol for t in open_ens):
                self.bx.skip_with_reason(
                    signal_id=int(signal_id), brain_id=str(brain_id),
                    symbol=symbol, side=side,
                    pattern_key=str(pattern_key or ""), probability=probability,
                    reason="SYMBOL_ALREADY_OPEN",
                    wallet_id="ENS",
                    evidence={"b4": {k: decision.get(k) for k in
                                     ("agreement_type", "reason", "confidence", "brain_ids", "members")}},
                )
                self.audit_event("paper_opening_skipped", {
                    "signal_id": int(signal_id), "brain": str(brain_id),
                    "wallet_id": "ENS", "symbol": symbol, "side": side,
                    "reason": "SYMBOL_ALREADY_OPEN",
                })
                return
            self.audit_event("paper_opening_attempted", {
                "signal_id": int(signal_id), "brain": str(brain_id),
                "wallet_id": "ENS", "symbol": symbol, "side": side,
                "agreement_type": decision.get("agreement_type"),
            })
            self.bx.open_from_signal(
                signal_id=int(signal_id), brain_id=str(brain_id),
                symbol=symbol, side=str(side),
                probability=probability, pattern_key=str(pattern_key or ""),
                criteria=criteria,
                bc_score=(float(conf["score"]) if conf.get("score") is not None else None),
                wallet_id="ENS",
                brain_ids=list(decision.get("brain_ids") or [str(brain_id)]),
                is_multi_brain=bool(decision.get("is_multi_brain")),
                agreement_type=str(decision.get("agreement_type") or "single"),
                evidence={"b4": {k: decision.get(k) for k in
                                 ("agreement_type", "reason", "confidence", "brain_ids", "members")}},
            )
            bx_row = next(
                (t for t in self.db.bx_get_trades(10, None, None, "ENS")
                 if int(t.get("signal_id") or -1) == int(signal_id)),
                None,
            )
            if bx_row and str(bx_row.get("status") or "").upper() in ("OPEN", "CLOSED"):
                self.audit_event("paper_opened", {
                    "signal_id": int(signal_id), "brain": str(brain_id),
                    "wallet_id": "ENS", "symbol": symbol, "side": side,
                    "trade_id": bx_row.get("id"),
                })
            else:
                self.audit_event("paper_opening_skipped", {
                    "signal_id": int(signal_id), "brain": str(brain_id),
                    "wallet_id": "ENS", "symbol": symbol, "side": side,
                    "reason": (bx_row.get("skip_reason") if bx_row else "BX_NOT_OPENED"),
                })
            self.audit_event("b4_decision", {
                "signal_id": signal_id, "action": "OPEN",
                "agreement_type": decision.get("agreement_type"),
                "reason": decision.get("reason"),
            })
        except Exception as exc:
            self.audit_event("bx_open_error", {"signal_id": signal_id, "error": str(exc)})

    def _b3_signal_observed_by_b4(self, signal_row: dict) -> None:
        """مغز ۴ هر سیگنالِ مغز ۳ را با اسنپ‌شات هایپرلیکوئیدِ همان لحظه مشاهده می‌کند.

        قانون زمان: نزدیک‌ترین اسنپ‌شاتِ معتبرِ گذشته/همان لحظه؛ اگر نیست = MISSING
        صادقانه (هرگز قیمتِ بعدی جایگزین نمی‌شود — ضد نگاه به آینده).
        """
        try:
            sym = str(signal_row.get("symbol") or "").upper()
            ts_gen = float(signal_row.get("ts_generated") or 0.0)
            hl = self._latest.get(sym) or {}
            hl_ts = float(hl.get("ts") or 0.0)
            if hl and hl_ts and hl_ts <= ts_gen + 1.0:
                snap = {k: hl.get(k) for k in
                        ("symbol", "ts", "mark_price", "mid", "source", "quality")}
                status = "OK_NEAREST"
            elif hl:
                snap = {}
                status = "MISSING"  # اسنپ‌شاتِ بعدی — هرگز جایگزین نمی‌شود
            else:
                snap, status = {}, "MISSING"
            refs = []
            try:
                # Apply the event-time cutoff in SQLite, not after loading all
                # signals.  Reverse DESC rows to retain chronological refs.
                for sig in reversed(self.db.get_signals(10, sym, before_ts=ts_gen + 1.0)):
                    refs.append({
                        "signal_id": sig.get("id"), "brain_id": sig.get("brain_id"),
                        "pattern_key": sig.get("pattern_key"), "ts": sig.get("ts"),
                    })
            except Exception:
                refs = []
            self.b4.observe_b3_signal(signal_row, snap, status, refs[-5:])
        except Exception:
            pass

    def _b4_ingest_trade_closed(self, trade: dict[str, Any]) -> None:
        """Automatic Phase 5 EdgeBank ingestion when a PAPER/LIVE trade closes."""
        try:
            net_pct = trade.get("realized_pnl_pct")
            if net_pct is None:
                return
            sym = str(trade.get("symbol") or "").upper()
            bc = self._brain_c_latest.get(sym) or {}
            self.b4.record_outcome({
                "outcome_ts": float(trade.get("closed_at") or time.time()),
                "brain_id": str(trade.get("brain_id") or "v1").lower(),
                "symbol": sym,
                "side": str(trade.get("side") or "").upper(),
                "pattern_key": str(trade.get("pattern_key") or "UNKNOWN"),
                "market_regime": str(bc.get("market_regime") or "UNKNOWN"),
                "net_return_after_fees_pct": float(net_pct),
                "outcome": float(net_pct),
                "source_mode": "LIVE" if str(trade.get("mode") or "").upper() == "LIVE" else "PAPER",
                "source_ref": f"trades:{trade.get('id')}" if trade.get("id") is not None else None,
            })
        except Exception:
            pass

    def _epm_is_enabled(self) -> bool:
        try:
            return bool(self.db.get_setting("epm_enabled", DEFAULT_SETTINGS.get("epm_enabled", False)))
        except Exception:
            return False

    def _epm_safe_log_error(self, event_type: str, exc: Exception, pattern_key: str | None = None) -> None:
        try:
            self.db.epm_log_event(
                event_type,
                pattern_key=pattern_key,
                details={"error": f"{type(exc).__name__}: {exc}"},
            )
        except Exception:
            try:
                self.audit_event("epm_error", {"event_type": event_type, "error": f"{type(exc).__name__}: {exc}"})
            except Exception:
                pass

    def _epm_active_version_id(self, pattern_key: str) -> str:
        try:
            versions = self.db.epm_list_versions(pattern_key=pattern_key)
            active = next((v for v in versions if v.get("is_active")), None)
            if active:
                return str(active["version_id"])
            if versions:
                return str(versions[-1]["version_id"])
        except Exception:
            pass
        return "unversioned"

    def _epm_run_trigger_check(self, pattern_key: str, market_regime: str, as_of_ts: float) -> None:
        """Hook 2 (background): evaluate trigger every N closed trades; never sets active or recommends."""
        try:
            if not self._epm_is_enabled():
                return
            outs = self.db.epm_query_outcomes_before(pattern_key=pattern_key, as_of_ts=as_of_ts + 1e-6)
            rets = [float(o["net_return_pct"]) for o in outs]
            trig = evaluate_version_trigger(rets)
            if trig.get("trigger") in ("PROFIT", "DECLINE"):
                saved = self.db.get_setting("flow_brain_weights_300s")
                weights = dict(saved.get("weights") or {}) if isinstance(saved, dict) else {}
                bias = float(saved.get("bias") or 0.0) if isinstance(saved, dict) else 0.0
                self.epm.create_version_snapshot(
                    pattern_key=pattern_key,
                    brain_id="v1",
                    weights={**weights, "bias": bias},
                    training_state={"updates": int(saved.get("updates") or 0)} if isinstance(saved, dict) else {},
                    market_regime=market_regime,
                    whale_regime="UNKNOWN",
                    snapshot_type=str(trig["trigger"]),
                    trigger_reason=str(trig.get("reason") or ""),
                    status="UNVALIDATED",
                    set_active=False,
                    recommended_for_b4_review=False,
                    oos_metrics=None,
                )
        except Exception as exc:
            self._epm_safe_log_error("EPM_TRIGGER_ERROR", exc, pattern_key=pattern_key)

    def _epm_run_rank(self, pattern_key: str, market_regime: str, as_of_ts: float, reason: str) -> None:
        """Hook 3 (background): shadow-mode version ranking recorded to epm_audit_log (no action)."""
        try:
            if not self._epm_is_enabled():
                return
            ranked = self.epm.rank_versions(
                pattern_key, market_regime=market_regime, whale_regime="UNKNOWN", as_of_ts=as_of_ts + 1e-6
            )
            mig_id = f"epm-rank-{int(as_of_ts)}-{self._epm_closed_count}"
            self.db.epm_log_event(
                "SHADOW_RANK",
                migration_id=mig_id,
                pattern_key=pattern_key,
                version_id=ranked.get("recommended_for_b4_review"),
                details={"reason": reason, "candidates_n": len(ranked.get("candidates") or []), "decision_authority": "PROPOSE_ONLY"},
                ts=as_of_ts,
            )
        except Exception as exc:
            self._epm_safe_log_error("EPM_RANK_ERROR", exc, pattern_key=pattern_key)

    def _epm_schedule_background_checks(self, pattern_key: str, market_regime: str, outcome_ts: float) -> None:
        if not self._epm_is_enabled():
            return
        self._epm_closed_count += 1
        cnt = self._epm_closed_count
        trig_every = max(1, int(self.db.get_setting("epm_trigger_check_every_n", DEFAULT_SETTINGS.get("epm_trigger_check_every_n", 10)) or 10))
        rank_every = max(1, int(self.db.get_setting("epm_rank_every_n", DEFAULT_SETTINGS.get("epm_rank_every_n", 30)) or 30))
        norm_reg = normalize_market_regime(market_regime)
        prev_reg = self._epm_last_regime.get(pattern_key)
        regime_changed = prev_reg is not None and norm_reg != prev_reg
        self._epm_last_regime[pattern_key] = norm_reg
        do_trig = (cnt % trig_every == 0)
        do_rank = (cnt % rank_every == 0) or regime_changed
        if not do_trig and not do_rank:
            return

        def _worker() -> None:
            if do_trig:
                self._epm_run_trigger_check(pattern_key, norm_reg, outcome_ts)
            if do_rank:
                self._epm_run_rank(pattern_key, norm_reg, outcome_ts, "REGIME_CHANGE" if regime_changed else "PERIODIC_N")

        t = threading.Thread(target=_worker, name="epm-shadow", daemon=True)
        t.start()

    def _epm_ingest_trade_closed(self, trade: dict[str, Any]) -> None:
        """Hook 1: record closed trade outcome into EPM (Shadow Mode, never breaks trade flow)."""
        try:
            if not self._epm_is_enabled():
                return
            net_pct = trade.get("realized_pnl_pct")
            if net_pct is None:
                return
            sym = str(trade.get("symbol") or "").upper()
            pk = str(trade.get("pattern_key") or "UNKNOWN")
            bc = self._brain_c_latest.get(sym) or {}
            tick = self._latest.get(sym) or {}
            m_reg = normalize_market_regime(bc.get("market_regime"))
            w_reg = infer_whale_regime({
                "spoof_like_score": (bc.get("orderbook") or {}).get("spoof_like_score"),
                "imbalance_5": tick.get("imbalance_5"),
                "oi_change_1m": tick.get("oi_change_1m"),
                "oi_change_5m": tick.get("oi_change_5m"),
            }, db=self.db)
            ct = float(trade.get("closed_at") or time.time())
            et = float(trade.get("opened_at") or ct)
            if ct < et:
                et = ct
            bid = str(trade.get("brain_id") or "v1").lower()
            ver = self._epm_active_version_id(pk)
            oid = f"trades:{trade.get('id')}" if trade.get("id") is not None else f"trades:{sym}:{ct}:{pk}"
            self.epm.record_outcome({
                "brain_id": bid,
                "project_id": EPM_PROJECT_ID,
                "source_exchange": "HYPERLIQUID",
                "target_exchange": "BITUNIX",
                "source_mode": "LIVE" if str(trade.get("mode") or "").upper() == "LIVE" else "PAPER",
                "signal_id": str(trade.get("signal_id") or oid),
                "pattern_id": pk,
                "pattern_key": pk,
                "pattern_version": ver,
                "parent_version_id": None,
                "outcome_id": oid,
                "outcome_exchange": "BITUNIX",
                "signal_ts": float(trade.get("ts") or et),
                "entry_ts": et,
                "outcome_ts": ct,
                "as_of_ts": ct,
                "market_regime": m_reg,
                "whale_regime": w_reg,
                "fees_pct": float(trade.get("fees_final") or 0.0),
                "slippage_pct": 0.0,
                "funding_pct": 0.0,
                "net_return_pct": float(net_pct),
                "feedback_owner": bid,
            })
            self._epm_schedule_background_checks(pk, m_reg, ct)
        except Exception as exc:
            self._epm_safe_log_error("EPM_INGEST_ERROR", exc, pattern_key=str(trade.get("pattern_key") or "UNKNOWN"))

    def _consensus_market_regime(self) -> str:
        """Phase 12: derive a single stable market regime across Brain_C outputs (BTC tie-breaker)."""
        counts: dict[str, int] = {}
        btc_reg = "UNKNOWN"
        for sym, row in (self._brain_c_latest or {}).items():
            reg = normalize_market_regime((row or {}).get("market_regime"))
            if reg == "UNKNOWN":
                continue
            counts[reg] = counts.get(reg, 0) + 1
            if str(sym).upper() == "BTC":
                btc_reg = reg
        if not counts:
            return "UNKNOWN"
        # Majority vote; tie broken by BTC (market leader)
        top_count = max(counts.values())
        leaders = [r for r, c in counts.items() if c == top_count]
        if len(leaders) == 1:
            return leaders[0]
        if btc_reg in leaders:
            return btc_reg
        return sorted(leaders)[0]

    def _epm_ingest_bx_trade_closed(self, trade: dict[str, Any], net_pct: float, market_regime: str) -> None:
        """Hook 1 (bx_trades): record closed Bitunix paper wallet trade into EPM (Shadow Mode)."""
        try:
            if not self._epm_is_enabled():
                return
            sym = str(trade.get("symbol") or "").upper()
            bc = self._brain_c_latest.get(sym) or {}
            tick = self._latest.get(sym) or {}
            pk = str(trade.get("pattern_key") or "UNKNOWN")
            # Phase 12: fallback to live Brain_C regime when criteria_json omitted market_regime,
            # and compute real whale_regime instead of hardcoded "UNKNOWN".
            m_reg = normalize_market_regime(market_regime)
            if m_reg == "UNKNOWN":
                m_reg = normalize_market_regime(bc.get("market_regime"))
            w_reg = infer_whale_regime({
                "spoof_like_score": (bc.get("orderbook") or {}).get("spoof_like_score"),
                "imbalance_5": tick.get("imbalance_5"),
                "oi_change_1m": tick.get("oi_change_1m"),
                "oi_change_5m": tick.get("oi_change_5m"),
            }, db=self.db)
            ct = float(trade.get("exit_ts") or time.time())
            et = float(trade.get("entry_ts") or ct)
            if ct < et:
                et = ct
            bid = str(trade.get("brain_id") or "v1").lower()
            ver = self._epm_active_version_id(pk)
            oid = f"bx_trades:{trade.get('id')}" if trade.get("id") is not None else f"bx:{ct}:{pk}"
            self.epm.record_outcome({
                "brain_id": bid,
                "project_id": EPM_PROJECT_ID,
                "source_exchange": "HYPERLIQUID",
                "target_exchange": "BITUNIX",
                "source_mode": "PAPER",
                "signal_id": str(trade.get("signal_id") or oid),
                "pattern_id": pk,
                "pattern_key": pk,
                "pattern_version": ver,
                "parent_version_id": None,
                "outcome_id": oid,
                "outcome_exchange": "BITUNIX",
                "signal_ts": et,
                "entry_ts": et,
                "outcome_ts": ct,
                "as_of_ts": ct,
                "market_regime": m_reg,
                "whale_regime": w_reg,
                "fees_pct": float(trade.get("fee_pct") or 0.0),
                "slippage_pct": float(trade.get("slippage_pct") or 0.0),
                "funding_pct": 0.0,
                "net_return_pct": float(net_pct),
                "feedback_owner": bid,
            })
            self._epm_schedule_background_checks(pk, m_reg, ct)
        except Exception as exc:
            self._epm_safe_log_error("EPM_BX_INGEST_ERROR", exc, pattern_key=str(trade.get("pattern_key") or "UNKNOWN"))

    def _bx_wallet_trade_closed(self, trade: dict) -> None:
        """مالکیت یادگیری: کیف B3 → مغز ۳ (فقط خودش)؛ کیف ENS → تحلیل فرادهندهٔ مغز ۴."""
        try:
            net_pct = trade.get("net_pnl_pct")
            if net_pct is None:
                margin = float(trade.get("position_usdt") or 0.0)
                lev = float(trade.get("leverage") or 1.0)
                pnl = trade.get("net_pnl")
                if pnl is not None and margin * lev > 0:
                    net_pct = float(pnl) / (margin * lev) * 100.0
            if net_pct is not None:
                try:
                    crit = json.loads(trade.get("criteria_json") or "{}")
                except (TypeError, ValueError):
                    crit = {}
                sym_u = str(trade.get("symbol") or "").upper()
                resolved_reg = normalize_market_regime(crit.get("market_regime"))
                if resolved_reg == "UNKNOWN":
                    resolved_reg = normalize_market_regime((self._brain_c_latest.get(sym_u) or {}).get("market_regime"))
                self.b4.record_outcome({
                    "outcome_ts": float(trade.get("exit_ts") or time.time()),
                    "brain_id": str(trade.get("brain_id") or "v1").lower(),
                    "symbol": sym_u,
                    "side": str(trade.get("side") or "").upper(),
                    "pattern_key": str(trade.get("pattern_key") or "UNKNOWN"),
                    "market_regime": resolved_reg,
                    "net_return_after_fees_pct": float(net_pct),
                    "outcome": trade.get("outcome"),
                    "source_mode": "PAPER",
                    "source_ref": f"bx_trades:{trade.get('id')}" if trade.get("id") is not None else None,
                })
                self._epm_ingest_bx_trade_closed(trade, float(net_pct), resolved_reg)
                # Phase 13+: append real Bitunix Futures closed outcome to permanent WHS history (never deletes losers).
                # IMPORTANT: Never pollute whs_outcomes with raw FlowBrain/B3 pattern_keys when WHS returned UNKNOWN/CONFLICT!
                try:
                    last_rec = (getattr(self, "_whs_last_recall", {}) or {}).get(sym_u) or {}
                    rec_status = str(last_rec.get("status") or "")
                    whs_pid = last_rec.get("pattern_id") or last_rec.get("shadow_candidate_id")
                    if not whs_pid or rec_status in ("UNKNOWN_REGIME_NO_MATCH", "CONFLICT"):
                        self.db.whs_log_event({
                            "ts": float(trade.get("exit_ts") or time.time()),
                            "event_type": "LIVE_OUTCOME_UNMATCHED_PRESERVED",
                            "symbol": sym_u,
                            "confidence": float(last_rec.get("confidence") or 0.0),
                            "decision": str(last_rec.get("decision") or "NO_TRADE"),
                            "reason": rec_status or "no_whs_pattern_id_at_recall",
                            "details": {
                                "bx_trade_id": trade.get("id"),
                                "raw_pattern_key": trade.get("pattern_key"),
                                "market_regime": resolved_reg,
                                "net_pnl_pct": float(net_pct),
                                "exit_reason": trade.get("exit_reason"),
                            },
                        })
                    else:
                        margin_f = float(trade.get("position_usdt") or 0.0)
                        lev_f = float(trade.get("leverage") or 1.0)
                        notional = margin_f * lev_f
                        gross_pct = (float(trade.get("gross_pnl") or 0.0) / notional * 100.0) if notional > 0 else float(net_pct)
                        fee_pct = (float(trade.get("fee") or 0.0) / notional * 100.0) if notional > 0 else float(trade.get("fee_pct") or 0.0)
                        recorded = self.whs.record_outcome({
                            "outcome_uid": f"bx_trades:{trade.get('id')}" if trade.get("id") is not None else f"bx:{trade.get('exit_ts')}:{whs_pid}",
                            "pattern_id": whs_pid,
                            "version_id": last_rec.get("version_id"),
                            "symbol": sym_u,
                            "side": str(trade.get("side") or "").upper(),
                            "market_regime": resolved_reg,
                            "whale_regime": str(((self._brain_c_latest.get(sym_u) or {}).get("whale_regime")) or "UNKNOWN"),
                            "source_exchange": "BITUNIX",
                            "market_type": "FUTURES",
                            "data_source": "bitunix_futures",
                            "entry_ts": float(trade.get("entry_ts") or time.time()),
                            "outcome_ts": float(trade.get("exit_ts") or time.time()),
                            "gross_pnl_pct": gross_pct,
                            "fees_pct": fee_pct,
                            "slippage_pct": float(trade.get("slippage_pct") or 0.0),
                            "funding_pct": 0.0,
                            "net_pnl_pct": float(net_pct),
                            "features": (last_rec.get("evidence") or {}).get("signature") or {},
                        })
                        if recorded:
                            # Non-blocking batch-gated Shadow retraining (min_batch=10, cooldown=1800s)
                            threading.Thread(
                                target=self.whs.maybe_retrain_shadow,
                                args=(whs_pid,),
                                kwargs={"min_batch": 10, "cooldown_sec": 1800.0},
                                name=f"whs-retrain-{whs_pid[:16]}",
                                daemon=True,
                            ).start()
                except Exception:
                    pass
            if str(trade.get("wallet_id") or "").upper() == "B3":
                self.b3i.learn_from_trade(trade)
            elif str(trade.get("wallet_id") or "").upper() == "ENS":
                for rec in self.b4.build_recommendations():
                    self.b3i.add_recommendation(rec)
                    self.audit_event("b4_recommendation", {
                        "rec_uid": rec.get("rec_uid"), "direction": rec.get("direction"),
                        "target_pattern": rec.get("target_pattern"),
                        "sample_n": rec.get("sample_n"),
                    })
        except Exception:
            pass

    def _apply_brain_c_weights_live(self, weights: dict[str, float], source: str) -> None:
        """اعمال وزن‌های اصلاح‌شده در تنظیمات + پیکربندی زندهٔ Brain_C (بدون نیاز به ری‌استارت)."""
        key_map = {
            "price_move": "brain_c_w_price_move", "volume_confirm": "brain_c_w_volume",
            "imbalance_align": "brain_c_w_imbalance", "mark_mid_consistency": "brain_c_w_mark_mid",
            "basis_behavior": "brain_c_w_basis", "funding_compatible": "brain_c_w_funding",
            "oi_compatible": "brain_c_w_oi",
        }
        for name, value in (weights or {}).items():
            key = key_map.get(name)
            if key:
                self.db.set_setting(key, float(value))
        brain = getattr(self, "brain_c", None)
        if brain is not None and getattr(brain, "config", None):
            live = brain.config.get("weights")
            if isinstance(live, dict):
                for name, value in (weights or {}).items():
                    if name in live:
                        live[name] = float(value)
        self.audit_event("brain_c_weights_updated", {"source": source, "weights": weights})

    def on_market_snapshot(self, incoming: dict[str, Any]) -> None:
        """Receive, persist, learn from, and manage risk on a normalized live tick."""
        if self._closed or self._shutdown_requested:
            return
        snapshot = dict(incoming)
        symbol = str(snapshot.get("symbol", "")).upper()
        source = str(snapshot.get("source", ""))
        if symbol not in self._watchlist:
            self.audit_event("snapshot_rejected", {"symbol": symbol, "source": source, "reason": "unsupported symbol"})
            return
        if source != SOURCE_TAG and not self.allow_synthetic:
            self.audit_event("snapshot_rejected", {
                "symbol": symbol,
                "source": source or "missing",
                "reason": "non-exchange data is disabled in production runtime",
            })
            return
        try:
            ts = float(snapshot.get("ts", time.time()))
            snapshot["ts"] = ts
            snapshot["symbol"] = symbol
            price = float(snapshot.get("mark_price") or snapshot.get("mid") or 0)
            if price <= 0:
                return
            snapshot["mark_price"] = price
            reference_1m = self.db.market_reference_at_or_before(
                symbol, ts - STOP_HUNT_WINDOW_SECONDS
            )
            reference_age = (
                ts - float(reference_1m["ts"]) if reference_1m is not None else None
            )
            reference_is_fresh = (
                reference_age is not None
                and STOP_HUNT_WINDOW_SECONDS <= reference_age <= STOP_HUNT_MAX_REFERENCE_AGE
            )
            oi = snapshot.get("open_interest")
            if oi is not None:
                previous_1m_oi = (
                    reference_1m.get("open_interest")
                    if reference_is_fresh and reference_1m is not None else None
                )
                previous_5m = self.db.oi_at_or_before(symbol, ts - 300.0)
                if previous_1m_oi is not None:
                    snapshot["oi_change_1m"] = self._oi_delta(oi, previous_1m_oi)
                elif source == SOURCE_TAG:
                    snapshot["oi_change_1m"] = None
                else:
                    snapshot.setdefault("oi_change_1m", None)
                snapshot["oi_change_5m"] = self._oi_delta(oi, previous_5m)
            else:
                snapshot.setdefault("oi_change_1m", None)
                snapshot.setdefault("oi_change_5m", None)

            previous_price = (
                reference_1m.get("price")
                if reference_is_fresh and reference_1m is not None else None
            )
            price_change_1m_pct = None
            if previous_price is not None and float(previous_price) > 0:
                price_change_1m_pct = (price / float(previous_price) - 1.0) * 100.0
            snapshot["price_change_1m_pct"] = price_change_1m_pct

            risk_flags = snapshot.get("risk_flags") or []
            if isinstance(risk_flags, str):
                risk_flag_set = {risk_flags.upper()}
            elif isinstance(risk_flags, (list, tuple, set)):
                risk_flag_set = {str(flag).upper() for flag in risk_flags}
            else:
                risk_flag_set = set()
            wall_events = snapshot.get("wall_events") or []
            if isinstance(wall_events, list) and any(
                isinstance(event, dict)
                and str(event.get("status", "")).upper() == "SPOOF_TRAP"
                for event in wall_events
            ):
                risk_flag_set.add("SPOOF_TRAP")
            try:
                oi_declining = snapshot.get("oi_change_1m") is not None and float(snapshot["oi_change_1m"]) < 0
            except (TypeError, ValueError, OverflowError):
                oi_declining = False
            # آستانه حرکت سریع از تنظیمات (stop_hunt_fast_move_pct) — قابل تغییر
            # در داشبورد و اعمال خودکار در همان لحظه.
            stop_hunt_move_pct = float(self.db.get_setting(
                "stop_hunt_fast_move_pct", STOP_HUNT_FAST_MOVE_PCT
            ) or STOP_HUNT_FAST_MOVE_PCT)
            if (
                price_change_1m_pct is not None
                and abs(price_change_1m_pct) >= stop_hunt_move_pct
                and oi_declining
            ):
                risk_flag_set.add("STOP_HUNT")
            snapshot["risk_flags"] = sorted(risk_flag_set)

            self.db.insert_tick(snapshot)
            self.audit_event("market_tick", snapshot, ts=ts)
            try:
                hl_px = float(snapshot.get("mark_price") or snapshot.get("mid") or 0.0)
                if hl_px > 0:
                    self.b4.record_price_tick("hyperliquid", symbol, hl_px, float(ts))
            except Exception:
                pass
            # ==== مغز سوم (Brain 3): رویدادهای مستقل بازار — Path B بدون سیگنال ====
            # wall removal مشکوک (PULLED) یا دیوار جعلی (SPOOF_TRAP) حتی بدون
            # سیگنال ترید، session مشاهده باز می‌کند؛ شناسهٔ پایدار = dedupe خودکار
            # (همان رویدادِ تکراری در پنجرهٔ ۶۰ ثانیه‌ای = همان session).
            if isinstance(wall_events, list):
                for wall_event in wall_events:
                    if not isinstance(wall_event, dict):
                        continue
                    wall_status = str(wall_event.get("status", "")).upper()
                    if wall_status not in {"PULLED", "SPOOF_TRAP"}:
                        continue
                    try:
                        event_ts_value = float(wall_event.get("event_ts") or ts)
                        event_key = "{}:{}:{}:{:.4f}:{:.3f}".format(
                            wall_status,
                            str(wall_event.get("side", "")).upper(),
                            symbol,
                            float(wall_event.get("price") or 0.0),
                            event_ts_value,
                        )
                        self.b3.on_market_event(
                            event_id=event_key,
                            kind=f"WALL_{wall_status}",
                            symbol=symbol,
                            ts=event_ts_value,
                            hyper_price=(
                                snapshot.get("mark_price") or snapshot.get("mid")
                            ),
                            source=str(
                                snapshot.get("source") or "hyperliquid_public_rest"
                            ),
                            quality=str(snapshot.get("quality") or "OK"),
                        )
                    except Exception:
                        pass
            self._write_digest()
            current_risks = set(snapshot["risk_flags"])
            with self._lock:
                previous_risks = self._active_risk_flags.get(symbol, set())
                self._active_risk_flags[symbol] = current_risks
            entered_risks = sorted(current_risks - previous_risks)
            cleared_risks = sorted(previous_risks - current_risks)
            if entered_risks:
                self.audit_event("market_risk", {
                    "symbol": symbol,
                    "entered": entered_risks,
                    "active": sorted(current_risks),
                    "price_change_1m_pct": price_change_1m_pct,
                    "oi_change_1m": snapshot.get("oi_change_1m"),
                    "entry_blocked": bool({"STOP_HUNT", "SPOOF_TRAP"} & current_risks),
                    "spoof_trap_sides": sorted(spoof_trap_sides(snapshot)),
                }, ts=ts)
            if cleared_risks:
                self.audit_event("market_risk_cleared", {
                    "symbol": symbol,
                    "cleared": cleared_risks,
                    "active": sorted(current_risks),
                }, ts=ts)
            # Existing positions are managed before any model work. A learner or
            # predictor exception below must never skip this tick's stop handling.
            closed_trades = self.trade_engine.on_tick(snapshot)
            for trade in closed_trades:
                self.audit_event("trade_closed", {"reason": trade.get("close_reason"), "trade": trade}, ts=ts)
            risk_status = self.refresh_daily_loss_kill_switch()

            self.brain.process_matured(symbol, now=ts)
            for resolution in self.brain.last_resolutions:
                self.audit_event("training_sample_resolved", resolution, ts=ts)
            try:
                prediction = self.brain.predict(snapshot, mode=self.instance_mode)
            except TypeError:
                prediction = self.brain.predict(snapshot)
            cooldown_seconds = float(self.db.get_setting(
                "cooldown_sec", DEFAULT_SETTINGS["cooldown_sec"]
            ))
            if not prediction["entry_blocked"]:
                last_closed_at = self.db.last_trade_closed_at(symbol)
                if last_closed_at is not None:
                    cooldown_remaining = cooldown_seconds - (ts - last_closed_at)
                    if cooldown_remaining > 0:
                        prediction["entry_blocked"] = True
                        prediction["block_reason"] = "SYMBOL_COOLDOWN"
                        prediction["cooldown_seconds_remaining"] = cooldown_remaining
            signal_id: int | None = None
            side = str(prediction["side"])
            v1_active = self._brain_active("v1")
            if side in ("LONG", "SHORT") and not v1_active:
                # مغز اول از داشبورد نظارتی متوقف شده — سیگنال/معامله نه، یادگیری آری.
                prediction["entry_blocked"] = True
                prediction["block_reason"] = "BRAIN_PAUSED_V1"
            if side in ("LONG", "SHORT") and v1_active:
                prior = self._last_signal.get(symbol)
                same_signal = prior and prior[1] == side and prior[2] == prediction["pattern_key"]
                if not same_signal or ts - prior[0] >= 15.0:
                    signal_snapshot = copy.deepcopy(snapshot)
                    signal_snapshot["prediction"] = prediction
                    fingerprint, bc_score = self._signal_identity(symbol, prediction)
                    signal_id = self.db.record_signal(
                        signal_snapshot,
                        side=side,
                        probability=float(prediction["prob_up"]),
                        pattern_key=str(prediction["pattern_key"]),
                        features=prediction["features"],
                        fingerprint=fingerprint,
                        brain_c_score=bc_score,
                    )
                    v1_dir_conf = self._directional_confidence(prediction, side)
                    self.audit_event("prediction_generated", {
                        "signal_id": signal_id,
                        "brain": "v1",
                        "symbol": symbol,
                        "side": side,
                        "prob_up": prediction["prob_up"],
                        "confidence": round(v1_dir_conf, 4),
                        "pattern_key": prediction["pattern_key"],
                        "gate_tags": prediction.get("gate_tags") or {},
                    }, ts=ts)
                    if prediction.get("entry_blocked"):
                        self._record_rejected_signal(
                            signal_id, "v1", symbol, side,
                            v1_dir_conf, str(prediction["pattern_key"]),
                            str(prediction.get("block_reason") or "ENTRY_BLOCKED"),
                            ts=ts,
                        )
                    else:
                        self.audit_event("prediction_qualified", {
                            "signal_id": signal_id,
                            "brain": "v1",
                            "symbol": symbol,
                            "side": side,
                            "confidence": round(v1_dir_conf, 4),
                            "pattern_key": prediction["pattern_key"],
                        }, ts=ts)
                        self._bx_open_from_signal(
                            signal_id, "v1", symbol, side,
                            v1_dir_conf, str(prediction["pattern_key"]),
                        )
                    self.audit_event("signal", {
                        "signal_id": signal_id,
                        "symbol": symbol,
                        "side": side,
                        "probability": prediction["prob_up"],
                        "pattern_key": prediction["pattern_key"],
                        "features": prediction["features"],
                        "snapshot": signal_snapshot,
                    }, ts=ts)
                    self._last_signal[symbol] = (ts, side, str(prediction["pattern_key"]))
                    # snapshot بازار در لحظه کشف سیگنال (برای یادگیری مقایسه‌ای).
                    self._store_signal_snapshot(
                        signal_snapshot, prediction, "v1", signal_id, fingerprint, bc_score
                    )

            self.brain.enqueue(snapshot, signal_id=signal_id, force=signal_id is not None)
            if (
                risk_status["kill_switch_active"]
                and side in ("LONG", "SHORT")
                and not prediction.get("entry_blocked")
            ):
                prediction["entry_blocked"] = True
                prediction["block_reason"] = "DAILY_LOSS_KILL_SWITCH"
            if closed_trades and cooldown_seconds > 0 and not prediction.get("entry_blocked"):
                prediction["entry_blocked"] = True
                prediction["block_reason"] = "SYMBOL_COOLDOWN"
                prediction["cooldown_seconds_remaining"] = cooldown_seconds
            for trade in self.db.get_open_trades(symbol):
                self.audit_event("trade_mark", {
                    "trade_id": trade["id"],
                    "symbol": symbol,
                    "ts": ts,
                    "current_price": trade["current_price"],
                    "sl_price": trade["sl_price"],
                    "peak_price": trade["peak_price"],
                    "break_even": trade["break_even"],
                    "tp_enabled": trade["tp_enabled"],
                    "loss_reduced": trade["loss_reduced"],
                    "unrealized_pnl": trade["unrealized_pnl"],
                }, ts=ts)
            opened = None
            if not self._closed and not self._shutdown_requested:
                if self.instance_mode == "PAPER":
                    opened = self.trade_engine.maybe_auto_open(snapshot, prediction, signal_id)
                elif self.instance_mode == "LIVE":
                    opened = self._maybe_live_auto_open(snapshot, prediction, signal_id)
            if opened and self.instance_mode == "PAPER":
                self.audit_event("trade_opened", {"kind": "AUTO", "trade": opened}, ts=ts)
            elif (
                (self.trade_engine.auto_enabled if self.instance_mode == "PAPER" else self._live_auto_enabled)
                and signal_id is not None
                and side in ("LONG", "SHORT")
                and prediction.get("block_reason")
            ):
                self.audit_event("trade_entry_blocked", {
                    "kind": "AUTO",
                    "symbol": symbol,
                    "side": side,
                    "reason": prediction["block_reason"],
                    "cooldown_seconds_remaining": prediction.get("cooldown_seconds_remaining"),
                    "risk_flags": prediction.get("risk_flags", []),
                }, ts=ts)
            prediction["signal_id"] = signal_id
            if opened:
                prediction["auto_trade_id"] = opened["id"]

            # ---- Dual-brain arena: Brain_V2 reversal portfolio (independent) ----
            v2_prediction: dict[str, Any] | None = None
            v2_enabled = int(self.db.get_setting("v2_enabled", DEFAULT_SETTINGS.get("v2_enabled", 1)) or 0) != 0
            if v2_enabled:
                v2_prediction = self.brain_v2.process_tick(snapshot)
                for change in self.brain_v2.drain_state_changes():
                    self.audit_event("brain_v2_state", change, ts=ts)
                if v2_prediction is not None:
                    self._v2_predictions[symbol] = v2_prediction
                    v2_side = str(v2_prediction.get("side", "NEUTRAL")).upper()
                    if v2_side in ("LONG", "SHORT") and not self._brain_active("v2"):
                        v2_prediction["entry_blocked"] = True
                        v2_prediction["block_reason"] = "BRAIN_PAUSED_V2"
                    if v2_side in ("LONG", "SHORT") and self._brain_active("v2"):
                        v2_snapshot = copy.deepcopy(snapshot)
                        v2_snapshot["prediction"] = copy.deepcopy(v2_prediction)
                        v2_fp, v2_bc_score = self._signal_identity(symbol, v2_prediction)
                        v2_signal_id = self.db.record_signal(
                            v2_snapshot,
                            side=v2_side,
                            probability=float(v2_prediction.get("prob_up") or 0.5),
                            pattern_key=str(v2_prediction.get("pattern_key", "")),
                            features=v2_prediction.get("features", {}),
                            brain_id="v2",
                            fingerprint=v2_fp,
                            brain_c_score=v2_bc_score,
                        )
                        v2_dir_conf = self._directional_confidence(v2_prediction, v2_side)
                        self.audit_event("prediction_generated", {
                            "signal_id": v2_signal_id,
                            "brain": "v2",
                            "symbol": symbol,
                            "side": v2_side,
                            "prob_up": v2_prediction.get("prob_up"),
                            "confidence": round(v2_dir_conf, 4),
                            "pattern_key": v2_prediction.get("pattern_key"),
                        }, ts=ts)
                        if v2_prediction.get("entry_blocked"):
                            self._record_rejected_signal(
                                v2_signal_id, "v2", symbol, v2_side,
                                v2_dir_conf, str(v2_prediction.get("pattern_key", "")),
                                str(v2_prediction.get("block_reason") or "ENTRY_BLOCKED"),
                                ts=ts,
                            )
                        else:
                            self.audit_event("prediction_qualified", {
                                "signal_id": v2_signal_id,
                                "brain": "v2",
                                "symbol": symbol,
                                "side": v2_side,
                                "confidence": round(v2_dir_conf, 4),
                                "pattern_key": v2_prediction.get("pattern_key"),
                            }, ts=ts)
                            self._bx_open_from_signal(
                                v2_signal_id, "v2", symbol, v2_side,
                                v2_dir_conf,
                                str(v2_prediction.get("pattern_key", "")),
                            )
                        self.audit_event("signal", {
                            "signal_id": v2_signal_id,
                            "brain": "v2",
                            "symbol": symbol,
                            "side": v2_side,
                            "probability": v2_prediction.get("prob_up"),
                            "pattern_key": v2_prediction.get("pattern_key"),
                            "features": v2_prediction.get("features"),
                            "snapshot": v2_snapshot,
                        }, ts=ts)
                        self._store_signal_snapshot(
                            v2_snapshot, v2_prediction, "v2", v2_signal_id,
                            v2_fp, v2_bc_score,
                        )
                        v2_opened = None
                        if (
                            self.instance_mode == "PAPER"
                            and not self._closed and not self._shutdown_requested
                        ):
                            v2_opened = self.trade_engine.maybe_auto_open(
                                snapshot, v2_prediction, v2_signal_id, brain_id="v2",
                            )
                        if v2_opened and self.instance_mode == "PAPER":
                            self.audit_event("trade_opened", {
                                "kind": "AUTO", "brain": "v2", "trade": v2_opened,
                            }, ts=ts)
                        elif self.trade_engine.auto_enabled and v2_prediction.get("block_reason"):
                            self.audit_event("trade_entry_blocked", {
                                "kind": "AUTO", "brain": "v2", "symbol": symbol,
                                "side": v2_side,
                                "reason": v2_prediction.get("block_reason"),
                                "risk_flags": v2_prediction.get("risk_flags", []),
                            }, ts=ts)

            # ---- Ensemble: combined decision on its own "ens" portfolio ----
            ens_mode = str(self.db.get_setting("ensemble_mode", "off") or "off").lower()
            if ens_mode not in ("off", "and", "or", "blend"):
                ens_mode = "off"
            if ens_mode != "off" and self.instance_mode == "PAPER":
                ens_prediction = self._ensemble_prediction(
                    prediction, v2_prediction, ens_mode, signal_id is not None,
                )
                if ens_prediction is not None:
                    ens_side = str(ens_prediction.get("side", "NEUTRAL")).upper()
                    if ens_side in ("LONG", "SHORT") and not self._brain_active("ens"):
                        ens_prediction["entry_blocked"] = True
                        ens_prediction["block_reason"] = "BRAIN_PAUSED_ENS"
                    if ens_side in ("LONG", "SHORT") and self._brain_active("ens"):
                        ens_snapshot = copy.deepcopy(snapshot)
                        ens_snapshot["prediction"] = copy.deepcopy(ens_prediction)
                        ens_fp, ens_bc_score = self._signal_identity(symbol, ens_prediction)
                        ens_signal_id = self.db.record_signal(
                            ens_snapshot,
                            side=ens_side,
                            probability=float(ens_prediction.get("prob_up") or 0.5),
                            pattern_key=str(ens_prediction.get("pattern_key", "")),
                            features=ens_prediction.get("features", {}),
                            brain_id="ens",
                            fingerprint=ens_fp,
                            brain_c_score=ens_bc_score,
                        )
                        ens_dir_conf = self._directional_confidence(ens_prediction, ens_side)
                        self.audit_event("prediction_generated", {
                            "signal_id": ens_signal_id,
                            "brain": "ens",
                            "symbol": symbol,
                            "side": ens_side,
                            "prob_up": ens_prediction.get("prob_up"),
                            "confidence": round(ens_dir_conf, 4),
                            "pattern_key": ens_prediction.get("pattern_key"),
                        }, ts=ts)
                        if ens_prediction.get("entry_blocked"):
                            self._record_rejected_signal(
                                ens_signal_id, "ens", symbol, ens_side,
                                ens_dir_conf, str(ens_prediction.get("pattern_key", "")),
                                str(ens_prediction.get("block_reason") or "ENTRY_BLOCKED"),
                                ts=ts,
                            )
                        else:
                            self.audit_event("prediction_qualified", {
                                "signal_id": ens_signal_id,
                                "brain": "ens",
                                "symbol": symbol,
                                "side": ens_side,
                                "confidence": round(ens_dir_conf, 4),
                                "pattern_key": ens_prediction.get("pattern_key"),
                            }, ts=ts)
                            self._bx_open_from_signal(
                                ens_signal_id, "ens", symbol, ens_side,
                                ens_dir_conf,
                                str(ens_prediction.get("pattern_key", "")),
                            )
                        self.audit_event("signal", {
                            "signal_id": ens_signal_id,
                            "brain": "ens",
                            "symbol": symbol,
                            "side": ens_side,
                            "probability": ens_prediction.get("prob_up"),
                            "pattern_key": ens_prediction.get("pattern_key"),
                            "features": ens_prediction.get("features"),
                            "snapshot": ens_snapshot,
                        }, ts=ts)
                        self._store_signal_snapshot(
                            ens_snapshot, ens_prediction, "ens", ens_signal_id,
                            ens_fp, ens_bc_score,
                        )
                        ens_opened = None
                        if not self._closed and not self._shutdown_requested:
                            ens_opened = self.trade_engine.maybe_auto_open(
                                snapshot, ens_prediction, ens_signal_id, brain_id="ens",
                            )
                        if ens_opened:
                            self.audit_event("trade_opened", {
                                "kind": "AUTO", "brain": "ens", "trade": ens_opened,
                            }, ts=ts)
                        elif self.trade_engine.auto_enabled and ens_prediction.get("block_reason"):
                            self.audit_event("trade_entry_blocked", {
                                "kind": "AUTO", "brain": "ens", "symbol": symbol,
                                "side": ens_side,
                                "reason": ens_prediction.get("block_reason"),
                                "risk_flags": ens_prediction.get("risk_flags", []),
                            }, ts=ts)
            with self._lock:
                self._latest[symbol] = {**snapshot, "prediction": prediction}
                self._predictions[symbol] = prediction
                if self._audit_failure:
                    self._stream_state = "DEGRADED"
                    self._stream_detail = self._audit_failure_detail
                else:
                    self._stream_state = "ONLINE"
                    self._stream_detail = "Live market ticks received"
                self._stream_updated_at = time.time()
        except Exception as exc:
            # Keep the poller alive if a malformed tick or storage edge case occurs.
            self.on_stream_status("DEGRADED", f"Tick processing error: {type(exc).__name__}: {exc}")

    def health(self) -> dict[str, Any]:
        risk = self.refresh_daily_loss_kill_switch()
        execution_status = self.exchange_status()
        live_auto = self.live_auto_status(execution_status)
        with self._lock:
            latest_ts = max((float(item.get("ts", 0)) for item in self._latest.values()), default=0.0)
            state = self._stream_state
            detail = self._stream_detail
        age = max(0.0, time.time() - latest_ts) if latest_ts else None
        online = state == "ONLINE" and age is not None and age <= 15.0
        return {
            "ok": True,
            "service": "hyperflow-desk",
            "connection": "ONLINE" if online else state,
            "online": online,
            "detail": detail,
            "connection_error": _market_connection_error(state, online, detail),
            "last_update": latest_ts or None,
            "age_seconds": age,
            "auto_enabled": self.trade_engine.auto_enabled if self.instance_mode == "PAPER" else False,
            "live_auto_enabled": bool(live_auto.get("enabled")),
            "live_auto": live_auto,
            "mode": self.instance_mode,
            "instance_mode": self.instance_mode,
            "live_enabled": bool(execution_status.get("armed")),
            "live_trading_unlocked": live_unlock_enabled(),
            "execution_status": execution_status,
            "risk": risk,
            "database_journal_mode": self.db.journal_mode(),
            "audit_log_path": str(self.audit.path),
            "audit_log_ok": not self._audit_failure,
        }

    def account_summary(self) -> dict[str, Any]:
        if self.instance_mode == "PAPER":
            return self.trade_engine.account_summary()
        cached = self._exchange_test_state.get("bitunix", {})
        balance_age = time.time() - float(cached.get("checked_at") or 0.0)
        fresh = bool(
            cached.get("balance_verified")
            and 0.0 <= balance_age <= BALANCE_TEST_FRESH_SECONDS
        )
        balance = cached.get("balance") if fresh else None
        live_trades = [
            trade for trade in self.db.get_open_trades()
            if str(trade.get("mode", "")).upper() == "LIVE"
        ]
        unrealized = sum(float(trade.get("unrealized_pnl") or 0.0) for trade in live_trades)
        realized = self.db.realized_pnl()
        return {
            "starting_balance": None,
            "balance": balance.get("equity") if balance else None,
            "equity": balance.get("equity") if balance else None,
            "realized_pnl": realized,
            "unrealized_pnl": unrealized,
            "total_pnl": realized + unrealized,
            "pnl_pct": None,
            "used_margin": balance.get("margin") if balance else None,
            "free_margin": balance.get("available") if balance else None,
        }

    def state(self, selected_symbol: str = "BTC") -> dict[str, Any]:
        risk = self.refresh_daily_loss_kill_switch()
        execution_status = self.exchange_status()
        live_auto = self.live_auto_status(execution_status)
        symbol = str(selected_symbol).upper()
        if symbol not in self._watchlist:
            symbol = self._watchlist[0]
        with self._lock:
            latest = copy.deepcopy(self._latest)
            predictions = copy.deepcopy(self._predictions)
            stream_state = self._stream_state
            stream_detail = self._stream_detail
        latest_ts = max((float(item.get("ts", 0)) for item in latest.values()), default=0.0)
        age = max(0.0, time.time() - latest_ts) if latest_ts else None
        connected = stream_state == "ONLINE" and age is not None and age <= 15.0
        return {
            "service": "hyperflow-desk",
            "symbols": list(self._watchlist),
            "selected_symbol": symbol,
            "snapshots": latest,
            "predictions": predictions,
            "connection": {
                "state": "ONLINE" if connected else stream_state,
                "online": connected,
                "detail": stream_detail,
                "error": _market_connection_error(stream_state, connected, stream_detail),
                "last_update": latest_ts or None,
                "age_seconds": age,
            },
            "auto_enabled": self.trade_engine.auto_enabled if self.instance_mode == "PAPER" else False,
            "live_auto_enabled": bool(live_auto.get("enabled")),
            "live_auto": live_auto,
            "mode": self.instance_mode,
            "instance_mode": self.instance_mode,
            "live_enabled": bool(execution_status.get("armed")),
            "live_trading_unlocked": live_unlock_enabled(),
            "execution_status": execution_status,
            "execution_prices": copy.deepcopy(self._live_price_cache),
            "risk": risk,
            "account": self.account_summary(),
            "open_trades": self.db.get_open_trades(),
            "recent_signals": self.db.get_signals(20),
            "brain": {
                "trained_samples": self.brain.update_count,
                "horizon_seconds": self.brain.horizon_seconds,
                "features": list(self.brain.weights),
            },
            "brain_arena": {
                "v2_enabled": int(self.db.get_setting("v2_enabled", 1) or 0) != 0,
                "ensemble_mode": str(self.db.get_setting("ensemble_mode", "off") or "off"),
                "v2_states": copy.deepcopy(self.brain_v2.arena_state()),
                "v2_last_prediction": copy.deepcopy(self._v2_predictions.get(symbol)),
                "brain_stats": self.db.brain_stats(),
                "whale_tracking": bool(int(self.db.get_setting("v2_whale_enabled", 0) or 0)),
                "hl_ws": self.hl_ws.status() if self.hl_ws is not None else {"connected": False, "enabled": False},
                "lead_lag": self.b4.compute_lead_lag(symbol),
            },
            "hl_live_status": self.hl_live_status(),
            "telegram_configured": self.alerts.telegram_configured(),
            "brain_c": self.brain_c_state(),
        }

    def brain_c_state(self) -> dict[str, Any]:
        brain = self.brain_c
        if brain is None:
            return {
                "enabled": False,
                "mode": "OBSERVE_ONLY",
                "note": "Brain_C idle (enable with brain_c_enabled=1)",
            }
        return brain.summary()

    # --------------------------------------------------------------- digest

    def _digest_payload(self) -> dict[str, Any]:
        """==== DIGEST / خلاصه مختصر-مفید برای تحلیل سریع ====
        Full detail lives in the JSONL audit and the JSON exports; this file is
        the small rolling snapshot an analyst can read at a glance: connection,
        latest ticks, per-brain state, risk, key signal thresholds and a short
        tail of recent signals/trades. (کامل = لاگ JSONL؛ مختصر = همین فایل.)
        """
        now = time.time()
        health = self.health()
        latest = self.db.latest_ticks()
        compact_ticks = {
            symbol: {
                "mid": tick.get("mid"), "mark": tick.get("mark_price"),
                "ts": tick.get("ts"), "age_seconds": round(now - float(tick.get("ts") or now), 1),
                "risk_flags": tick.get("risk_flags"),
            }
            for symbol, tick in latest.items()
        }
        signal_fields = ("id", "symbol", "ts", "side", "probability", "pattern_key", "status", "brain_id")
        trade_fields = ("id", "symbol", "side", "mode", "status", "entry_price", "current_price",
                        "realized_pnl", "close_reason", "pattern_key", "brain_id", "closed_at")
        signals = [
            {key: row.get(key) for key in signal_fields if key in row}
            for row in self.db.get_signals(8)
        ]
        trades = [
            {key: row.get(key) for key in trade_fields if key in row}
            for row in self.db.get_trades(8)
        ]
        key_settings = self.db.get_settings((
            "min_signal_confidence_pct", "stop_hunt_fast_move_pct", "spoof_score_penalty",
            "wall_min_age_sec", "exit_mode", "max_daily_loss_usdt", "max_open_positions",
            "ensemble_mode", "brain_c_enabled", "brain_c_confirm_min_score",
        ))
        return {
            "format": "hyperflow-digest-v1",
            "exported_at": now,
            "instance_mode": self.instance_mode,
            "connection": health.get("connection"),
            "watchlist": list(self.symbols),
            "latest_ticks": compact_ticks,
            "risk": health.get("risk"),
            "predictions": {
                "v1": {symbol: (pred or {}).get("side") for symbol, pred in self._predictions.items()},
                "v2": {
                    symbol: (state or {}).get("state")
                    for symbol, state in self.brain_v2.arena_state().items()
                },
                "ensemble_mode": str(self.db.get_setting("ensemble_mode", "off") or "off"),
                "brain_c": {
                    symbol: (row or {}).get("market_regime")
                    for symbol, row in (self.brain_c_state().get("latest") or {}).items()
                },
            },
            "brain_stats": self.db.brain_stats(),
            "key_settings": key_settings,
            "counts": {
                "open_trades": len(self.db.get_open_trades()),
                "recent_signals_included": len(signals),
                "recent_trades_included": len(trades),
            },
            "recent_signals": signals,
            "recent_trades": trades,
        }

    def digest(self) -> dict[str, Any]:
        """Fresh digest payload (also served by GET /api/digest)."""
        return self._digest_payload()

    def _write_digest(self, force: bool = False) -> None:
        """Write the digest file at most once per minute (مختصر مفید، کم‌حجم)."""
        now = time.time()
        if not force and now - self._last_digest_ts < 60.0:
            return
        self._last_digest_ts = now
        try:
            payload = self._digest_payload()
            digest_path = Path(self.audit.path).resolve().parent / "hyperflow-digest.json"
            digest_path.write_text(
                json.dumps(payload, ensure_ascii=False, default=str), encoding="utf-8"
            )
        except Exception:
            pass  # digest must never break the market pipeline

    def _ensure_whale_tracker(self) -> HyperliquidWhaleTracker | None:
        """Build/rebuild the whale tracker from settings; None when disabled."""
        try:
            enabled = int(self.db.get_setting("v2_whale_enabled", 0)) != 0
            addresses = parse_address_list(self.db.get_setting("v2_whale_addresses", "[]"))
        except Exception:
            return None
        if not enabled or not addresses:
            return None
        key = (enabled, tuple(addresses))
        if self._whale_tracker is None or self._whale_tracker_key != key:
            self._whale_tracker = HyperliquidWhaleTracker(addresses)
            self._whale_tracker_key = key
        return self._whale_tracker

    def _whale_flow_provider(self, symbol: str, now: float) -> float | None:
        tracker = self._ensure_whale_tracker()
        if tracker is None:
            return None
        return tracker.flow_score(symbol, now)

    def _ensure_hl_ws(self) -> HyperliquidWhaleWS | None:
        """Start public Hyperliquid WS (trades + l2Book) when hl_ws_enabled=1."""
        try:
            enabled = int(self.db.get_setting("hl_ws_enabled", 1) or 0) != 0
            min_notional = float(self.db.get_setting("hl_whale_min_notional", 50_000.0) or 50_000.0)
        except Exception:
            return None
        if not enabled:
            self._stop_hl_ws()
            return None
        if self.hl_ws is None:
            try:
                syms = list(self.db.watchlist_symbols()) if hasattr(self.db, "watchlist_symbols") else list(SYMBOLS)
            except Exception:
                syms = list(SYMBOLS)
            self.hl_ws = HyperliquidWhaleWS(
                syms or list(SYMBOLS),
                min_whale_notional=min_notional,
                on_price_tick=lambda sym, px, ts: self.b4.record_price_tick("hyperliquid", sym, px, ts),
                on_whale_event=self._on_hl_whale_event,
            )
            self.hl_ws.start()
        return self.hl_ws

    def _stop_hl_ws(self) -> None:
        ws, self.hl_ws = self.hl_ws, None
        if ws is not None:
            try:
                ws.stop()
            except Exception:
                pass

    def _hl_flow_provider(self, symbol: str, now: float) -> float | None:
        ws = self.hl_ws
        if ws is None:
            return None
        return ws.flow_delta(symbol, now)

    def _hl_sweep_provider(self, symbol: str, now: float) -> dict[str, Any] | None:
        ws = self.hl_ws
        if ws is None:
            return None
        return ws.sweep_state(symbol, now)

    def _on_hl_whale_event(self, ev: dict[str, Any]) -> None:
        """Handle live whale taker trades, liquidity sweeps & reclaims."""
        try:
            ev_type = str(ev.get("type") or "").upper()
            sym = str(ev.get("symbol") or "").upper()
            px = float(ev.get("price") or 0.0)
            ts = float(ev.get("ts") or time.time())
            self.audit_event("hl_whale_event", ev, ts=ts)
            if ev_type == "LIQUIDITY_SWEEP" and sym and px > 0:
                wd_mode = str(self.db.get_setting("bx_whale_defense_mode", "protect_sl") or "protect_sl").lower()
                wd_dir = bool(self.db.get_setting("bx_whale_defense_directional", True))
                wd_min_net = float(self.db.get_setting("bx_whale_defense_min_net_pct", 0.0) or 0.0)
                sweep_side = ev.get("sweep_side") if wd_dir else None
                bx_res = self.bx.apply_whale_defense(
                    sym, px, ts, close_fraction=0.5, min_net_pct=wd_min_net,
                    sweep_side=sweep_side, defense_mode=wd_mode,
                )
                te_res = (
                    self.trade_engine.evaluate_whale_defense(sym, px, ts, close_fraction=0.5)
                    if wd_mode == "close" else []
                )
                for item in bx_res:
                    if item.get("action") == "EXIT_WHALE_DEFENSE":
                        self.alerts.emit(
                            "bitunix", "EXIT_WHALE_DEFENSE",
                            f"خروج دفاعی نهنگ {sym}",
                            f"خروج {int(item.get('fraction', 1)*100)}% با سود خالص {item.get('net_pct')}%",
                            symbol=sym, extra=item,
                        )
                    elif item.get("action") == "SL_PROTECTED_BE":
                        self.alerts.emit(
                            "bitunix", "SL_PROTECTED_BE",
                            f"حفاظت سربه‌سر نهنگ {sym}",
                            f"SL به {item.get('new_sl')} منتقل شد (پوزیشن باز می‌ماند، سود فعلی {item.get('net_pct')}%)",
                            symbol=sym, extra=item,
                        )
                self.alerts.emit(
                    "hyperliquid", "LIQUIDITY_SWEEP",
                    f"حمله نقدینگی نهنگ {sym}",
                    f"Sweep {ev.get('sweep_side')} @ {px:.2f} | Notional ${ev.get('whale_notional')}",
                    symbol=sym, extra={"ev": ev, "bx": bx_res, "te": te_res},
                )
            elif ev_type == "LIQUIDITY_RECLAIM" and sym:
                self.alerts.emit(
                    "hyperliquid", "LIQUIDITY_RECLAIM",
                    f"تایید برگشت (Reclaim) {sym}",
                    f"جهت پیشنهادی: {ev.get('reclaim_side')} @ {px:.2f} | اهرم پیشنهادی: 3x",
                    symbol=sym, extra=ev,
                )
        except Exception:
            pass

    def hl_live_status(self) -> dict[str, Any]:
        """Safe masked status for Hyperliquid Live Trading tab (zero secrets)."""
        adapter = make_exchange_adapter("hyperliquid")
        status = adapter.credentials_status()
        status["ui_enabled"] = bool(int(self.db.get_setting("hl_live_enabled", 0) or 0))
        return status

    def _ensemble_prediction(
        self,
        v1_prediction: dict[str, Any],
        v2_prediction: dict[str, Any] | None,
        mode: str,
        signal_fresh: bool,
    ) -> dict[str, Any] | None:
        """Combine the two brains into an ``ens`` decision (off|and|or|blend)."""
        v1_side = str(v1_prediction.get("side", "NEUTRAL")).upper()
        v2_side = str((v2_prediction or {}).get("side", "NEUTRAL")).upper()
        v1_prob = float(v1_prediction.get("prob_up") or 0.5)
        v2_prob = float((v2_prediction or {}).get("prob_up") or 0.5)
        v2_pattern = str((v2_prediction or {}).get("pattern_key", ""))

        if mode == "and":
            if v2_prediction is None or v1_side not in ("LONG", "SHORT") or v1_side != v2_side:
                return None
            prob = (v1_prob + v2_prob) / 2.0
            side = v2_side
            pattern = f"ENS_AND_{v2_pattern or 'V2'}"
            structure = v2_prediction
        elif mode == "or":
            if v2_prediction is not None:
                prob, side = v2_prob, v2_side
                pattern = f"ENS_OR_{v2_pattern or 'V2'}"
                structure = v2_prediction
            elif signal_fresh and v1_side in ("LONG", "SHORT") and not v1_prediction.get("entry_blocked"):
                prob, side = v1_prob, v1_side
                pattern = f"ENS_OR_{v1_prediction.get('pattern_key', 'V1')}"
                structure = None
            else:
                return None
        elif mode == "blend":
            if v2_prediction is None:
                return None
            w1 = max(0.0, float(self.db.get_setting("ensemble_v1_weight", 0.5) or 0.0))
            w2 = max(0.0, float(self.db.get_setting("ensemble_v2_weight", 0.5) or 0.0))
            if w1 + w2 <= 0:
                w1 = w2 = 0.5
            if v1_side not in ("LONG", "SHORT"):
                blended = v2_prob
            else:
                blended = (w1 * v1_prob + w2 * v2_prob) / (w1 + w2)
            prob = blended
            side = "LONG" if blended >= 0.5 else "SHORT"
            pattern = f"ENS_BLEND_{v2_pattern or 'V2'}"
            structure = v2_prediction
        else:
            return None

        confidence_pct = abs(prob - 0.5) * 200.0
        min_conf = float(self.db.get_setting("ensemble_min_confidence_pct", 65.0) or 65.0)
        prediction = {
            "prob_up": prob,
            "raw_prob_up": prob,
            "score": prob - 0.5,
            "confidence": max(prob, 1.0 - prob),
            "min_signal_confidence_pct": min_conf,
            "side": side,
            "pattern_key": pattern,
            "features": {"ens_confidence": confidence_pct / 100.0},
            "risk_flags": list(v1_prediction.get("risk_flags") or []),
            "entry_blocked": confidence_pct < min_conf,
            "block_reason": "ENS_INSUFFICIENT_CONFIDENCE" if confidence_pct < min_conf else None,
            "trained_samples": 0,
            "horizon_seconds": 0.0,
        }
        if structure is not None and structure.get("sl_price") is not None:
            prediction["sl_price"] = structure.get("sl_price")
            prediction["tp_price"] = structure.get("tp_price")
        return prediction

    def _maybe_live_auto_open(
        self, snapshot: dict[str, Any], prediction: dict[str, Any], signal_id: int | None
    ) -> dict[str, Any] | None:
        """Run the same filtered model signal through the guarded Bitunix path."""
        if (
            self.instance_mode != "LIVE" or not self._live_auto_enabled
            or self._closed or self._shutdown_requested or signal_id is None
        ):
            return None
        side = str(prediction.get("side", "NEUTRAL")).upper()
        if side not in {"LONG", "SHORT"} or prediction.get("entry_blocked"):
            return None
        flags = {str(flag).upper() for flag in prediction.get("risk_flags", [])}
        flags.update(str(flag).upper() for flag in snapshot.get("risk_flags", []))
        if (
            "STOP_HUNT" in flags
            or spoof_trap_blocks_side(snapshot, side)
            or spoof_trap_blocks_side(prediction, side)
        ):
            return None
        pattern_key = str(prediction.get("pattern_key", ""))
        if pattern_key and self.db.is_pattern_blocked(pattern_key):
            self.audit_event("trade_entry_blocked", {
                "kind": "AUTO", "mode": "LIVE", "symbol": snapshot.get("symbol"),
                "side": side, "reason": "PATTERN_BLOCKED", "pattern_key": pattern_key,
            }, ts=float(snapshot.get("ts") or time.time()))
            return None

        with self._live_execution_lock, self.trade_engine._entry_lock:
            if not self._live_auto_enabled or self._closed or self._shutdown_requested:
                return None
            readiness = self.live_auto_status()
            if not readiness["can_enable"]:
                if self._live_auto_enabled:
                    self._live_auto_enabled = False
                    self._live_auto_disabled_reason = str(readiness["reason"])
                    self.audit_event("live_auto_disabled", {
                        "reason": self._live_auto_disabled_reason,
                        "symbol": snapshot.get("symbol"),
                    })
                return None
            settings = readiness["auto_order_settings"]
            open_live = [
                trade for trade in self.db.get_open_trades()
                if str(trade.get("mode", "")).upper() == "LIVE"
            ]
            symbol = str(snapshot.get("symbol", "")).upper()
            if any(str(trade.get("symbol", "")).upper() == symbol for trade in open_live):
                return None
            if len(open_live) >= int(settings["max_open_positions"]):
                return None
            max_daily_live = int(self.db.get_setting("max_daily_trades_live", 2) or 2)
            now_ts = float(snapshot.get("ts") or time.time())
            if self.db.b4_count_live_trades_utc_day(now_ts) >= max_daily_live:
                self.audit_event("trade_entry_blocked", {
                    "kind": "AUTO", "mode": "LIVE", "symbol": symbol,
                    "side": side, "reason": "MAX_DAILY_TRADES_LIVE",
                    "max_daily_trades_live": max_daily_live,
                }, ts=now_ts)
                self.audit_event("paper_opening_skipped", {
                    "signal_id": int(signal_id), "brain": "v1",
                    "mode": "LIVE", "symbol": symbol, "side": side,
                    "reason": "MAX_DAILY_TRADES_LIVE",
                }, ts=now_ts)
                return None
            order = {
                "symbol": symbol,
                "side": side,
                "margin_usdt": settings["margin_usdt"],
                "leverage": settings["leverage"],
                "tp_pct": settings["tp_pct"],
                "sl_pct": settings["sl_pct"],
                "mode": "LIVE",
            }
            signal_snapshot = {**copy.deepcopy(snapshot), "prediction": copy.deepcopy(prediction), "signal_id": signal_id}
            self._live_auto_order_inflight = True
            try:
                trade = self._open_live_manual_locked(
                    order,
                    auto_generated=True,
                    signal_id=signal_id,
                    signal_snapshot=signal_snapshot,
                )
            except Exception as exc:
                self._live_auto_enabled = False
                self._live_auto_disabled_reason = (
                    f"LIVE AUTO stopped after an order guard/error: {type(exc).__name__}: {str(exc)[:180]}"
                )
                self.audit_event("live_auto_entry_failed", {
                    "symbol": symbol, "side": side, "signal_id": signal_id,
                    "reason": self._live_auto_disabled_reason,
                    "automatic_retry": False,
                })
                return None
            finally:
                self._live_auto_order_inflight = False
            if trade is None:
                # The passive entry expired unfilled and was cancelled with a
                # verified clean account; AUTO continues without a position.
                return None
            if self._live_reconciliation_required or self._live_armed_venue != "bitunix":
                self._live_auto_enabled = False
                self._live_auto_disabled_reason = "Post-order reconciliation did not restore a valid Bitunix arm"
                self.audit_event("live_auto_disabled", {
                    "reason": self._live_auto_disabled_reason,
                    "trade_id": trade.get("id"),
                })
            return trade

    def _open_live_manual(self, order: dict[str, Any]) -> dict[str, Any]:
        with self._live_execution_lock, self.trade_engine._entry_lock:
            if self._live_auto_enabled:
                self._live_auto_enabled = False
                self._live_auto_disabled_reason = "Manual LIVE order started; explicitly re-enable AUTO after review"
                self.audit_event("live_auto_disabled", {"reason": self._live_auto_disabled_reason})
            return self._open_live_manual_locked(order)

    @staticmethod
    def _live_entry_edge_price(ticker: dict[str, Any], side: str) -> float | None:
        """Book-edge limit price for a passive entry; None without usable quotes."""

        def positive(key: str) -> float | None:
            raw = ticker.get(key)
            if isinstance(raw, bool) or raw is None:
                return None
            try:
                value = float(raw)
            except (TypeError, ValueError, OverflowError):
                return None
            return value if math.isfinite(value) and value > 0 else None

        bid = positive("best_bid")
        ask = positive("best_ask")
        if bid is None or ask is None or bid >= ask:
            return None
        return bid if str(side).upper() == "LONG" else ask

    def _await_live_maker_entry_fill(
        self,
        adapter: Any,
        symbol: str,
        exchange_result: dict[str, Any],
        client_id: str,
        auto_generated: bool,
    ) -> bool:
        """Wait briefly for a resting post-only entry fill.

        Returns True once the order is FILLED (the normal verification chain
        continues). Returns False after a verified clean cancel of an unfilled
        order, so AUTO can continue without a position. Any uncertain state
        raises LiveTradingLocked so the reconciliation lockout applies.
        """
        order_id = str(exchange_result.get("orderId") or "")
        deadline = time.time() + self.LIVE_ENTRY_FILL_WAIT_SECONDS
        while True:
            try:
                detail = adapter.get_order_detail(order_id) or {}
            except Exception as exc:
                self._live_armed_venue = None
                self.audit_event("live_order_fill_unconfirmed", {
                    "venue": "bitunix", "symbol": symbol,
                    "exchange_order_id": exchange_result.get("orderId"),
                    "client_id": client_id,
                    "error": f"{type(exc).__name__}: {str(exc)[:120]}",
                    "automatic_retry": False,
                })
                raise LiveTradingLocked(
                    "Bitunix accepted the post-only entry but fill status could not be read; do not retry before reconciling the exchange"
                ) from None
            status = str(detail.get("status", "")).upper()
            if status == "FILLED":
                return True
            if status in {"CANCELED", "CANCELLED", "EXPIRED", "REJECTED"}:
                self._verify_live_entry_absent(
                    adapter, symbol, exchange_result, client_id,
                    auto_generated, event="live_entry_order_expired",
                )
                return False
            if time.time() >= deadline:
                break
            time.sleep(self.LIVE_ENTRY_FILL_POLL_SECONDS)
        try:
            adapter.cancel_futures_order(order_id)
        except Exception as exc:
            self._live_armed_venue = None
            self.audit_event("live_entry_cancel_uncertain", {
                "venue": "bitunix", "symbol": symbol,
                "exchange_order_id": exchange_result.get("orderId"),
                "client_id": client_id,
                "error": f"{type(exc).__name__}: {str(exc)[:120]}",
                "automatic_retry": False,
            })
            raise LiveTradingLocked(
                "Bitunix post-only entry did not fill and could not be cancelled; do not retry. Reconcile the exchange account, then balance-test and arm again"
            ) from None
        self._verify_live_entry_absent(
            adapter, symbol, exchange_result, client_id,
            auto_generated, event="live_entry_order_cancelled",
        )
        return False

    def _verify_live_entry_absent(
        self,
        adapter: Any,
        symbol: str,
        exchange_result: dict[str, Any],
        client_id: str,
        auto_generated: bool,
        *,
        event: str,
    ) -> None:
        """Prove an unfilled entry left no order/position residue, then re-arm."""
        order_id = str(exchange_result.get("orderId") or "")
        try:
            detail = adapter.get_order_detail(order_id) or {}
            pending = adapter.get_pending_orders()
            positions = self._verified_open_positions(adapter.get_open_positions(symbol))
        except Exception as exc:
            self._set_live_reconciliation_required(True)
            self.audit_event("live_entry_cancel_unconfirmed", {
                "venue": "bitunix", "symbol": symbol,
                "exchange_order_id": exchange_result.get("orderId"),
                "client_id": client_id,
                "error": f"{type(exc).__name__}: {str(exc)[:120]}",
            })
            raise LiveTradingLocked(
                "Bitunix entry cancellation could not be verified; do not retry. Reconcile the exchange account, then balance-test and arm again"
            ) from None
        status = str(detail.get("status", "")).upper()
        if status == "FILLED" or pending or positions:
            self._set_live_reconciliation_required(True)
            self.audit_event("live_entry_cancel_unconfirmed", {
                "venue": "bitunix", "symbol": symbol,
                "exchange_order_id": exchange_result.get("orderId"),
                "client_id": client_id, "status": status[:32],
                "pending_orders": len(pending), "positions": len(positions),
            })
            raise LiveTradingLocked(
                "Bitunix reports a fill or residue for the expired entry; do not retry. Reconcile the exchange account, then balance-test and arm again"
            ) from None
        self._set_live_reconciliation_required(False)
        self._live_armed_venue = "bitunix" if auto_generated else None
        self.audit_event(event, {
            "venue": "bitunix", "symbol": symbol, "side": exchange_result.get("side"),
            "exchange_order_id": exchange_result.get("orderId"),
            "client_id": client_id, "kind": "AUTO" if auto_generated else "MANUAL",
            "order_type": "POST_ONLY_LIMIT", "no_position_opened": True,
        })

    def _open_live_manual_locked(
        self,
        order: dict[str, Any],
        *,
        auto_generated: bool = False,
        signal_id: int | None = None,
        signal_snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        if self._closed or self._shutdown_requested:
            raise LiveTradingLocked("Runtime is shutting down; no LIVE order can be sent")
        if self.instance_mode != "LIVE":
            raise LiveTradingLocked("LIVE orders require a separate HYPERFLOW_INSTANCE_MODE=LIVE installation")
        if auto_generated:
            if not self._live_auto_enabled:
                raise LiveTradingLocked("LIVE AUTO is not enabled for this session")
        elif order.get("confirm_live") is not True:
            raise LiveTradingLocked("Final manual LIVE confirmation is required")
        if not live_unlock_enabled():
            raise LiveTradingLocked("LIVE is hard-locked; HYPERFLOW_LIVE_UNLOCKED must be true")
        if self.db.get_setting("execution_venue", "paper") != "bitunix":
            raise LiveTradingLocked("Select Bitunix; LBank Futures orders are permanently disabled")
        if self._live_armed_venue != "bitunix":
            raise LiveTradingLocked("Complete the balance-only API test and explicitly arm Bitunix LIVE first")
        cached = self._exchange_test_state.get("bitunix", {})
        balance_age = time.time() - float(cached.get("checked_at") or 0.0)
        if (
            not cached.get("balance_verified")
            or balance_age < 0.0 or balance_age > BALANCE_TEST_FRESH_SECONDS
        ):
            self._live_armed_venue = None
            raise LiveTradingLocked("Bitunix balance verification expired; test the connection and re-arm")

        symbol = str(order.get("symbol", "")).strip().upper()
        if symbol not in self._watchlist:
            raise TradeError("LIVE order symbol must be in the active Hyperliquid watchlist")
        adapter = make_exchange_adapter("bitunix")
        if not adapter.credentials_configured:
            self._live_armed_venue = None
            raise LiveTradingLocked("Bitunix API credentials are not configured")
        if self._live_reconciliation_required or self._live_close_pending:
            raise LiveTradingLocked("Reconcile Bitunix positions and pending orders, then re-test and re-arm before another order")

        def fresh_ticker() -> dict[str, Any]:
            try:
                return self._fresh_bitunix_ticker(adapter, symbol)
            except Exception as exc:
                raise ExchangeError("Bitunix price is stale or mismatched; no LIVE order was sent") from exc

        def require_no_pending_orders() -> None:
            try:
                pending = adapter.get_pending_orders()
            except Exception as exc:
                self._set_live_reconciliation_required(True)
                self._live_armed_venue = None
                self.audit_event("live_pending_orders_check_failed", {
                    "symbol": symbol, "venue": "bitunix",
                    "error": f"{type(exc).__name__}: {str(exc)[:120]}",
                })
                raise LiveTradingLocked(
                    "Bitunix pending orders could not be verified; no new LIVE order was sent"
                ) from None
            if pending:
                self._set_live_reconciliation_required(True)
                raise LiveTradingLocked("Bitunix has pending orders; reconcile them before opening a LIVE position")

        def check_balance(prepared_order: dict[str, Any]) -> dict[str, Any]:
            try:
                account = adapter.get_account_balance("USDT")
            except Exception:
                self._live_armed_venue = None
                raise
            safe = self._safe_balance(account)
            position_mode = str(safe.get("position_mode") or "").upper()
            if position_mode not in {"ONE_WAY", "HEDGE"}:
                self._live_armed_venue = None
                raise LiveTradingLocked("Bitunix did not confirm a supported position mode")
            prepared_order["position_mode"] = position_mode
            if float(safe.get("available", 0.0) or 0.0) < float(prepared_order["margin_usdt"]):
                self._live_armed_venue = None
                raise LiveTradingLocked("Bitunix available USDT is below the requested margin")
            self._exchange_test_state["bitunix"] = {
                "ok": True, "balance_verified": True,
                "balance": safe, "checked_at": time.time(),
            }
            return safe

        ticker = fresh_ticker()
        self._assert_live_positions_reconciled(adapter)
        require_no_pending_orders()
        self._refresh_live_risk_marks(adapter)
        prepared = self.trade_engine.prepare_live_manual(order, ticker)
        check_balance(prepared)
        self._assert_live_positions_reconciled(adapter)
        require_no_pending_orders()

        # If symbol-level settings need changing, verify them before a second
        # account reconciliation. The adapter refuses changes with an open
        # position or pending order on this symbol.
        try:
            adapter.ensure_order_configuration(
                symbol, int(prepared["leverage"]), prepared["margin_mode"]
            )
        except Exception as exc:
            self._set_live_reconciliation_required(True)
            self.audit_event("live_order_preflight_failed", {
                "venue": "bitunix", "symbol": symbol,
                "error": f"{type(exc).__name__}: {str(exc)[:120]}",
            })
            raise LiveTradingLocked(
                "Bitunix risk settings could not be verified; re-test and re-arm after inspecting the account"
            ) from None

        # Use a new exchange mark and fresh collateral after any account-setting
        # change, then repeat the full reconciliation immediately before submit.
        ticker = fresh_ticker()
        self._assert_live_positions_reconciled(adapter)
        require_no_pending_orders()
        self._refresh_live_risk_marks(adapter)
        prepared = self.trade_engine.prepare_live_manual(order, ticker)
        check_balance(prepared)
        self._assert_live_positions_reconciled(adapter)
        require_no_pending_orders()
        if self._closed or self._shutdown_requested:
            raise LiveTradingLocked("Runtime shutdown began during LIVE preflight; no order was sent")
        if auto_generated and not self._live_auto_enabled:
            raise LiveTradingLocked("LIVE AUTO was disabled during preflight; no order was sent")

        client_id = f"HF{int(time.time() * 1000)}{secrets.token_hex(4)}"
        # Passive maker entries (auto only) rest a post-only limit on the book
        # edge instead of crossing the spread; manual orders stay market.
        maker_entry = (
            auto_generated
            and str(self.db.get_setting("entry_order_type", "maker")).lower() == "maker"
        )
        entry_order_type = "taker"
        entry_limit_price = None
        post_only = False
        if maker_entry:
            edge_price = self._live_entry_edge_price(ticker, prepared["side"])
            if edge_price is not None:
                entry_order_type, entry_limit_price, post_only = "maker", edge_price, True
        prepared["entry_order_type"] = entry_order_type
        prepared["entry_fee_rate"] = (
            self.trade_engine.entry_fee_rate("LIVE", maker=True)
            if post_only else float(prepared["fee_rate"])
        )
        # From this point any transport failure is an unknown exchange outcome.
        # Lock out repeats until a fresh balance/position/pending-order review.
        self._set_live_reconciliation_required(True)
        try:
            exchange_result = adapter.place_futures_order(
                symbol=symbol,
                side=prepared["side"],
                quantity=prepared["quantity"],
                leverage=int(prepared["leverage"]),
                margin_mode=prepared["margin_mode"],
                order_type="LIMIT" if post_only else "MARKET",
                price=entry_limit_price if post_only else None,
                post_only=post_only,
                tp_price=prepared["tp_price"] if prepared["tp_enabled"] else None,
                sl_price=prepared["sl_price"],
                client_id=client_id,
            )
        except Exception as exc:
            self._live_armed_venue = None
            self.audit_event("live_order_submission_uncertain", {
                "venue": "bitunix", "symbol": symbol, "client_id": client_id,
                "error": f"{type(exc).__name__}: {str(exc)[:120]}",
                "automatic_retry": False,
            })
            raise LiveTradingLocked(
                "Bitunix order submission outcome is uncertain; do not retry. Reconcile the exchange account, then balance-test and arm again"
            ) from None

        if post_only:
            if not self._await_live_maker_entry_fill(
                adapter, symbol, exchange_result, client_id, auto_generated
            ):
                # The resting entry expired unfilled and was cancelled with a
                # verified clean account; no position was taken.
                return None

        try:
            detail = adapter.get_order_detail(str(exchange_result.get("orderId") or ""))
        except Exception as exc:
            self._live_armed_venue = None
            self.audit_event("live_order_fill_unconfirmed", {
                "venue": "bitunix", "symbol": symbol,
                "exchange_order_id": exchange_result.get("orderId"), "client_id": client_id,
                "error": f"{type(exc).__name__}: {str(exc)[:120]}",
                "automatic_retry": False,
            })
            raise LiveTradingLocked(
                "Bitunix accepted the request but fill status could not be read; do not retry before reconciling the exchange"
            ) from None
        if (
            str(detail.get("status", "")).upper() != "FILLED"
            or str(detail.get("orderId") or "") != str(exchange_result.get("orderId") or "")
            or str(detail.get("clientId") or "") != client_id
            or str(detail.get("symbol") or "").upper() != str(exchange_result.get("symbol") or "").upper()
        ):
            self._live_armed_venue = None
            self.audit_event("live_order_fill_unconfirmed", {
                "venue": "bitunix", "symbol": symbol,
                "exchange_order_id": exchange_result.get("orderId"), "client_id": client_id,
                "status": str(detail.get("status", ""))[:32],
                "automatic_retry": False,
            })
            raise LiveTradingLocked(
                "Bitunix did not confirm a complete market-order fill; do not retry, inspect the exchange and reconcile"
            )

        try:
            if adapter.get_pending_orders():
                raise LiveTradingLocked("Bitunix still reports pending orders after the market-order submission")
            positions: list[dict[str, Any]] = []
            for attempt in range(3):
                positions = self._verified_open_positions(adapter.get_open_positions(symbol))
                if positions:
                    break
                if attempt < 2:
                    time.sleep(0.2)
            matched = [
                row for row in positions
                if str(row.get("side", "")).upper() == prepared["side"]
                and self._normalize_contract_symbol(row.get("symbol"))
                == self._normalize_contract_symbol(symbol)
            ]
            if len(positions) != 1 or len(matched) != 1:
                raise LiveTradingLocked("Bitunix filled the order but did not expose exactly one matching position")
            position = matched[0]
            trade = self.trade_engine.record_live_order(
                prepared, exchange_result, position, detail,
                signal_snapshot=(signal_snapshot or copy.deepcopy(self._latest.get(symbol))),
                signal_id=signal_id,
            )
        except Exception as exc:
            self._set_live_reconciliation_required(True)
            self.audit_event("live_order_position_unconfirmed", {
                "venue": "bitunix", "symbol": symbol,
                "exchange_order_id": exchange_result.get("orderId"), "client_id": client_id,
                "error": f"{type(exc).__name__}: {str(exc)[:120]}",
                "automatic_retry": False,
            })
            raise LiveTradingLocked(
                "Bitunix reports a fill but the matching position could not be safely recorded; do not retry, inspect the exchange and local database"
            ) from None

        self._live_price_cache[symbol] = dict(ticker)
        protection_ok = self._sync_live_protection(trade, float(trade["sl_price"]), bool(trade["tp_enabled"]))
        if not protection_ok:
            self._set_live_reconciliation_required(True)
            self.audit_event("live_protection_attention", {
                "trade_id": trade["id"], "venue": "bitunix",
                "message": "Native TP/SL could not be verified; attempting one position-ID close. Do not retry the opening order.",
            })
            try:
                close_ack = self._close_live_position(
                    trade, "INITIAL_PROTECTION_FAILED", mark_price=float(ticker["price"]),
                    allow_reconciliation=True,
                )
                if close_ack:
                    closed_trade = self.trade_engine.close_live_trade_after_ack(
                        int(trade["id"]), close_ack, "INITIAL_PROTECTION_FAILED"
                    )
                    self.audit_event("live_protection_failure_emergency_close", {
                        "trade_id": trade["id"], "closed": True,
                        "close_reason": closed_trade.get("close_reason"),
                    })
            except Exception as exc:
                self.audit_event("live_protection_failure_emergency_close_failed", {
                    "trade_id": trade["id"], "error": f"{type(exc).__name__}: {str(exc)[:120]}",
                })
            raise LiveTradingLocked(
                "Bitunix filled the order but native protection could not be verified; an emergency close was attempted. Do not retry; inspect Bitunix and the LIVE dashboard"
            )

        try:
            self._assert_live_positions_reconciled(adapter)
            if adapter.get_pending_orders():
                raise LiveTradingLocked("Bitunix has a pending order after the fill")
        except Exception as exc:
            self._set_live_reconciliation_required(True)
            trade["execution_warning"] = "Position was recorded and protected, but account reconciliation is required before another order."
            self.audit_event("live_post_fill_reconciliation_required", {
                "trade_id": trade["id"], "error": f"{type(exc).__name__}: {str(exc)[:120]}",
            })
        else:
            self._set_live_reconciliation_required(False)
            # Manual entries require a fresh operator re-arm; LIVE AUTO may
            # continue only after this order's full reconciliation succeeded.
            self._live_armed_venue = "bitunix" if auto_generated else None
        self.audit_event("trade_opened", {
            "kind": "AUTO" if auto_generated else "MANUAL",
            "venue": "bitunix", "trade": trade, "signal_id": signal_id,
            "protection_synced": protection_ok,
            "reconciliation_required": self._live_reconciliation_required,
        })
        return trade

    def open_manual(self, order: dict[str, Any], mode: str | None = None) -> dict[str, Any]:
        if self._closed or self._shutdown_requested:
            raise LiveTradingLocked("Runtime is shutting down; manual orders are unavailable")
        if not isinstance(order, dict):
            raise TradeError("Order body must be a JSON object")
        requested_mode = str(mode or order.get("mode") or self.instance_mode).upper()
        symbol = str(order.get("symbol", "")).upper()
        safe_order = {
            key: order.get(key)
            for key in ("symbol", "side", "margin_usdt", "leverage", "tp_pct", "sl_pct")
            if key in order
        }
        if requested_mode == "LIVE":
            self.audit_event("live_lock_attempt", {
                "path": "/api/trades", "mode": "LIVE",
                "instance_mode": self.instance_mode, "symbol": symbol,
            })
        self.refresh_daily_loss_kill_switch()
        try:
            if requested_mode == "LIVE":
                trade = self._open_live_manual(order)
            elif requested_mode == "PAPER":
                if self.instance_mode != "PAPER":
                    raise LiveTradingLocked("PAPER and LIVE use separate installations and databases")
                with self._lock:
                    if self._closed or self._shutdown_requested:
                        raise LiveTradingLocked("Runtime is shutting down; no PAPER order was recorded")
                    snapshot = copy.deepcopy(self._latest.get(symbol))
                    trade = self.trade_engine.open_manual(order, snapshot, mode="PAPER")
            else:
                raise TradeError("mode must be PAPER or LIVE")
        except Exception as exc:
            self.audit_event("trade_entry_blocked", {
                "kind": "MANUAL", "mode": requested_mode, "symbol": symbol,
                "reason": f"{type(exc).__name__}: {str(exc)[:180]}", "order": safe_order,
            })
            self.refresh_daily_loss_kill_switch()
            raise
        if requested_mode != "LIVE":
            self.audit_event("trade_opened", {"kind": "MANUAL", "trade": trade})
        return trade

    def close_one(self, trade_id: int, reason: str = "MANUAL_CLOSE") -> dict[str, Any]:
        with self._live_execution_lock, self.trade_engine._entry_lock:
            return self._close_one_locked(trade_id, reason)

    def _close_one_locked(self, trade_id: int, reason: str = "MANUAL_CLOSE") -> dict[str, Any]:
        if self._closed or self._shutdown_requested:
            raise LiveTradingLocked("Runtime is shutting down; close requests are unavailable")
        trade = self.db.get_trade(trade_id)
        if not trade or trade.get("status") != "OPEN":
            raise ValueError("Open trade not found")
        if str(trade.get("mode", "")).upper() == "LIVE":
            if self.instance_mode != "LIVE":
                raise LiveTradingLocked("LIVE trades are managed only by the separate LIVE installation")
            adapter = make_exchange_adapter("bitunix")
            mark_price = float(trade.get("current_price") or trade.get("entry_price") or 0.0)
            try:
                ticker = self._fresh_bitunix_ticker(adapter, str(trade["symbol"]))
                mark_price = float(ticker["price"])
                self._live_price_cache[str(trade["symbol"]).upper()] = dict(ticker)
            except Exception as exc:
                # Closing by exact positionId is a risk-reducing action and does
                # not depend on the public ticker. Use the last local mark only
                # for estimated P&L; the exchange read-back remains mandatory.
                self.audit_event("live_close_mark_unavailable", {
                    "trade_id": trade_id, "venue": "bitunix",
                    "error": f"{type(exc).__name__}: {str(exc)[:120]}",
                    "pnl_uses_last_local_mark": True,
                })
            ack = self._close_live_position(trade, reason, mark_price=mark_price)
            if not ack:
                raise LiveTradingLocked("Bitunix close is pending; local position remains open until exchange confirmation")
            closed = self.trade_engine.close_live_trade_after_ack(trade_id, ack, reason)
            self._clear_live_reconciliation_after_confirmed_close(adapter)
            self.audit_event("trade_closed", {
                "reason": reason, "trade": closed, "venue": "bitunix", "pnl_estimate": True,
            })
        else:
            if self.instance_mode != "PAPER":
                raise LiveTradingLocked("PAPER trades are managed only by the separate PAPER installation")
            with self._lock:
                snapshot = copy.deepcopy(self._latest.get(trade["symbol"]))
            closed = self.trade_engine.close_one(trade_id, snapshot, reason)
            self.audit_event("trade_closed", {"reason": reason, "trade": closed})
        self.refresh_daily_loss_kill_switch()
        return closed

    def close_all(self) -> list[dict[str, Any]]:
        if self.instance_mode == "PAPER":
            with self._lock:
                latest = copy.deepcopy(self._latest)
            closed = self.trade_engine.close_all(latest)
            for trade in closed:
                self.audit_event("trade_closed", {"reason": trade.get("close_reason"), "trade": trade})
            self.refresh_daily_loss_kill_switch()
            return closed
        closed: list[dict[str, Any]] = []
        for trade in self.db.get_open_trades():
            if str(trade.get("mode", "")).upper() != "LIVE":
                continue
            try:
                closed.append(self.close_one(int(trade["id"]), "CLOSE_ALL"))
            except Exception as exc:
                self.audit_event("live_close_all_item_failed", {
                    "trade_id": trade.get("id"), "error": f"{type(exc).__name__}: {str(exc)[:140]}",
                })
        self.refresh_daily_loss_kill_switch()
        return closed

    def set_auto_enabled(self, enabled: bool) -> bool:
        if self._closed or self._shutdown_requested:
            raise LiveTradingLocked("Runtime is shutting down; AUTO settings are unavailable")
        if self.instance_mode != "PAPER" and enabled:
            raise LiveTradingLocked("This endpoint controls PAPER AUTO only; LIVE AUTO requires its separate session-only Bitunix gate")
        self.refresh_daily_loss_kill_switch()
        result = self.trade_engine.set_auto_enabled(enabled)
        self.audit_event("auto_setting", {"enabled": result, "instance_mode": self.instance_mode})
        return result

    def set_pattern_block(self, pattern_key: str, blocked: bool, reason: str = "") -> None:
        self.db.set_pattern_block(pattern_key, blocked, reason)
        self.audit_event("pattern_block", {
            "pattern_key": pattern_key,
            "blocked": bool(blocked),
            "reason": reason,
        })

    def audit_events(self, limit: int = 200) -> list[dict[str, Any]]:
        return self.audit.tail(limit)

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._live_execution_lock, self.trade_engine._entry_lock:
            updated = self._update_settings_locked(patch)
        # ==== اعمال زندهٔ تیک Brain_C (درخواست کاربر — بدون نیاز به ری‌استارت) ====
        # تیک/مقدار ذخیره می‌شود و همان لحظه اثر می‌کند؛ خطا هرگز ذخیره را نمی‌شکند.
        if isinstance(patch, dict) and "brain_c_enabled" in patch:
            try:
                if bool(updated.get("brain_c_enabled")):
                    self.start_brain_c()
                else:
                    self._stop_brain_c()
            except Exception:
                pass
        return updated

    def _update_settings_locked(self, patch: dict[str, Any]) -> dict[str, Any]:
        """Validate and atomically persist a partial runtime-settings update."""
        if self._closed or self._shutdown_requested:
            raise LiveTradingLocked("Runtime is shutting down; settings updates are unavailable")
        if not isinstance(patch, dict):
            raise ValueError("Settings body must be a JSON object")
        self.refresh_daily_loss_kill_switch()
        normalized_patch = dict(patch)
        if "auto_enabled" in normalized_patch:
            alias = normalized_patch.pop("auto_enabled")
            if "auto_enabled_persist" in normalized_patch and normalized_patch["auto_enabled_persist"] != alias:
                raise ValueError("auto_enabled and auto_enabled_persist disagree")
            normalized_patch["auto_enabled_persist"] = alias

        live_disarmed = False
        with self.trade_engine._entry_lock:
            current = self.db.get_settings(DEFAULT_SETTINGS.keys(), DEFAULT_SETTINGS)
            next_settings = validate_settings_patch(current, normalized_patch)
            settings_changed = any(next_settings[key] != current.get(key) for key in DEFAULT_SETTINGS)
            live_disarmed = self.instance_mode == "LIVE" and settings_changed
            live_trades = [
                trade for trade in self.db.get_open_trades()
                if str(trade.get("mode", "")).upper() == "LIVE"
            ]
            protected_settings = {
                "margin_usdt", "leverage", "tp_pct", "sl_pct",
                "execution_venue", "margin_mode", "maker_fee_pct", "taker_fee_pct",
                "trail_start_pct", "trail_distance_pct", "break_even_lock_net_pct",
                "exit_mode", "loss_reduction_sec", "loss_reduction_factor", "cooldown_sec",
                "min_signal_confidence_pct", "max_open_positions", "live_max_margin_usdt",
                "live_max_leverage", "live_max_daily_loss_usdt",
            }
            if live_trades and any(key in normalized_patch for key in protected_settings):
                changed = any(
                    next_settings[key] != current.get(key)
                    for key in protected_settings if key in normalized_patch
                )
                if changed:
                    raise TradeError("Execution, exit-mode, trailing, and LIVE risk settings cannot change while LIVE positions are open")
            mode = "LIVE" if self.instance_mode == "LIVE" else "PAPER"
            timestamp = time.time()
            daily_pnl = self.db.daily_pnl(timestamp, mode=mode)
            utc_date = datetime.fromtimestamp(timestamp, timezone.utc).date().isoformat()
            lockout_date = self.db.get_setting("daily_loss_lockout_date")
            loss_limit = (
                min(LIVE_HARD_MAX_DAILY_LOSS_USDT, float(next_settings["live_max_daily_loss_usdt"]))
                if mode == "LIVE" else float(next_settings["max_daily_loss_usdt"])
            )
            threshold_breached = daily_pnl <= -loss_limit
            kill_switch_active = threshold_breached or lockout_date == utc_date
            if kill_switch_active:
                if normalized_patch.get("auto_enabled_persist") is True:
                    raise TradeError(
                        f"{mode} daily loss Kill-Switch is active: "
                        f"daily P&L {daily_pnl:.2f} USDT has reached the configured limit"
                    )
                next_settings["auto_enabled_persist"] = False

            if self.instance_mode == "LIVE" and next_settings["auto_enabled_persist"]:
                raise LiveTradingLocked("The persisted PAPER AUTO setting cannot enable LIVE AUTO; use the session-only LIVE AUTO control")

            persisted = dict(next_settings)
            persisted["auto_enabled"] = next_settings["auto_enabled_persist"]
            if threshold_breached:
                persisted["daily_loss_lockout_date"] = utc_date
            self.db.set_settings(persisted)
            if live_disarmed:
                if self._live_auto_enabled:
                    self._live_auto_enabled = False
                    self._live_auto_disabled_reason = "Risk or execution settings changed; balance test, reconciliation, re-arm, and explicit AUTO enable are required"
                    self.audit_event("live_auto_disabled", {"reason": self._live_auto_disabled_reason})
                self._set_live_reconciliation_required(True)
        self.refresh_daily_loss_kill_switch()
        self.audit_event("settings_updated", {
            "settings": next_settings,
            "daily_pnl_usdt": daily_pnl,
            "kill_switch_active": kill_switch_active,
        })
        return self.settings()

    def settings(self) -> dict[str, Any]:
        risk = self.refresh_daily_loss_kill_switch()
        saved = self.db.get_settings(DEFAULT_SETTINGS.keys(), DEFAULT_SETTINGS)
        exchange_status = self.exchange_status(saved.get("execution_venue", "paper"))
        live_auto = self.live_auto_status(exchange_status)
        return {
            **saved,
            "mode": self.instance_mode,
            "instance_mode": self.instance_mode,
            "live_enabled": bool(exchange_status.get("armed")),
            "live_trading_unlocked": live_unlock_enabled(),
            "LIVE_TRADING_UNLOCKED": live_unlock_enabled(),
            "execution_status": exchange_status,
            "watchlist": list(self._watchlist),
            "auto_enabled": self.trade_engine.auto_enabled if self.instance_mode == "PAPER" else False,
            "live_auto_enabled": bool(live_auto.get("enabled")),
            "live_auto": live_auto,
            "auto_margin_usdt": saved["margin_usdt"],
            "auto_leverage": saved["leverage"],
            "auto_tp_pct": saved["tp_pct"],
            "auto_sl_pct": saved["sl_pct"],
            "max_leverage": 50,
            "live_hard_max_margin_usdt": LIVE_HARD_MAX_MARGIN_USDT,
            "live_hard_max_leverage": LIVE_HARD_MAX_LEVERAGE,
            "live_hard_max_daily_loss_usdt": LIVE_HARD_MAX_DAILY_LOSS_USDT,
            "live_daily_loss_limit_usdt": risk["max_daily_loss_usdt"] if self.instance_mode == "LIVE" else saved["live_max_daily_loss_usdt"],
            "execution_prices": copy.deepcopy(self._live_price_cache),
            "execution_adapter_connected": bool(exchange_status.get("balance_verified")),
            "venue_execution_ready": bool(exchange_status.get("live_trading_supported") and exchange_status.get("live_unlocked") and exchange_status.get("armed")),
            "venue_note": exchange_status.get("note", ""),
            "daily_pnl_usdt": risk["daily_pnl_usdt"],
            "kill_switch_active": risk["kill_switch_active"],
            "fee_rate_per_side": FEE_RATE_PER_SIDE,
            "venue_fee_rate_per_side": self.trade_engine.fee_rate_per_side("LIVE"),
            "break_even_min_net_margin_return": BREAK_EVEN_MIN_NET_MARGIN_RETURN,
            "early_break_even_trigger_pct": EARLY_BREAK_EVEN_TRIGGER_FRACTION * 100.0,
            "early_break_even_lock_net_pct": EARLY_BREAK_EVEN_LOCK_FRACTION * 100.0,
            "trailing_activation_move_pct": float(saved["trail_start_pct"]),
            # Legacy compatibility alias for the formal trailing activation,
            # not the earlier fee-aware break-even trigger.
            "break_even_min_price_move": float(saved["trail_start_pct"]) / 100.0,
            # Compatibility aliases retain the older API's decimal fractions.
            "break_even_profit_buffer": float(saved["break_even_lock_net_pct"]) / 100.0,
            "trailing_distance_pct": float(saved["trail_distance_pct"]) / 100.0,
            "loss_reduction_after_seconds": float(saved["loss_reduction_sec"]),
            "loss_reduction_remaining_sl_ratio": max(
                0.0, min(1.0, 1.0 - float(saved["loss_reduction_factor"]) / 100.0)
            ),
            "symbol_cooldown_seconds": float(saved["cooldown_sec"]),
            "horizon_seconds": self.brain.horizon_seconds,
            "stop_hunt_fast_move_pct": float(self.db.get_setting(
                "stop_hunt_fast_move_pct", STOP_HUNT_FAST_MOVE_PCT
            ) or STOP_HUNT_FAST_MOVE_PCT),
            "starting_balance": self.trade_engine.starting_balance,
            "audit_log_path": str(self.audit.path),
            "synthetic_data_allowed": self.allow_synthetic,
        }

    def close(self) -> None:
        with self._lock:
            if self._close_complete or self._closed:
                return
            self._shutdown_requested = True
            self._closed = True
            self._live_auto_enabled = False
            self._live_auto_disabled_reason = "Runtime shutdown requested"
        self.audit_event("runtime_stop", {
            "service": "hyperflow-desk", "instance_mode": self.instance_mode,
        })
        self._live_monitor_stop.set()
        try:
            self._stop_hl_ws()
            self._stop_brain_c()
            self.stream.stop()
        finally:
            try:
                if self._live_monitor_thread is not None and self._live_monitor_thread is not threading.current_thread():
                    # Drain any in-flight exchange poll before closing SQLite.
                    # The monitor observes the stop event before its next poll.
                    with self._live_execution_lock:
                        self._live_armed_venue = None
                    self._live_monitor_thread.join()
                # Wait for an in-flight LIVE order preflight/fill verification
                # before closing SQLite; no new order can start after shutdown.
                with self._live_execution_lock:
                    self._live_auto_enabled = False
                    self._live_armed_venue = None
            finally:
                self.db.close()
                with self._lock:
                    self._close_complete = True
