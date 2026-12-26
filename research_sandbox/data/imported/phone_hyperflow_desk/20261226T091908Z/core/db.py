"""Small, dependency-free SQLite storage for HyperFlow Desk."""
from __future__ import annotations

import json
import math
import sqlite3
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .settings import DEFAULT_SETTINGS, FEE_RATE_PER_SIDE

DAILY_PNL_REFERENCE_MAX_AGE_SECONDS = 90.0
ROUND_TRIP_FEE_PCT = FEE_RATE_PER_SIDE * 2.0 * 100.0


def _wilson_interval(k: int, n: int, z: float = 1.96) -> tuple[float | None, float | None]:
    """فاصلهٔ اطمینان ویلسون ۹۵٪ برای نرخ موفقیت k از n (n=0 → بدون ادعا)."""
    if n <= 0:
        return None, None
    p = k / n
    denom = 1.0 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    margin = (z * math.sqrt(p * (1.0 - p) / n + z * z / (4 * n * n))) / denom
    return max(0.0, center - margin), min(1.0, center + margin)


def _json_dump(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _json_load(value: str | None, default: Any = None) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default


class Database:
    """Thread-safe wrapper around one SQLite connection.

    SQLite is deliberately the only persistence dependency. The connection is
    shared by the market worker and HTTP threads, with every operation guarded
    by an RLock. WAL lets readers continue while the stream commits new ticks.
    """

    def __init__(self, path: str | Path = "data/hyperflow.sqlite3") -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            self.path,
            timeout=10.0,
            check_same_thread=False,
            isolation_level=None,
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=10000")
            self._conn.execute("PRAGMA foreign_keys=ON")
        self._trade_closed_hooks: list = []
        self._create_schema()
        self._initialize_settings()

    def _create_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS market_ticks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                ts REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'OK',
                mid REAL,
                mark_price REAL,
                best_bid REAL,
                best_ask REAL,
                imbalance_5 REAL,
                imbalance_20 REAL,
                funding_rate REAL,
                open_interest REAL,
                oi_change_1m REAL,
                oi_change_5m REAL,
                payload_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_market_ticks_symbol_ts
                ON market_ticks(symbol, ts);
            CREATE INDEX IF NOT EXISTS idx_market_ticks_status
                ON market_ticks(status);

            CREATE TABLE IF NOT EXISTS signals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                ts REAL NOT NULL,
                side TEXT NOT NULL,
                probability REAL NOT NULL,
                pattern_key TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'PENDING',
                outcome REAL,
                resolved_at REAL,
                snapshot_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_signals_symbol_ts ON signals(symbol, ts);
            CREATE INDEX IF NOT EXISTS idx_signals_status ON signals(status);

            CREATE TABLE IF NOT EXISTS patterns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                ts REAL NOT NULL,
                pattern_key TEXT NOT NULL,
                side TEXT NOT NULL,
                probability REAL NOT NULL,
                signal_id INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'PENDING',
                outcome REAL,
                features_json TEXT NOT NULL,
                FOREIGN KEY(signal_id) REFERENCES signals(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_patterns_symbol_ts ON patterns(symbol, ts);
            CREATE INDEX IF NOT EXISTS idx_patterns_status ON patterns(status);
            CREATE INDEX IF NOT EXISTS idx_patterns_key ON patterns(pattern_key);

            CREATE TABLE IF NOT EXISTS pattern_stats (
                pattern_key TEXT PRIMARY KEY,
                samples_seen INTEGER NOT NULL DEFAULT 0,
                net_return_mean REAL,
                flow_exit_samples INTEGER NOT NULL DEFAULT 0,
                flow_exit_mean REAL,
                updated_at REAL NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS b4_edge_bank (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                pattern_key TEXT NOT NULL,
                market_regime TEXT NOT NULL,
                regime_family TEXT NOT NULL,
                source_mode TEXT NOT NULL,
                outcome_ts REAL NOT NULL,
                outcome REAL,
                net_return_after_fees REAL NOT NULL,
                win INTEGER NOT NULL,
                brain_id TEXT NOT NULL,
                source_ref TEXT UNIQUE
            );
            CREATE INDEX IF NOT EXISTS idx_b4_edge_bank_lookup
                ON b4_edge_bank(pattern_key, market_regime, outcome_ts);

            CREATE TABLE IF NOT EXISTS epm_versions (
                version_id TEXT PRIMARY KEY,
                parent_version_id TEXT,
                pattern_id TEXT NOT NULL,
                pattern_key TEXT NOT NULL,
                pattern_family TEXT NOT NULL,
                pattern_version INTEGER NOT NULL,
                brain_id TEXT NOT NULL,
                project_id TEXT NOT NULL,
                source_exchange TEXT NOT NULL,
                target_exchange TEXT NOT NULL,
                source_mode TEXT NOT NULL,
                feedback_owner TEXT NOT NULL,
                schema_version TEXT NOT NULL,
                snapshot_type TEXT NOT NULL,
                market_regime TEXT NOT NULL,
                whale_regime TEXT NOT NULL,
                market_conditions_json TEXT NOT NULL DEFAULT '{}',
                weights_json TEXT NOT NULL DEFAULT '{}',
                training_state_json TEXT NOT NULL DEFAULT '{}',
                params_json TEXT NOT NULL DEFAULT '{}',
                oos_metrics_json TEXT,
                trigger_reason TEXT NOT NULL DEFAULT '',
                content_sha256 TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'UNVALIDATED',
                recommended_for_b4_review INTEGER NOT NULL DEFAULT 0,
                is_active INTEGER NOT NULL DEFAULT 0,
                created_ts REAL NOT NULL,
                UNIQUE(pattern_key, content_sha256)
            );
            CREATE INDEX IF NOT EXISTS idx_epm_versions_lookup
                ON epm_versions(pattern_key, market_regime, whale_regime, created_ts);

            CREATE TABLE IF NOT EXISTS epm_outcomes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                brain_id TEXT NOT NULL,
                project_id TEXT NOT NULL,
                source_exchange TEXT NOT NULL,
                target_exchange TEXT NOT NULL,
                source_mode TEXT NOT NULL,
                signal_id TEXT NOT NULL,
                pattern_id TEXT NOT NULL,
                pattern_key TEXT NOT NULL,
                pattern_version TEXT NOT NULL,
                parent_version_id TEXT,
                outcome_id TEXT NOT NULL,
                outcome_exchange TEXT NOT NULL,
                signal_ts REAL NOT NULL,
                entry_ts REAL NOT NULL,
                outcome_ts REAL NOT NULL,
                as_of_ts REAL NOT NULL,
                market_regime TEXT NOT NULL,
                whale_regime TEXT NOT NULL,
                gross_return_pct REAL,
                fees_pct REAL NOT NULL DEFAULT 0.0,
                slippage_pct REAL NOT NULL DEFAULT 0.0,
                funding_pct REAL NOT NULL DEFAULT 0.0,
                net_return_pct REAL NOT NULL,
                win INTEGER NOT NULL,
                feedback_owner TEXT NOT NULL,
                schema_version TEXT NOT NULL,
                UNIQUE(brain_id, pattern_version, outcome_id)
            );
            CREATE INDEX IF NOT EXISTS idx_epm_outcomes_lookup
                ON epm_outcomes(pattern_key, pattern_version, outcome_ts);

            CREATE TABLE IF NOT EXISTS epm_audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                event_type TEXT NOT NULL,
                migration_id TEXT,
                pattern_key TEXT,
                version_id TEXT,
                details_json TEXT NOT NULL DEFAULT '{}'
            );
            CREATE INDEX IF NOT EXISTS idx_epm_audit_ts ON epm_audit_log(ts);

            CREATE TABLE IF NOT EXISTS flow_feature_stats (
                feature_name TEXT PRIMARY KEY,
                feature_active_count INTEGER NOT NULL DEFAULT 0,
                feature_weight_history TEXT NOT NULL DEFAULT '[]',
                updated_at REAL NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                ts REAL NOT NULL,
                opened_at REAL NOT NULL,
                closed_at REAL,
                side TEXT NOT NULL,
                mode TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'OPEN',
                margin_usdt REAL NOT NULL,
                notional_usdt REAL NOT NULL,
                leverage REAL NOT NULL,
                quantity REAL NOT NULL,
                entry_price REAL NOT NULL,
                current_price REAL NOT NULL,
                tp_price REAL NOT NULL,
                tp_enabled INTEGER NOT NULL DEFAULT 1,
                sl_price REAL NOT NULL,
                initial_sl_price REAL NOT NULL,
                peak_price REAL NOT NULL,
                break_even INTEGER NOT NULL DEFAULT 0,
                trail_activated_at REAL,
                trail_activation_price REAL,
                flow_exit_ts REAL,
                flow_exit_price REAL,
                flow_exit_pnl_pct REAL,
                realized_price REAL,
                realized_pnl_pct REAL,
                realized_pnl REAL NOT NULL DEFAULT 0,
                unrealized_pnl REAL NOT NULL DEFAULT 0,
                fees_estimate REAL NOT NULL DEFAULT 0,
                fees_final REAL,
                exit_price_estimated INTEGER,
                exit_price_source TEXT,
                pattern_key TEXT,
                signal_id INTEGER,
                close_reason TEXT,
                snapshot_json TEXT NOT NULL,
                FOREIGN KEY(signal_id) REFERENCES signals(id)
            );
            CREATE INDEX IF NOT EXISTS idx_trades_symbol_ts ON trades(symbol, ts);
            CREATE INDEX IF NOT EXISTS idx_trades_status ON trades(status);
            CREATE INDEX IF NOT EXISTS idx_trades_mode ON trades(mode);
            CREATE INDEX IF NOT EXISTS idx_trades_symbol_closed_at ON trades(symbol, closed_at);
            CREATE INDEX IF NOT EXISTS idx_trades_closed_at ON trades(closed_at);

            CREATE TABLE IF NOT EXISTS training_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                ts REAL NOT NULL,
                price REAL NOT NULL,
                features_json TEXT NOT NULL,
                signal_id INTEGER,
                status TEXT NOT NULL DEFAULT 'PENDING',
                label INTEGER,
                return_pct REAL,
                trained_at REAL,
                FOREIGN KEY(signal_id) REFERENCES signals(id)
            );
            CREATE INDEX IF NOT EXISTS idx_training_symbol_ts
                ON training_samples(symbol, ts);
            CREATE INDEX IF NOT EXISTS idx_training_status ON training_samples(status);

            CREATE TABLE IF NOT EXISTS pattern_blocks (
                pattern_key TEXT PRIMARY KEY,
                is_blocked INTEGER NOT NULL DEFAULT 1,
                reason TEXT NOT NULL DEFAULT '',
                updated_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_pattern_blocks_status
                ON pattern_blocks(is_blocked);

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL,
                updated_at REAL NOT NULL
            );

            -- ==== مغز سوم: sessionهای مشاهدهٔ بیت‌یونیکس (سایه؛ هرگز سفارش) ====
            -- هر رکورد ts+symbol+source+quality؛ انتساب قطعی به مغز/سیگنال/الگوی
            -- مبدأ (origin_*) — نه تطبیق مبهم symbol+ts. پایان ترید مجازی ≠ پایان
            -- مشاهده؛ lifecycle مستقل (status/close_rule/closed_ts).
            CREATE TABLE IF NOT EXISTS observation_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                experiment_id TEXT NOT NULL DEFAULT 'default',
                origin_kind TEXT NOT NULL DEFAULT 'SIGNAL',
                origin_brain_id TEXT NOT NULL DEFAULT 'v1',
                origin_signal_id INTEGER,
                origin_event_id TEXT,
                pattern_key TEXT NOT NULL DEFAULT '',
                side TEXT NOT NULL DEFAULT '',
                symbol TEXT NOT NULL,
                opened_ts REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'OPEN',
                close_rule TEXT NOT NULL DEFAULT 'hold_max_profit',
                closed_ts REAL,
                outcome_class TEXT,
                outcome_detail_json TEXT,
                hyper_price_at_open REAL,
                bitunix_price_at_open REAL,
                basis_at_open REAL,
                spread_pct REAL,
                gap_verdict TEXT,
                converged_ts REAL,
                hyper_close_ts REAL,
                hyper_close_price REAL,
                bitunix_decision TEXT,
                bitunix_close_ts REAL,
                bitunix_close_price REAL,
                pnl_hyper_pct REAL,
                pnl_bitunix_pct REAL,
                pnl_delta_pct REAL,
                source TEXT,
                quality TEXT,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_obs_sessions_symbol_ts
                ON observation_sessions(symbol, opened_ts);
            CREATE INDEX IF NOT EXISTS idx_obs_sessions_status
                ON observation_sessions(status);
            -- مشاهدات خام (حتی زیر آستانه — هرگز دور ریخته نمی‌شوند).
            CREATE TABLE IF NOT EXISTS observation_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL,
                ts REAL NOT NULL,
                symbol TEXT NOT NULL,
                phase TEXT NOT NULL DEFAULT 'TICK',
                price REAL,
                mark_price REAL,
                spread_pct REAL,
                movement_pct REAL,
                basis_pct REAL,
                meaningful INTEGER NOT NULL DEFAULT 0,
                payload_json TEXT,
                source TEXT,
                quality TEXT,
                created_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_obs_events_session_ts
                ON observation_events(session_id, ts);
            CREATE UNIQUE INDEX IF NOT EXISTS ux_obs_events_dedupe
                ON observation_events(session_id, ts, phase, source);
            """
        )
        trade_columns = {
            row["name"] for row in self._conn.execute("PRAGMA table_info(trades)").fetchall()
        }
        if "tp_enabled" not in trade_columns:
            # Additive migration keeps existing paper trades and audit history intact.
            self._conn.execute(
                "ALTER TABLE trades ADD COLUMN tp_enabled INTEGER NOT NULL DEFAULT 1"
            )
        trade_observability_columns = {
            "trail_activated_at": "REAL",
            "trail_activation_price": "REAL",
            "flow_exit_ts": "REAL",
            "flow_exit_price": "REAL",
            "flow_exit_pnl_pct": "REAL",
            "realized_price": "REAL",
            "realized_pnl_pct": "REAL",
            "fees_final": "REAL",
            "exit_price_estimated": "INTEGER",
            "exit_price_source": "TEXT",
        }
        for name, declaration in trade_observability_columns.items():
            if name not in trade_columns:
                self._conn.execute(
                    f"ALTER TABLE trades ADD COLUMN {name} {declaration}"
                )
        # Before this migration, current_price already held the closing fill on
        # closed trades; expose that legacy value under the explicit field too.
        self._conn.execute(
            """UPDATE trades SET
                 realized_price=COALESCE(realized_price, current_price),
                 realized_pnl_pct=COALESCE(
                     realized_pnl_pct,
                     CASE WHEN notional_usdt>0
                          THEN (realized_pnl / notional_usdt) * 100.0 END
                 )
               WHERE status='CLOSED'
                 AND (realized_price IS NULL OR realized_pnl_pct IS NULL)"""
        )

        # --- Provenance package (user-approved 2026-12-17): ts+symbol+source+quality per
        # record, with dedupe keys. Columns are nullable so archive rows keep NULL =
        # "provenance unknown" (honest) and never collide in the unique indexes below.
        for provenance_table in ("market_ticks", "signals", "trades"):
            provenance_columns = {
                row["name"]
                for row in self._conn.execute(
                    f"PRAGMA table_info({provenance_table})"
                ).fetchall()
            }
            if "source" not in provenance_columns:
                self._conn.execute(
                    f"ALTER TABLE {provenance_table} ADD COLUMN source TEXT"
                )
            if "quality" not in provenance_columns:
                self._conn.execute(
                    f"ALTER TABLE {provenance_table} ADD COLUMN quality TEXT"
                )
        # Dedupe-key unique indexes are created in _ensure_brain_columns (after the
        # brain_id migration) — SQLite needs every referenced column to exist first.
        # trades: provenance columns only — double-open is prevented by the engine's
        # state machine; a timestamp unique key could false-positive on legit re-entries.

        pattern_stats_columns = {
            row["name"] for row in self._conn.execute("PRAGMA table_info(pattern_stats)").fetchall()
        }
        if "flow_exit_samples" not in pattern_stats_columns:
            self._conn.execute(
                "ALTER TABLE pattern_stats ADD COLUMN flow_exit_samples INTEGER NOT NULL DEFAULT 0"
            )
        if "flow_exit_mean" not in pattern_stats_columns:
            self._conn.execute("ALTER TABLE pattern_stats ADD COLUMN flow_exit_mean REAL")
        epm_ver_columns = {
            row["name"] for row in self._conn.execute("PRAGMA table_info(epm_versions)").fetchall()
        }
        if epm_ver_columns and "status" not in epm_ver_columns:
            self._conn.execute(
                "ALTER TABLE epm_versions ADD COLUMN status TEXT NOT NULL DEFAULT 'UNVALIDATED'"
            )
        if epm_ver_columns and "recommended_for_b4_review" not in epm_ver_columns:
            self._conn.execute(
                "ALTER TABLE epm_versions ADD COLUMN recommended_for_b4_review INTEGER NOT NULL DEFAULT 0"
            )
        self._conn.execute(
            """CREATE INDEX IF NOT EXISTS idx_trades_pending_flow_exit
               ON trades(symbol, trail_activated_at)
               WHERE trail_activated_at IS NOT NULL AND flow_exit_pnl_pct IS NULL"""
        )

        # Rebuild aggregate metrics from retained per-signal rows on upgrade.
        # INSERT OR IGNORE keeps already-maintained aggregates untouched.
        self._conn.execute(
            """INSERT OR IGNORE INTO pattern_stats
               (pattern_key, samples_seen, net_return_mean, updated_at)
               SELECT pattern_key,
                      SUM(CASE WHEN status='RESOLVED' THEN 1 ELSE 0 END),
                      AVG(CASE WHEN status='RESOLVED' THEN outcome - ? END),
                      ?
               FROM patterns
               GROUP BY pattern_key""",
            (ROUND_TRIP_FEE_PCT, time.time()),
        )
        # Restore shadow-flow aggregates from trade rows when upgrading a DB
        # that already contains comparison observations.
        self._conn.execute(
            """INSERT INTO pattern_stats
               (pattern_key, samples_seen, net_return_mean, flow_exit_samples,
                flow_exit_mean, updated_at)
               SELECT pattern_key, 0, NULL, COUNT(*), AVG(flow_exit_pnl_pct), ?
               FROM trades
               WHERE pattern_key IS NOT NULL AND flow_exit_pnl_pct IS NOT NULL
               GROUP BY pattern_key
               ON CONFLICT(pattern_key) DO UPDATE SET
                 flow_exit_samples=excluded.flow_exit_samples,
                 flow_exit_mean=excluded.flow_exit_mean,
                 updated_at=excluded.updated_at""",
            (time.time(),),
        )

        self._ensure_brain_columns()
        self._ensure_insight_tables()
        self._ensure_bx_tables()
        self._ensure_query_indexes()

    def _ensure_insight_tables(self) -> None:
        """==== نظارت مغزها: fingerprint + snapshot لحظه کشف + کالیبراسیون ====

        این بخش داده‌های «داشبورد نظارتی» را نگه می‌دارد:
        - fingerprint: زیرالگوی هر سیگنال تا تغییرات جزئی (دیوار جعلی و ...)
          با آمار الگوی والد قاطی نشود (جداسازی خودکار + هشدار واگرایی).
        - signal_snapshots: قیمت‌ها و ویژگی‌های بازار «در لحظه کشف سیگنال».
        - calibration_stats: نرخ برد تجربی هر سطح اطمینان هر مغز (یادگیری
          کالیبراسیونی — از جمله مغز سوم روی قیمت‌های بیت‌یونیکس).
        """
        signal_columns = {
            row[1] for row in self._conn.execute("PRAGMA table_info(signals)").fetchall()
        }
        if "fingerprint" not in signal_columns:
            self._conn.execute(
                "ALTER TABLE signals ADD COLUMN fingerprint TEXT NOT NULL DEFAULT ''"
            )
        if "brain_c_score" not in signal_columns:
            self._conn.execute("ALTER TABLE signals ADD COLUMN brain_c_score REAL")
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS signal_snapshots (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   signal_id INTEGER NOT NULL UNIQUE,
                   ts REAL NOT NULL,
                   symbol TEXT NOT NULL,
                   brain_id TEXT NOT NULL DEFAULT 'v1',
                   pattern_key TEXT NOT NULL DEFAULT '',
                   fingerprint TEXT NOT NULL DEFAULT '',
                   quality TEXT NOT NULL DEFAULT 'REALTIME',
                   features_json TEXT NOT NULL,
                   FOREIGN KEY(signal_id) REFERENCES signals(id) ON DELETE CASCADE
               )"""
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_signal_snapshots_ts ON signal_snapshots(ts)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_signal_snapshots_fp ON signal_snapshots(fingerprint)"
        )
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS calibration_stats (
                   brain TEXT NOT NULL,
                   bucket INTEGER NOT NULL,
                   samples INTEGER NOT NULL DEFAULT 0,
                   wins REAL NOT NULL DEFAULT 0,
                   updated_at REAL NOT NULL DEFAULT 0,
                   PRIMARY KEY (brain, bucket)
               )"""
        )

    def _ensure_query_indexes(self) -> None:
        """==== PERFORMANCE / سرعت: hot-path indexes + planner statistics ====

        بازبینی سرعت: کوئری‌های داشبورد بدون فیلتر نماد «آخرین رکوردها» را با
        ORDER BY ts DESC می‌گیرند؛ این مسیرها ایندکس ts اختصاصی لازم دارند.
        از ANALYZE کامل در هر startup پرهیز می‌کنیم: روی دیتابیس چندگیگابایتی
        Termux ممکن است قبل از شنیدن پورت، دقیقه‌ها CPU و I/O مصرف کند.
        PRAGMA optimize به‌روزرسانی آمار را به‌صورت bounded و SQLite-managed انجام می‌دهد.
        """
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_signals_ts ON signals(ts)")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_trades_ts ON trades(ts)")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_training_ts ON training_samples(ts)")
        self._conn.execute("PRAGMA optimize")

    def _ensure_brain_columns(self) -> None:
        """Add the dual-brain ``brain_id`` columns to legacy tables (idempotent)."""
        for table in ("signals", "trades"):
            columns = {
                row[1] for row in self._conn.execute(f"PRAGMA table_info({table})").fetchall()
            }
            if "brain_id" not in columns:
                self._conn.execute(
                    f"ALTER TABLE {table} ADD COLUMN brain_id TEXT NOT NULL DEFAULT 'v1'"
                )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_trades_brain_id ON trades(brain_id)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_signals_brain_id ON signals(brain_id)"
        )
        # Provenance dedupe keys (user-approved integrity package). Created here —
        # after the brain_id migration — because the signals key includes brain_id.
        # SQLite treats NULLs as distinct, so archive rows (NULL source/quality)
        # never conflict with each other or with new provenance-tagged rows.
        self._conn.execute(
            """CREATE UNIQUE INDEX IF NOT EXISTS ux_market_ticks_dedupe
               ON market_ticks(symbol, ts, source, quality)"""
        )
        self._conn.execute(
            """CREATE UNIQUE INDEX IF NOT EXISTS ux_signals_dedupe
               ON signals(symbol, ts, pattern_key, brain_id, side, source)"""
        )

    def _initialize_settings(self) -> None:
        """Seed missing settings without overwriting saved values.

        ``auto_enabled`` was the legacy key used before AUTO state was given an
        explicit persistent name. Copy it once so existing installations keep
        their selected state across upgrades.
        """
        self._upgrade_retuned_defaults()
        missing: dict[str, Any] = {}
        sentinel = object()
        legacy_auto = self.get_setting("auto_enabled", None)
        for key, default in DEFAULT_SETTINGS.items():
            if self.get_setting(key, sentinel) is sentinel:
                if key == "auto_enabled_persist" and legacy_auto is not None:
                    missing[key] = bool(legacy_auto)
                else:
                    missing[key] = default
        if missing:
            self.set_settings(missing)

    def _upgrade_retuned_defaults(self) -> None:
        """Upgrade unchanged legacy defaults to the retuned scalp envelope.

        Only values that still equal the old default are rewritten, so any
        operator customization survives the upgrade untouched.
        """
        sentinel = object()
        retuned = (
            ("tp_pct", 0.80, 1.00),
            ("sl_pct", 0.40, 0.30),
            ("trail_start_pct", 0.35, 0.25),
            ("trail_distance_pct", 0.25, 0.15),
            ("loss_reduction_sec", 300.0, 180.0),
            ("loss_reduction_factor", 40.0, 50.0),
            ("max_open_positions", 3, 2),
        )
        updates: dict[str, Any] = {}
        for key, old_default, new_default in retuned:
            stored = self.get_setting(key, sentinel)
            if stored is not sentinel and stored == old_default and stored != new_default:
                updates[key] = new_default
        if updates:
            self.set_settings(updates)

    def initialize_feature_observability(
        self,
        feature_names: Iterable[str],
        active_epsilon: float = 1e-9,
    ) -> dict[str, dict[str, Any]]:
        """Create feature counters and backfill them once from trained history."""
        names = tuple(dict.fromkeys(str(name) for name in feature_names if str(name)))
        if not names:
            return {}
        threshold = abs(float(active_epsilon))
        now = time.time()
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                existing = self._conn.execute(
                    "SELECT feature_name FROM flow_feature_stats LIMIT 1"
                ).fetchone()
                active_counts = {name: 0 for name in names}
                if existing is None:
                    rows = self._conn.execute(
                        "SELECT features_json FROM training_samples WHERE status='TRAINED'"
                    ).fetchall()
                    for row in rows:
                        features = _json_load(row["features_json"], {})
                        if not isinstance(features, dict):
                            continue
                        for name in names:
                            try:
                                value = float(features.get(name, 0.0))
                            except (TypeError, ValueError, OverflowError):
                                continue
                            if math.isfinite(value) and abs(value) > threshold:
                                active_counts[name] += 1
                for name in names:
                    self._conn.execute(
                        """INSERT OR IGNORE INTO flow_feature_stats
                           (feature_name, feature_active_count, feature_weight_history, updated_at)
                           VALUES (?, ?, '[]', ?)""",
                        (name, active_counts[name], now),
                    )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return self.get_feature_observability(names)

    def get_feature_observability(
        self, feature_names: Iterable[str] | None = None
    ) -> dict[str, dict[str, Any]]:
        names = tuple(dict.fromkeys(str(name) for name in feature_names or () if str(name)))
        with self._lock:
            if names:
                placeholders = ",".join("?" for _ in names)
                rows = self._conn.execute(
                    f"SELECT * FROM flow_feature_stats WHERE feature_name IN ({placeholders})",
                    names,
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM flow_feature_stats ORDER BY feature_name"
                ).fetchall()
        result = {
            name: {
                "feature_active_count": 0,
                "feature_weight_history": [],
                "updated_at": 0.0,
            }
            for name in names
        }
        for row in rows:
            history = _json_load(row["feature_weight_history"], [])
            result[row["feature_name"]] = {
                "feature_active_count": max(0, int(row["feature_active_count"] or 0)),
                "feature_weight_history": history if isinstance(history, list) else [],
                "updated_at": float(row["updated_at"] or 0.0),
            }
        return result

    def record_feature_activity(self, active_features: Iterable[str]) -> None:
        names = tuple(dict.fromkeys(str(name) for name in active_features if str(name)))
        if not names:
            return
        now = time.time()
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.executemany(
                    """INSERT INTO flow_feature_stats
                       (feature_name, feature_active_count, feature_weight_history, updated_at)
                       VALUES (?, 1, '[]', ?)
                       ON CONFLICT(feature_name) DO UPDATE SET
                         feature_active_count=flow_feature_stats.feature_active_count+1,
                         updated_at=excluded.updated_at""",
                    ((name, now) for name in names),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def append_feature_weight_history(
        self,
        weights: dict[str, float],
        sample_count: int,
        max_points: int = 40,
        *,
        only_if_empty: bool = False,
    ) -> None:
        """Persist one compact weight checkpoint per feature, retaining a bounded tail."""
        if max_points < 1:
            return
        checkpoint = max(0, int(sample_count))
        now = time.time()
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                for name, raw_weight in weights.items():
                    try:
                        weight = float(raw_weight)
                    except (TypeError, ValueError, OverflowError):
                        continue
                    if not math.isfinite(weight):
                        continue
                    row = self._conn.execute(
                        "SELECT feature_weight_history FROM flow_feature_stats WHERE feature_name=?",
                        (str(name),),
                    ).fetchone()
                    history = _json_load(row[0], []) if row else []
                    if not isinstance(history, list):
                        history = []
                    if only_if_empty and history:
                        continue
                    point = {"sample_count": checkpoint, "weight": weight}
                    if (
                        history and isinstance(history[-1], dict)
                        and int(history[-1].get("sample_count", -1)) == checkpoint
                    ):
                        history[-1] = point
                    else:
                        history.append(point)
                    history = history[-max_points:]
                    self._conn.execute(
                        """INSERT INTO flow_feature_stats
                           (feature_name, feature_active_count, feature_weight_history, updated_at)
                           VALUES (?, 0, ?, ?)
                           ON CONFLICT(feature_name) DO UPDATE SET
                             feature_weight_history=excluded.feature_weight_history,
                             updated_at=excluded.updated_at""",
                        (str(name), _json_dump(history), now),
                    )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    @staticmethod
    def _row_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
        return dict(row) if row is not None else None

    @staticmethod
    def _decode_trade(row: sqlite3.Row | dict[str, Any] | None) -> dict[str, Any] | None:
        if row is None:
            return None
        result = dict(row)
        result["snapshot"] = _json_load(result.pop("snapshot_json", "{}"), {})
        result["break_even"] = bool(result.get("break_even"))
        if not result["break_even"]:
            initial_stop = float(result.get("initial_sl_price") or 0.0)
            current_stop = float(result.get("sl_price") or 0.0)
            entry = float(result.get("entry_price") or 0.0)
            epsilon = entry * 1e-12
            result["loss_reduced"] = (
                current_stop > initial_stop + epsilon
                if result.get("side") == "LONG"
                else current_stop < initial_stop - epsilon
            )
        else:
            result["loss_reduced"] = False
        result["tp_enabled"] = bool(result.get("tp_enabled", 1))
        result["brain_id"] = result.get("brain_id") or "v1"
        if result.get("exit_price_estimated") is not None:
            result["exit_price_estimated"] = bool(result["exit_price_estimated"])
        if not result["tp_enabled"]:
            # Expose TP=None in the API/forensics while retaining the original
            # numeric target in the existing NOT NULL SQLite column.
            result["tp_price"] = None
        return result

    def insert_tick(self, snapshot: dict[str, Any]) -> int:
        """Insert one market tick with provenance (source/quality) and dedupe.

        INSERT OR IGNORE + ux_market_ticks_dedupe(symbol, ts, source, quality)
        blocks duplicate ingestion of the same event. quality reflects the ingest
        validator's verdict; stale/disconnect paths must pass STALE/INVALID —
        never record an unverified value as OK.
        """
        with self._lock:
            cur = self._conn.execute(
                """INSERT OR IGNORE INTO market_ticks
                   (symbol, ts, status, mid, mark_price, best_bid, best_ask,
                    imbalance_5, imbalance_20, funding_rate, open_interest,
                    oi_change_1m, oi_change_5m, payload_json, source, quality)
                   VALUES (?, ?, 'OK', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    snapshot["symbol"], float(snapshot["ts"]),
                    snapshot.get("mid"), snapshot.get("mark_price"),
                    snapshot.get("best_bid"), snapshot.get("best_ask"),
                    snapshot.get("imbalance_5"), snapshot.get("imbalance_20"),
                    snapshot.get("funding_rate"), snapshot.get("open_interest"),
                    snapshot.get("oi_change_1m"), snapshot.get("oi_change_5m"),
                    _json_dump(snapshot),
                    snapshot.get("source"),
                    snapshot.get("quality") or "OK",
                ),
            )
            return int(cur.lastrowid)

    def latest_ticks(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT t.payload_json FROM market_ticks t
                   JOIN (SELECT symbol, MAX(ts) AS latest_ts FROM market_ticks GROUP BY symbol) x
                   ON x.symbol=t.symbol AND x.latest_ts=t.ts"""
            ).fetchall()
        result: dict[str, dict[str, Any]] = {}
        for row in rows:
            payload = _json_load(row["payload_json"], {})
            if payload.get("symbol"):
                result[payload["symbol"]] = payload
        return result

    def get_history(self, symbol: str, limit: int = 240) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 1000))
        with self._lock:
            rows = self._conn.execute(
                """SELECT ts, mid, mark_price, best_bid, best_ask,
                          imbalance_5, imbalance_20
                   FROM market_ticks WHERE symbol=? ORDER BY ts DESC LIMIT ?""",
                (symbol, limit),
            ).fetchall()
        return [dict(row) for row in reversed(rows)]

    def get_full_ticks(self, symbol: str | None = None, limit: int | None = 500) -> list[dict[str, Any]]:
        """Return persisted market snapshots; pass ``None`` for the full history."""
        if limit is not None:
            limit = max(1, min(int(limit), 10_000))
        sql = "SELECT payload_json FROM market_ticks"
        params: list[Any] = []
        if symbol:
            sql += " WHERE symbol=?"
            params.append(symbol)
        sql += " ORDER BY ts DESC"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        result = [_json_load(row["payload_json"], {}) for row in reversed(rows)]
        return [item for item in result if isinstance(item, dict)]

    def oi_at_or_before(self, symbol: str, ts: float) -> float | None:
        with self._lock:
            row = self._conn.execute(
                """SELECT open_interest FROM market_ticks
                   WHERE symbol=? AND ts<=? AND open_interest IS NOT NULL
                   ORDER BY ts DESC LIMIT 1""",
                (symbol, float(ts)),
            ).fetchone()
        return float(row[0]) if row and row[0] is not None else None

    def market_reference_at_or_before(self, symbol: str, ts: float) -> dict[str, Any] | None:
        """Return the latest persisted price/OI observation at or before a cutoff."""
        with self._lock:
            row = self._conn.execute(
                """SELECT ts, COALESCE(mark_price, mid) AS price, open_interest
                   FROM market_ticks
                   WHERE symbol=? AND ts<=?
                     AND (COALESCE(mark_price, mid)>0 OR open_interest IS NOT NULL)
                   ORDER BY ts DESC LIMIT 1""",
                (symbol, float(ts)),
            ).fetchone()
        if row is None:
            return None
        return {
            "ts": float(row["ts"]),
            "price": float(row["price"]) if row["price"] is not None else None,
            "open_interest": float(row["open_interest"]) if row["open_interest"] is not None else None,
        }

    def price_at_or_after(self, symbol: str, ts: float) -> float | None:
        with self._lock:
            row = self._conn.execute(
                """SELECT COALESCE(mark_price, mid) AS price FROM market_ticks
                   WHERE symbol=? AND ts>=? AND COALESCE(mark_price, mid)>0
                   ORDER BY ts ASC LIMIT 1""",
                (symbol, float(ts)),
            ).fetchone()
        return float(row[0]) if row and row[0] is not None else None

    def record_signal(
        self,
        snapshot: dict[str, Any],
        side: str,
        probability: float,
        pattern_key: str,
        features: dict[str, float],
        brain_id: str = "v1",
        fingerprint: str = "",
        brain_c_score: float | None = None,
    ) -> int:
        encoded_snapshot = _json_dump(snapshot)
        encoded_features = _json_dump(features)
        signal_source = snapshot.get("source")
        signal_quality = snapshot.get("quality") or "OK"
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                # Dedupe (ts+symbol+source lineage): the same event re-ingested must
                # return the original signal id, never a second row (ux_signals_dedupe).
                existing = self._conn.execute(
                    """SELECT id FROM signals
                       WHERE symbol=? AND ts=? AND pattern_key=? AND brain_id=?
                         AND side=? AND source IS ?""",
                    (snapshot["symbol"], float(snapshot["ts"]), pattern_key,
                     str(brain_id or "v1"), side, signal_source),
                ).fetchone()
                if existing is not None:
                    self._conn.commit()
                    return int(existing["id"])
                cur = self._conn.execute(
                    """INSERT INTO signals
                       (symbol, ts, side, probability, pattern_key, status, snapshot_json, brain_id,
                        fingerprint, brain_c_score, source, quality)
                       VALUES (?, ?, ?, ?, ?, 'PENDING', ?, ?, ?, ?, ?, ?)""",
                    (snapshot["symbol"], float(snapshot["ts"]), side,
                     float(probability), pattern_key, encoded_snapshot,
                     str(brain_id or "v1"),
                     str(fingerprint or ""),
                     None if brain_c_score is None else float(brain_c_score),
                     signal_source, signal_quality),
                )
                signal_id = int(cur.lastrowid)
                self._conn.execute(
                    """INSERT INTO patterns
                       (symbol, ts, pattern_key, side, probability, signal_id,
                        status, features_json)
                       VALUES (?, ?, ?, ?, ?, ?, 'PENDING', ?)""",
                    (snapshot["symbol"], float(snapshot["ts"]), pattern_key, side,
                     float(probability), signal_id, encoded_features),
                )
                self._conn.execute(
                    """INSERT OR IGNORE INTO pattern_stats
                       (pattern_key, samples_seen, net_return_mean, updated_at)
                       VALUES (?, 0, NULL, ?)""",
                    (pattern_key, time.time()),
                )
                self._conn.commit()
                return signal_id
            except Exception:
                self._conn.rollback()
                raise

    def get_signal(self, signal_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM signals WHERE id=?", (int(signal_id),)).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["snapshot"] = _json_load(item.pop("snapshot_json"), {})
        item["brain_id"] = item.get("brain_id") or "v1"
        return item

    def get_signals(
        self,
        limit: int = 50,
        symbol: str | None = None,
        brain_id: str | None = None,
        before_ts: float | None = None,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 250))
        sql = "SELECT * FROM signals"
        params: list[Any] = []
        filters = []
        if symbol:
            filters.append("symbol=?")
            params.append(symbol)
        if brain_id:
            filters.append("brain_id=?")
            params.append(str(brain_id))
        if before_ts is not None:
            filters.append("ts<=?")
            params.append(float(before_ts))
        if filters:
            sql += " WHERE " + " AND ".join(filters)
        # ``get_all_signals`` historically returned ts ASC, id ASC.  The B4
        # callers take the tail of that sequence; DESC/id DESC is the exact
        # bounded equivalent, including signals with identical timestamps.
        sql += " ORDER BY ts DESC, id DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["snapshot"] = _json_load(item.pop("snapshot_json"), {})
            result.append(item)
        return result

    def get_all_signals(
        self, symbol: str | None = None, since: float | None = None
    ) -> list[dict[str, Any]]:
        """Return signals with snapshots, optionally filtered in SQLite.

        The optional lower bound is used by the observer dashboard.  Keeping
        the filter in SQL avoids materializing years of large snapshot JSON on
        a phone just to discard it again in Python.
        """
        clauses: list[str] = []
        params: list[Any] = []
        if symbol:
            clauses.append("symbol=?")
            params.append(symbol.upper())
        if since is not None:
            clauses.append("ts>=?")
            params.append(float(since))
        sql = "SELECT * FROM signals"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY ts ASC, id ASC"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["snapshot"] = _json_load(item.pop("snapshot_json"), {})
            result.append(item)
        return result

    # ==== داشبورد نظارتی: snapshot لحظه کشف + کالیبراسیون ====

    def insert_signal_snapshot(self, payload: dict[str, Any]) -> int | None:
        """ذخیره snapshot بازار در لحظه کشف سیگنال (یک‌تا per signal_id — dedupe)."""
        signal_id = payload.get("signal_id")
        if signal_id is None:
            return None
        with self._lock:
            try:
                cur = self._conn.execute(
                    """INSERT OR REPLACE INTO signal_snapshots
                       (signal_id, ts, symbol, brain_id, pattern_key, fingerprint,
                        quality, features_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        int(signal_id),
                        float(payload.get("ts") or time.time()),
                        str(payload.get("symbol", "")).upper(),
                        str(payload.get("brain_id", "v1")),
                        str(payload.get("pattern_key", "")),
                        str(payload.get("fingerprint", "")),
                        str(payload.get("quality", "REALTIME")),
                        _json_dump(payload),
                    ),
                )
                self._conn.commit()
                return int(cur.lastrowid)
            except Exception:
                self._conn.rollback()
                return None

    def get_signal_snapshots(
        self,
        limit: int = 100,
        symbol: str | None = None,
        fingerprint: str | None = None,
        brain_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """آخرین snapshotهای لحظه کشف — با فیلتر نماد/fingerprint/مغز."""
        filters: list[str] = []
        params: list[Any] = []
        if symbol:
            filters.append("symbol=?")
            params.append(str(symbol).upper())
        if fingerprint:
            filters.append("fingerprint=?")
            params.append(str(fingerprint))
        if brain_id:
            filters.append("brain_id=?")
            params.append(str(brain_id))
        sql = "SELECT * FROM signal_snapshots"
        if filters:
            sql += " WHERE " + " AND ".join(filters)
        sql += " ORDER BY ts DESC LIMIT ?"
        params.append(max(1, min(1000, int(limit))))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["features"] = _json_load(item.pop("features_json"), {})
            result.append(item)
        return result

    def calibration_observe(self, brain: str, score: float, won: bool) -> None:
        """ثبت یک مشاهده کالیبراسیون: امتیاز ابرازشده × برد/باخت واقعی."""
        from .calibration import bucket_of

        bucket = bucket_of(score)
        if bucket is None:
            return
        with self._lock:
            self._conn.execute(
                """INSERT INTO calibration_stats (brain, bucket, samples, wins, updated_at)
                   VALUES (?, ?, 1, ?, ?)
                   ON CONFLICT(brain, bucket) DO UPDATE SET
                     samples=samples + 1,
                     wins=wins + excluded.wins,
                     updated_at=excluded.updated_at""",
                (str(brain), int(bucket), 1.0 if won else 0.0, time.time()),
            )
            self._conn.commit()

    def calibration_rows(self, brain: str | None = None) -> list[dict[str, Any]]:
        """ردیف‌های خام کالیبراسیون (برای منحنی و نگاشت آموخته‌شده)."""
        sql = "SELECT brain, bucket, samples, wins, updated_at FROM calibration_stats"
        params: list[Any] = []
        if brain:
            sql += " WHERE brain=?"
            params.append(str(brain))
        sql += " ORDER BY brain, bucket"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def add_training_sample(
        self,
        symbol: str,
        ts: float,
        price: float,
        features: dict[str, float],
        signal_id: int | None = None,
        min_interval: float = 8.0,
        force: bool = False,
    ) -> int | None:
        if not force and min_interval > 0:
            with self._lock:
                row = self._conn.execute(
                    "SELECT MAX(ts) FROM training_samples WHERE symbol=?",
                    (symbol,),
                ).fetchone()
            last_ts = row[0] if row else None
            if last_ts is not None and float(ts) - float(last_ts) < min_interval:
                return None
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO training_samples
                   (symbol, ts, price, features_json, signal_id, status)
                   VALUES (?, ?, ?, ?, ?, 'PENDING')""",
                (symbol, float(ts), float(price), _json_dump(features), signal_id),
            )
            return int(cur.lastrowid)

    def pending_training_samples(self, symbol: str, cutoff_ts: float) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT * FROM training_samples
                   WHERE symbol=? AND status='PENDING' AND ts<=?
                   ORDER BY ts ASC""",
                (symbol, float(cutoff_ts)),
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["features"] = _json_load(item.pop("features_json"), {})
            result.append(item)
        return result

    def get_all_training_samples(self, symbol: str | None = None) -> list[dict[str, Any]]:
        """Return every labeled and pending model sample for estimation exports."""
        sql = "SELECT * FROM training_samples"
        params: list[Any] = []
        if symbol:
            sql += " WHERE symbol=?"
            params.append(symbol.upper())
        sql += " ORDER BY ts ASC, id ASC"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["features"] = _json_load(item.pop("features_json"), {})
            result.append(item)
        return result

    def resolve_training_sample(
        self,
        sample_id: int,
        status: str,
        label: int | None,
        return_pct: float,
        trained_at: float,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """UPDATE training_samples
                   SET status=?, label=?, return_pct=?, trained_at=? WHERE id=?""",
                (status, label, float(return_pct), float(trained_at), int(sample_id)),
            )

    def resolve_signal(self, signal_id: int, directional_outcome: float, ts: float) -> None:
        outcome = float(directional_outcome)
        resolved_at = float(ts)
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.execute(
                    "UPDATE signals SET status='RESOLVED', outcome=?, resolved_at=? WHERE id=?",
                    (outcome, resolved_at, int(signal_id)),
                )
                self._conn.execute(
                    "UPDATE patterns SET status='RESOLVED', outcome=? WHERE signal_id=?",
                    (outcome, int(signal_id)),
                )
                pattern_keys = self._conn.execute(
                    "SELECT DISTINCT pattern_key FROM patterns WHERE signal_id=?",
                    (int(signal_id),),
                ).fetchall()
                for pattern in pattern_keys:
                    pattern_key = str(pattern["pattern_key"])
                    stats = self._conn.execute(
                        """SELECT COUNT(*) AS samples_seen,
                                  AVG(outcome - ?) AS net_return_mean
                           FROM patterns
                           WHERE pattern_key=? AND status='RESOLVED'""",
                        (ROUND_TRIP_FEE_PCT, pattern_key),
                    ).fetchone()
                    self._conn.execute(
                        """INSERT INTO pattern_stats
                           (pattern_key, samples_seen, net_return_mean, updated_at)
                           VALUES (?, ?, ?, ?)
                           ON CONFLICT(pattern_key) DO UPDATE SET
                             samples_seen=excluded.samples_seen,
                             net_return_mean=excluded.net_return_mean,
                             updated_at=excluded.updated_at""",
                        (
                            pattern_key,
                            int(stats["samples_seen"] or 0),
                            stats["net_return_mean"],
                            resolved_at,
                        ),
                    )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def get_patterns(self, limit: int = 100) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 250))
        with self._lock:
            rows = self._conn.execute(
                """SELECT p.pattern_key,
                          COUNT(*) AS occurrences,
                          SUM(CASE WHEN p.status='RESOLVED' THEN 1 ELSE 0 END) AS resolved,
                          SUM(CASE WHEN p.status='RESOLVED' AND p.outcome>0 THEN 1 ELSE 0 END) AS wins,
                          SUM(CASE WHEN p.status='RESOLVED' AND p.outcome<=0 THEN 1 ELSE 0 END) AS losses,
                          AVG(CASE WHEN p.status='RESOLVED' THEN p.outcome END) AS avg_outcome,
                          COALESCE(MAX(ps.samples_seen),
                                   SUM(CASE WHEN p.status='RESOLVED' THEN 1 ELSE 0 END)) AS samples_seen,
                          MAX(ps.net_return_mean) AS net_return_mean,
                          COALESCE(MAX(ps.flow_exit_samples), 0) AS flow_exit_samples,
                          MAX(ps.flow_exit_mean) AS flow_exit_mean,
                          MAX(p.ts) AS last_seen,
                          (SELECT side FROM patterns p2
                           WHERE p2.pattern_key=p.pattern_key ORDER BY p2.ts DESC LIMIT 1) AS last_side
                   FROM patterns p
                   LEFT JOIN pattern_stats ps ON ps.pattern_key=p.pattern_key
                   GROUP BY p.pattern_key
                   ORDER BY resolved DESC, occurrences DESC, last_seen DESC
                   LIMIT ?""",
                (limit,),
            ).fetchall()
            blocked_rows = self._conn.execute(
                "SELECT pattern_key, is_blocked, reason FROM pattern_blocks"
            ).fetchall()
        blocked = {row["pattern_key"]: row for row in blocked_rows}
        result = []
        for row in rows:
            item = dict(row)
            item["is_blocked"] = bool(blocked.get(item["pattern_key"], {"is_blocked": 0})["is_blocked"])
            item["block_reason"] = blocked.get(item["pattern_key"], {"reason": ""})["reason"]
            resolved = int(item.get("resolved") or 0)
            item["win_rate"] = (float(item.get("wins") or 0) / resolved) if resolved else None
            result.append(item)
        return result

    def set_pattern_block(self, pattern_key: str, blocked: bool, reason: str = "") -> None:
        with self._lock:
            self._conn.execute(
                """INSERT INTO pattern_blocks(pattern_key, is_blocked, reason, updated_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(pattern_key) DO UPDATE SET
                     is_blocked=excluded.is_blocked,
                     reason=excluded.reason,
                     updated_at=excluded.updated_at""",
                (pattern_key, int(bool(blocked)), str(reason)[:200], time.time()),
            )

    def is_pattern_blocked(self, pattern_key: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT is_blocked FROM pattern_blocks WHERE pattern_key=?",
                (pattern_key,),
            ).fetchone()
        return bool(row[0]) if row else False

    def pattern_entry_block_reason(self, pattern_key: str) -> str | None:
        """Return NEGATIVE_PATTERN_BLOCKED when matured stats show negative edge.

        A key is gated only after ``min_pattern_samples`` resolved outcomes and
        only while its ``net_return_mean`` stays below ``min_pattern_net_return``
        (percent, matching the stored pattern units).
        """
        key = str(pattern_key or "")
        if not key:
            return None
        try:
            min_samples = int(self.get_setting(
                "min_pattern_samples", DEFAULT_SETTINGS["min_pattern_samples"]
            ))
        except (TypeError, ValueError, OverflowError):
            min_samples = int(DEFAULT_SETTINGS["min_pattern_samples"])
        try:
            min_net_return = float(self.get_setting(
                "min_pattern_net_return", DEFAULT_SETTINGS["min_pattern_net_return"]
            ))
        except (TypeError, ValueError, OverflowError):
            min_net_return = float(DEFAULT_SETTINGS["min_pattern_net_return"])
        if min_samples <= 0 or not math.isfinite(min_net_return):
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT samples_seen, net_return_mean FROM pattern_stats WHERE pattern_key=?",
                (key,),
            ).fetchone()
        if row is None:
            return None
        samples_seen = int(row["samples_seen"] or 0)
        net_return_mean = row["net_return_mean"]
        if samples_seen < min_samples or net_return_mean is None:
            return None
        try:
            net_value = float(net_return_mean)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(net_value):
            return None
        return "NEGATIVE_PATTERN_BLOCKED" if net_value < min_net_return else None

    def b4_insert_edge_row(self, row: dict[str, Any]) -> int | None:
        """Persist one outcome row into b4_edge_bank (idempotent via source_ref)."""
        with self._lock:
            cur = self._conn.execute(
                """INSERT OR IGNORE INTO b4_edge_bank
                   (pattern_key, market_regime, regime_family, source_mode,
                    outcome_ts, outcome, net_return_after_fees, win, brain_id, source_ref)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    str(row.get("pattern_key") or "UNKNOWN"),
                    str(row.get("market_regime") or "UNKNOWN").upper(),
                    str(row.get("regime_family") or "UNKNOWN").upper(),
                    str(row.get("source_mode") or "PAPER").upper(),
                    float(row.get("outcome_ts") or 0.0),
                    row.get("outcome"),
                    float(row.get("net_return_after_fees") or 0.0),
                    1 if int(row.get("win") or 0) else 0,
                    str(row.get("brain_id") or "v1").lower(),
                    row.get("source_ref"),
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid) if cur.rowcount else None

    def b4_load_edge_bank(self) -> list[dict[str, Any]]:
        """Load all b4_edge_bank rows in strict chronological order (outcome_ts ASC)."""
        with self._lock:
            rows = self._conn.execute(
                """SELECT id, pattern_key, market_regime, regime_family, source_mode,
                          outcome_ts, outcome, net_return_after_fees, win, brain_id, source_ref
                   FROM b4_edge_bank ORDER BY outcome_ts ASC, id ASC"""
            ).fetchall()
        return [dict(r) for r in rows]

    def b4_edge_bank_count(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) FROM b4_edge_bank").fetchone()
            return int(row[0] or 0)

    def b4_count_live_trades_utc_day(self, ts: float | None = None) -> int:
        """Count LIVE trades opened on the UTC day containing ts."""
        now_t = time.time() if ts is None else float(ts)
        dt = datetime.fromtimestamp(now_t, timezone.utc)
        start = datetime(dt.year, dt.month, dt.day, tzinfo=timezone.utc).timestamp()
        end = start + 86_400.0
        with self._lock:
            row = self._conn.execute(
                """SELECT COUNT(*) FROM trades
                   WHERE UPPER(mode)='LIVE' AND opened_at >= ? AND opened_at < ?""",
                (start, end),
            ).fetchone()
            return int(row[0] or 0)

    def epm_insert_version(self, row: dict[str, Any]) -> bool:
        """Insert an immutable EPM version snapshot; dedupes by (pattern_key, content_sha256)."""
        status = str(row.get("status") or "UNVALIDATED").upper()
        oos_raw = (
            json.dumps(row["oos_metrics"], sort_keys=True)
            if (status == "VALIDATED" and row.get("oos_metrics") is not None)
            else None
        )
        with self._lock:
            cur = self._conn.execute(
                """INSERT OR IGNORE INTO epm_versions (
                    version_id, parent_version_id, pattern_id, pattern_key, pattern_family,
                    pattern_version, brain_id, project_id, source_exchange, target_exchange,
                    source_mode, feedback_owner, schema_version, snapshot_type,
                    market_regime, whale_regime, market_conditions_json,
                    weights_json, training_state_json, params_json, oos_metrics_json,
                    trigger_reason, content_sha256, status, recommended_for_b4_review,
                    is_active, created_ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    str(row["version_id"]),
                    row.get("parent_version_id"),
                    str(row["pattern_id"]),
                    str(row["pattern_key"]),
                    str(row["pattern_family"]),
                    int(row["pattern_version"]),
                    str(row["brain_id"]),
                    str(row["project_id"]),
                    str(row["source_exchange"]),
                    str(row["target_exchange"]),
                    str(row["source_mode"]),
                    str(row["feedback_owner"]),
                    str(row["schema_version"]),
                    str(row["snapshot_type"]),
                    str(row["market_regime"]),
                    str(row["whale_regime"]),
                    json.dumps(row.get("market_conditions") or {}, sort_keys=True),
                    json.dumps(row.get("weights") or {}, sort_keys=True),
                    json.dumps(row.get("training_state") or {}, sort_keys=True),
                    json.dumps(row.get("params") or {}, sort_keys=True),
                    oos_raw,
                    str(row.get("trigger_reason") or ""),
                    str(row["content_sha256"]),
                    status,
                    1 if (status == "VALIDATED" and row.get("recommended_for_b4_review")) else 0,
                    1 if (status == "VALIDATED" and row.get("is_active")) else 0,
                    float(row.get("created_ts") or time.time()),
                ),
            )
            self._conn.commit()
            return bool(cur.rowcount)

    def epm_update_version_status(
        self,
        pattern_key: str,
        version_id: str,
        *,
        status: str,
        recommended_for_b4_review: bool,
        is_active: bool,
        oos_metrics: dict[str, Any] | None = None,
    ) -> None:
        st = str(status).upper()
        oos_raw = json.dumps(oos_metrics, sort_keys=True) if (st == "VALIDATED" and oos_metrics is not None) else None
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                if is_active and st == "VALIDATED":
                    self._conn.execute(
                        "UPDATE epm_versions SET is_active=0 WHERE pattern_key=?",
                        (str(pattern_key),),
                    )
                self._conn.execute(
                    """UPDATE epm_versions
                       SET status=?, recommended_for_b4_review=?, is_active=?, oos_metrics_json=?
                       WHERE pattern_key=? AND version_id=?""",
                    (
                        st,
                        1 if (st == "VALIDATED" and recommended_for_b4_review) else 0,
                        1 if (st == "VALIDATED" and is_active) else 0,
                        oos_raw,
                        str(pattern_key),
                        str(version_id),
                    ),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def epm_count_versions(self, pattern_key: str | None = None) -> int:
        with self._lock:
            if pattern_key is None:
                row = self._conn.execute("SELECT COUNT(*) FROM epm_versions").fetchone()
            else:
                row = self._conn.execute(
                    "SELECT COUNT(*) FROM epm_versions WHERE pattern_key=?", (str(pattern_key),)
                ).fetchone()
            return int(row[0] or 0)

    def epm_count_outcomes(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) FROM epm_outcomes").fetchone()
            return int(row[0] or 0)

    def epm_get_version(self, version_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM epm_versions WHERE version_id=?",
                (str(version_id),),
            ).fetchone()
        return self._epm_decode_version(row) if row else None

    def epm_list_versions(
        self,
        pattern_key: str | None = None,
        pattern_family: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if pattern_key is not None:
            clauses.append("pattern_key=?")
            params.append(str(pattern_key))
        if pattern_family is not None:
            clauses.append("pattern_family=?")
            params.append(str(pattern_family))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM epm_versions {where} ORDER BY created_ts ASC, pattern_version ASC",
                params,
            ).fetchall()
        return [self._epm_decode_version(r) for r in rows]

    @staticmethod
    def _epm_decode_version(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        for field in (
            "market_conditions",
            "weights",
            "training_state",
            "params",
        ):
            raw = d.pop(f"{field}_json", "{}")
            try:
                d[field] = json.loads(raw or "{}")
            except (TypeError, ValueError):
                d[field] = {}
        oos_raw = d.pop("oos_metrics_json", None)
        if oos_raw is None:
            d["oos_metrics"] = None
        else:
            try:
                d["oos_metrics"] = json.loads(oos_raw)
            except (TypeError, ValueError):
                d["oos_metrics"] = None
        d["status"] = str(d.get("status") or "UNVALIDATED").upper()
        d["recommended_for_b4_review"] = bool(d.get("recommended_for_b4_review"))
        d["is_active"] = bool(d.get("is_active"))
        return d

    def epm_set_active_version(self, pattern_key: str, version_id: str) -> None:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.execute(
                    "UPDATE epm_versions SET is_active=0 WHERE pattern_key=?",
                    (str(pattern_key),),
                )
                self._conn.execute(
                    "UPDATE epm_versions SET is_active=1 WHERE pattern_key=? AND version_id=?",
                    (str(pattern_key), str(version_id)),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def epm_insert_outcome(self, row: dict[str, Any]) -> bool:
        """Append one cost-adjusted outcome row; UNIQUE prevents double-counting PnL."""
        with self._lock:
            cur = self._conn.execute(
                """INSERT OR IGNORE INTO epm_outcomes (
                    brain_id, project_id, source_exchange, target_exchange, source_mode,
                    signal_id, pattern_id, pattern_key, pattern_version, parent_version_id,
                    outcome_id, outcome_exchange, signal_ts, entry_ts, outcome_ts, as_of_ts,
                    market_regime, whale_regime, gross_return_pct, fees_pct, slippage_pct,
                    funding_pct, net_return_pct, win, feedback_owner, schema_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    str(row["brain_id"]),
                    str(row["project_id"]),
                    str(row["source_exchange"]),
                    str(row["target_exchange"]),
                    str(row["source_mode"]),
                    str(row["signal_id"]),
                    str(row["pattern_id"]),
                    str(row["pattern_key"]),
                    str(row["pattern_version"]),
                    row.get("parent_version_id"),
                    str(row["outcome_id"]),
                    str(row["outcome_exchange"]),
                    float(row["signal_ts"]),
                    float(row["entry_ts"]),
                    float(row["outcome_ts"]),
                    float(row["as_of_ts"]),
                    str(row["market_regime"]),
                    str(row["whale_regime"]),
                    row.get("gross_return_pct"),
                    float(row.get("fees_pct") or 0.0),
                    float(row.get("slippage_pct") or 0.0),
                    float(row.get("funding_pct") or 0.0),
                    float(row["net_return_pct"]),
                    1 if float(row["net_return_pct"]) > 0.0 else 0,
                    str(row["feedback_owner"]),
                    str(row["schema_version"]),
                ),
            )
            self._conn.commit()
            return bool(cur.rowcount)

    def epm_query_outcomes_before(
        self,
        *,
        pattern_key: str,
        as_of_ts: float,
        pattern_version: str | None = None,
    ) -> list[dict[str, Any]]:
        """Strict look-ahead-safe query: returns ONLY rows with outcome_ts < as_of_ts."""
        clauses = ["pattern_key=?", "outcome_ts < ?"]
        params: list[Any] = [str(pattern_key), float(as_of_ts)]
        if pattern_version is not None:
            clauses.append("pattern_version=?")
            params.append(str(pattern_version))
        with self._lock:
            rows = self._conn.execute(
                f"""SELECT * FROM epm_outcomes
                    WHERE {' AND '.join(clauses)}
                    ORDER BY outcome_ts ASC, id ASC""",
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def epm_log_event(
        self,
        event_type: str,
        *,
        migration_id: str | None = None,
        pattern_key: str | None = None,
        version_id: str | None = None,
        details: dict[str, Any] | None = None,
        ts: float | None = None,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """INSERT INTO epm_audit_log
                   (ts, event_type, migration_id, pattern_key, version_id, details_json)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    float(time.time() if ts is None else ts),
                    str(event_type),
                    migration_id,
                    pattern_key,
                    version_id,
                    json.dumps(details or {}, sort_keys=True),
                ),
            )
            self._conn.commit()

    def epm_list_audit_log(self, pattern_key: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if pattern_key is None:
                rows = self._conn.execute(
                    "SELECT * FROM epm_audit_log ORDER BY ts ASC, id ASC"
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM epm_audit_log WHERE pattern_key=? ORDER BY ts ASC, id ASC",
                    (str(pattern_key),),
                ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["details"] = json.loads(d.pop("details_json", "{}") or "{}")
            except (TypeError, ValueError):
                d["details"] = {}
            out.append(d)
        return out

    # ==== مغز سوم: sessionهای مشاهدهٔ بیت‌یونیکس (Brain 3) ====

    _SESSION_UPDATE_COLUMNS = {
        "status", "close_rule", "closed_ts", "outcome_class", "outcome_detail",
        "converged_ts", "hyper_close_ts", "hyper_close_price", "bitunix_decision",
        "bitunix_close_ts", "bitunix_close_price", "pnl_hyper_pct",
        "pnl_bitunix_pct", "pnl_delta_pct", "spread_pct", "gap_verdict",
        "hyper_price_at_open", "bitunix_price_at_open", "basis_at_open",
    }

    @staticmethod
    def _decode_session(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        item = dict(row)
        item["outcome_detail"] = _json_load(item.pop("outcome_detail_json", None) or "{}", {})
        return item

    def insert_observation_session(self, rec: dict[str, Any]) -> int:
        """ثبت session مشاهده — idempotent (dedupe روی منشأ + زمان کشف).

        رویداد تکراری (همان سیگنال/رویداد مبدأ) همان session قبلی را برمی‌گرداند؛
        هرگز ردیف دوم ساخته نمی‌شود.
        """
        now = time.time()
        opened_ts = float(rec.get("opened_ts") or now)
        origin_signal_id = rec.get("origin_signal_id")
        origin_event_id = rec.get("origin_event_id")
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                existing = self._conn.execute(
                    """SELECT id FROM observation_sessions
                       WHERE experiment_id=? AND symbol=? AND opened_ts=?
                         AND origin_kind=? AND origin_brain_id=?
                         AND origin_signal_id IS ? AND origin_event_id IS ?""",
                    (str(rec.get("experiment_id") or "default"), str(rec["symbol"]),
                     opened_ts, str(rec.get("origin_kind") or "SIGNAL"),
                     str(rec.get("origin_brain_id") or "v1"),
                     None if origin_signal_id is None else int(origin_signal_id),
                     None if origin_event_id is None else str(origin_event_id)),
                ).fetchone()
                if existing is not None:
                    self._conn.commit()
                    return int(existing["id"])
                cur = self._conn.execute(
                    """INSERT INTO observation_sessions
                       (experiment_id, origin_kind, origin_brain_id, origin_signal_id,
                        origin_event_id, pattern_key, side, symbol, opened_ts, status,
                        close_rule, hyper_price_at_open, bitunix_price_at_open,
                        basis_at_open, spread_pct, gap_verdict, source, quality,
                        created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (str(rec.get("experiment_id") or "default"),
                     str(rec.get("origin_kind") or "SIGNAL"),
                     str(rec.get("origin_brain_id") or "v1"),
                     None if origin_signal_id is None else int(origin_signal_id),
                     None if origin_event_id is None else str(origin_event_id),
                     str(rec.get("pattern_key") or ""), str(rec.get("side") or ""),
                     str(rec["symbol"]), opened_ts,
                     str(rec.get("status") or "OPEN"),
                     str(rec.get("close_rule") or "hold_max_profit"),
                     rec.get("hyper_price_at_open"), rec.get("bitunix_price_at_open"),
                     rec.get("basis_at_open"), rec.get("spread_pct"),
                     rec.get("gap_verdict"), rec.get("source"), rec.get("quality"),
                     now, now),
                )
                session_id = int(cur.lastrowid)
                self._conn.commit()
                return session_id
            except Exception:
                self._conn.rollback()
                raise

    def update_observation_session(self, session_id: int, fields: dict[str, Any]) -> None:
        """به‌روزرسانی امن ستون‌های مجاز session (whitelist — ضد تزریق)."""
        updates = []
        params: list[Any] = []
        for key, value in fields.items():
            if key not in self._SESSION_UPDATE_COLUMNS:
                continue
            if key == "outcome_detail":
                value = _json_dump(value or {})
                key = "outcome_detail_json"
            updates.append(f"{key}=?")
            params.append(value)
        if not updates:
            return
        updates.append("updated_at=?")
        params.append(time.time())
        params.append(int(session_id))
        with self._lock:
            self._conn.execute(
                f"UPDATE observation_sessions SET {', '.join(updates)} WHERE id=?",
                params,
            )

    def get_observation_session(self, session_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM observation_sessions WHERE id=?", (int(session_id),)
            ).fetchone()
        return self._decode_session(row)

    def get_observation_sessions(
        self,
        limit: int = 50,
        status: str | None = None,
        symbol: str | None = None,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM observation_sessions"
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status=?")
            params.append(str(status))
        if symbol:
            clauses.append("symbol=?")
            params.append(str(symbol).upper())
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY opened_ts DESC LIMIT ?"
        params.append(max(1, min(int(limit), 2000)))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._decode_session(row) for row in rows if row is not None]

    def get_open_observation_sessions(self, symbol: str | None = None) -> list[dict[str, Any]]:
        return self.get_observation_sessions(limit=2000, status="OPEN", symbol=symbol)

    def insert_observation_event(self, rec: dict[str, Any]) -> int:
        """مشاهدهٔ خام روی session — INSERT OR IGNORE + dedupe (session,ts,phase,source)."""
        now = time.time()
        with self._lock:
            cur = self._conn.execute(
                """INSERT OR IGNORE INTO observation_events
                   (session_id, ts, symbol, phase, price, mark_price, spread_pct,
                    movement_pct, basis_pct, meaningful, payload_json, source, quality,
                    created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (int(rec["session_id"]), float(rec["ts"]), str(rec["symbol"]),
                 str(rec.get("phase") or "TICK"), rec.get("price"), rec.get("mark_price"),
                 rec.get("spread_pct"), rec.get("movement_pct"), rec.get("basis_pct"),
                 int(bool(rec.get("meaningful"))), rec.get("payload_json"),
                 rec.get("source"), rec.get("quality"), now),
            )
            return int(cur.lastrowid)

    def get_observation_events(
        self, session_id: int, limit: int = 500
    ) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT * FROM observation_events WHERE session_id=?
                   ORDER BY ts ASC LIMIT ?""",
                (int(session_id), max(1, min(int(limit), 10_000))),
            ).fetchall()
        return [dict(row) for row in rows]

    # ==== خانوادهٔ D حافظه: روابط زمانی بین‌مغزی — «کدام الگوی کدام مغز ← چه پاسخی
    # در بیت‌یونیکس» + delta P&L. فقط تحلیل/گزارش؛ هرگز ورودی مغزها نمی‌شود.
    # تجمیع on-read از sessionها (MVP؛ materialize کردن فقط اگر حجم بزرگ شود).
    # نمونه‌های کوچک (decisive_n<12) فقط «کاندیدا» هستند، هرگز «اثبات‌شده» —
    # نرخ با فاصلهٔ اطمینان ویلسون ۹۵٪ گزارش می‌شود.

    def get_b3_relationships(
        self,
        min_n: int = 0,
        limit: int = 100,
        origin_brain_id: str | None = None,
    ) -> list[dict[str, Any]]:
        # کلاس‌های «در نهایت موافق/مخالف» — هم‌خانواده با brain3_sessions.
        favorable_classes = ("SAME", "DELAYED", "OPPOSITE_THEN_ALIGNED")
        unfavorable_classes = ("OPPOSITE", "ALIGNED_THEN_REVERSED")
        sql = """SELECT experiment_id, origin_brain_id, pattern_key,
                        COUNT(*) AS sessions,
                        SUM(CASE WHEN outcome_class IN (?,?,?)
                                 THEN 1 ELSE 0 END) AS favorable,
                        SUM(CASE WHEN outcome_class IN (?,?)
                                 THEN 1 ELSE 0 END) AS unfavorable,
                        SUM(CASE WHEN outcome_class='NO_RESPONSE' THEN 1 ELSE 0 END) AS neutral,
                        SUM(CASE WHEN outcome_class='INSUFFICIENT_DATA' THEN 1 ELSE 0 END) AS insufficient,
                        SUM(CASE WHEN outcome_class='RESPONSE_ANY' THEN 1 ELSE 0 END) AS response_any,
                        AVG(pnl_delta_pct) AS pnl_delta_mean_pct,
                        SUM(pnl_delta_pct) AS pnl_delta_sum_pct,
                        SUM(CASE WHEN pnl_delta_pct IS NOT NULL THEN 1 ELSE 0 END) AS pnl_delta_n
                 FROM observation_sessions
                 WHERE outcome_class IS NOT NULL"""
        params: list[Any] = [*favorable_classes, *unfavorable_classes]
        if origin_brain_id:
            sql += " AND origin_brain_id=?"
            params.append(str(origin_brain_id))
        sql += " GROUP BY experiment_id, origin_brain_id, pattern_key"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            favorable = int(item.get("favorable") or 0)
            unfavorable = int(item.get("unfavorable") or 0)
            decisive = favorable + unfavorable
            rate = (favorable / decisive) if decisive else None
            ci_low, ci_high = _wilson_interval(favorable, decisive)
            item.update({
                "decisive_n": decisive,
                "favorable_rate": rate,
                "favorable_ci95_low": ci_low,
                "favorable_ci95_high": ci_high,
                "small_sample": decisive < 12,
            })
            results.append(item)
        results.sort(
            key=lambda r: (-int(r.get("sessions") or 0), str(r.get("pattern_key") or ""))
        )
        if min_n:
            results = [r for r in results if int(r.get("sessions") or 0) >= int(min_n)]
        return results[: max(1, min(int(limit), 500))]

    # ---- هوک «بعد از بسته شدن ترید» — برای مشاهده‌گرهای بیرونی (Brain 3).
    # هوک‌ها ایزوله‌اند: خرابی مشاهده‌گر هرگز مسیر بستن ترید را نمی‌شکند.
    def add_trade_closed_hook(self, hook) -> None:
        with self._lock:
            if hook not in self._trade_closed_hooks:
                self._trade_closed_hooks.append(hook)

    def _fire_trade_closed_hooks(self, trade_id: int) -> None:
        with self._lock:
            hooks = list(self._trade_closed_hooks)
        if not hooks:
            return
        trade = self.get_trade(trade_id)
        if trade is None or str(trade.get("status") or "") != "CLOSED":
            return
        for hook in hooks:
            try:
                hook(dict(trade))
            except Exception:
                pass

    def record_trade(self, trade: dict[str, Any]) -> int:
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO trades
                   (symbol, ts, opened_at, side, mode, status, margin_usdt,
                    notional_usdt, leverage, quantity, entry_price, current_price,
                    tp_price, tp_enabled, sl_price, initial_sl_price, peak_price, break_even,
                    realized_pnl, unrealized_pnl, fees_estimate, pattern_key,
                    signal_id, snapshot_json, brain_id, source, quality)
                   VALUES (?, ?, ?, ?, ?, 'OPEN', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                           0, 0, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    trade["symbol"], float(trade["ts"]), float(trade["opened_at"]),
                    trade["side"], trade["mode"], float(trade["margin_usdt"]),
                    float(trade["notional_usdt"]), float(trade["leverage"]),
                    float(trade["quantity"]), float(trade["entry_price"]),
                    float(trade["current_price"]), float(trade["tp_price"]),
                    int(bool(trade.get("tp_enabled", True))),
                    float(trade["sl_price"]), float(trade["initial_sl_price"]),
                    float(trade["peak_price"]), int(bool(trade.get("break_even"))),
                    float(trade.get("fees_estimate", 0)), trade.get("pattern_key"),
                    trade.get("signal_id"), _json_dump(trade.get("snapshot", {})),
                    str(trade.get("brain_id") or "v1"),
                    # Provenance: the trade record is generated by the internal virtual
                    # engine (never an exchange order); quality follows the entry data.
                    str(trade.get("source") or "virtual_engine"),
                    str(trade.get("quality") or "OK"),
                ),
            )
            return int(cur.lastrowid)

    def get_trade(self, trade_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM trades WHERE id=?", (int(trade_id),)).fetchone()
        return self._decode_trade(row)

    def get_open_trades(
        self, symbol: str | None = None, brain_id: str | None = None
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM trades WHERE status='OPEN'"
        params: list[Any] = []
        if symbol:
            sql += " AND symbol=?"
            params.append(symbol)
        if brain_id:
            sql += " AND brain_id=?"
            params.append(str(brain_id))
        sql += " ORDER BY opened_at DESC"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._decode_trade(row) for row in rows if row is not None]  # type: ignore[list-item]

    def get_trades(
        self,
        limit: int = 100,
        status: str | None = None,
        symbol: str | None = None,
        max_limit: int = 500,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), max(1, int(max_limit))))
        sql = "SELECT * FROM trades"
        params: list[Any] = []
        filters = []
        if status:
            filters.append("status=?")
            params.append(status.upper())
        if symbol:
            filters.append("symbol=?")
            params.append(symbol.upper())
        if filters:
            sql += " WHERE " + " AND ".join(filters)
        sql += " ORDER BY ts DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._decode_trade(row) for row in rows if row is not None]  # type: ignore[list-item]

    def get_all_trades(
        self, symbol: str | None = None, since: float | None = None
    ) -> list[dict[str, Any]]:
        """Return paper-trade history, with an optional SQL time lower bound."""
        clauses: list[str] = []
        params: list[Any] = []
        if symbol:
            clauses.append("symbol=?")
            params.append(symbol.upper())
        if since is not None:
            clauses.append("ts>=?")
            params.append(float(since))
        sql = "SELECT * FROM trades"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY ts ASC, id ASC"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._decode_trade(row) for row in rows if row is not None]  # type: ignore[list-item]

    def get_pending_flow_exit_trades(
        self, symbol: str, status: str | None = None
    ) -> list[dict[str, Any]]:
        """Fetch activated trades still waiting for their first shadow flow reversal."""
        sql = """SELECT * FROM trades
                 WHERE symbol=? AND trail_activated_at IS NOT NULL
                   AND flow_exit_pnl_pct IS NULL"""
        params: list[Any] = [str(symbol).upper()]
        if status is not None:
            sql += " AND status=?"
            params.append(str(status).upper())
        sql += " ORDER BY trail_activated_at, id"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._decode_trade(row) for row in rows if row is not None]  # type: ignore[list-item]

    def update_trade_mark(
        self,
        trade_id: int,
        current_price: float,
        sl_price: float,
        peak_price: float,
        break_even: bool,
        tp_enabled: bool,
        unrealized_pnl: float,
        fees_estimate: float,
        trail_activated_at: float | None = None,
        trail_activation_price: float | None = None,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """UPDATE trades SET current_price=?, sl_price=?, peak_price=?,
                   break_even=?, tp_enabled=?, unrealized_pnl=?, fees_estimate=?,
                   trail_activated_at=COALESCE(trail_activated_at, ?),
                   trail_activation_price=COALESCE(trail_activation_price, ?)
                   WHERE id=? AND status='OPEN'""",
                (float(current_price), float(sl_price), float(peak_price),
                 int(bool(break_even)), int(bool(tp_enabled)),
                 float(unrealized_pnl), float(fees_estimate),
                 None if trail_activated_at is None else float(trail_activated_at),
                 None if trail_activation_price is None else float(trail_activation_price),
                 int(trade_id)),
            )

    def update_trade_snapshot(self, trade_id: int, snapshot: dict[str, Any]) -> None:
        """Persist sanitized exchange reconciliation/protection metadata."""
        encoded = _json_dump(snapshot)
        with self._lock:
            self._conn.execute(
                "UPDATE trades SET snapshot_json=? WHERE id=? AND status='OPEN'",
                (encoded, int(trade_id)),
            )

    def record_trade_flow_exit(
        self,
        trade_id: int,
        flow_exit_ts: float,
        flow_exit_price: float,
        flow_exit_pnl_pct: float,
    ) -> bool:
        """Save the first post-activation shadow-flow exit and refresh its pattern mean.

        Percentages are net price returns relative to the entry notional, matching
        the units used by pattern ``net_return_mean`` rather than margin leverage.
        """
        timestamp = float(flow_exit_ts)
        price = float(flow_exit_price)
        pnl_pct = float(flow_exit_pnl_pct)
        if not all(math.isfinite(value) for value in (timestamp, price, pnl_pct)) or price <= 0:
            raise ValueError("flow exit timestamp, price, and return must be finite; price must be positive")
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                cursor = self._conn.execute(
                    """UPDATE trades SET flow_exit_ts=?, flow_exit_price=?, flow_exit_pnl_pct=?
                       WHERE id=? AND trail_activated_at IS NOT NULL
                         AND flow_exit_pnl_pct IS NULL""",
                    (timestamp, price, pnl_pct, int(trade_id)),
                )
                if cursor.rowcount:
                    row = self._conn.execute(
                        "SELECT pattern_key FROM trades WHERE id=?", (int(trade_id),)
                    ).fetchone()
                    pattern_key = str(row["pattern_key"] or "") if row else ""
                    if pattern_key:
                        aggregate = self._conn.execute(
                            """SELECT COUNT(*) AS samples, AVG(flow_exit_pnl_pct) AS mean
                               FROM trades
                               WHERE pattern_key=? AND flow_exit_pnl_pct IS NOT NULL""",
                            (pattern_key,),
                        ).fetchone()
                        self._conn.execute(
                            """INSERT INTO pattern_stats
                               (pattern_key, samples_seen, net_return_mean,
                                flow_exit_samples, flow_exit_mean, updated_at)
                               VALUES (?, 0, NULL, ?, ?, ?)
                               ON CONFLICT(pattern_key) DO UPDATE SET
                                 flow_exit_samples=excluded.flow_exit_samples,
                                 flow_exit_mean=excluded.flow_exit_mean,
                                 updated_at=excluded.updated_at""",
                            (
                                pattern_key,
                                int(aggregate["samples"] or 0),
                                aggregate["mean"],
                                timestamp,
                            ),
                        )
                self._conn.commit()
                return bool(cursor.rowcount)
            except Exception:
                self._conn.rollback()
                raise

    def close_trade(
        self,
        trade_id: int,
        current_price: float,
        realized_pnl: float,
        reason: str,
        closed_at: float | None = None,
        *,
        fees_final: float | None = None,
        exit_price_estimated: bool | None = None,
        exit_price_source: str | None = None,
    ) -> dict[str, Any] | None:
        closed_at = float(closed_at or time.time())
        if fees_final is not None:
            fees_final = float(fees_final)
            if not math.isfinite(fees_final) or fees_final < 0:
                raise ValueError("fees_final must be finite and non-negative")
        estimated_value = (
            None if exit_price_estimated is None else int(bool(exit_price_estimated))
        )
        source_value = None if exit_price_source is None else str(exit_price_source)[:64]
        with self._lock:
            cur = self._conn.execute(
                """UPDATE trades SET status='CLOSED', closed_at=?, current_price=?,
                   realized_price=?, realized_pnl=?,
                   realized_pnl_pct=CASE WHEN notional_usdt>0
                                         THEN (? / notional_usdt) * 100.0 END,
                   unrealized_pnl=0, close_reason=?,
                   fees_estimate=COALESCE(?, fees_estimate), fees_final=?,
                   exit_price_estimated=COALESCE(?, exit_price_estimated),
                   exit_price_source=COALESCE(?, exit_price_source)
                   WHERE id=? AND status='OPEN'""",
                (closed_at, float(current_price), float(current_price),
                 float(realized_pnl), float(realized_pnl), str(reason),
                 fees_final, fees_final, estimated_value, source_value, int(trade_id)),
            )
            updated = cur.rowcount
            # ==== یادگیری کالیبراسیونی: اطمینان ابرازشده × برد/باخت واقعی ====
            # هر مغز (v1/v2/ens) با امتیاز خودش و مغز سوم با امتیاز تأییدش در
            # لحظه کشف (brain_c_score) مشاهده می‌گیرند؛ این پایه «عملکرد مغز سوم
            # اگر با همان قیمت بیت‌یونیکس سیگنال می‌زد» است.
            row = self._conn.execute(
                """SELECT t.brain_id, t.signal_id, s.probability, s.brain_c_score
                   FROM trades t LEFT JOIN signals s ON s.id = t.signal_id
                   WHERE t.id=?""",
                (int(trade_id),),
            ).fetchone()
        # مشاهده‌گرهای بیرونی (Brain 3) فقط وقتی واقعاً بسته شد خبر می‌گیرند.
        if updated:
            self._fire_trade_closed_hooks(int(trade_id))
        if row is not None and row["signal_id"] is not None:
            won = float(realized_pnl) > 0
            brain = str(row["brain_id"] or "v1")
            probability = row["probability"]
            if probability is not None:
                self.calibration_observe(brain, float(probability), won)
            brain_c_score = row["brain_c_score"]
            if brain_c_score is not None:
                self.calibration_observe("brain_c", float(brain_c_score), won)
        return self.get_trade(trade_id)

    def last_trade_closed_at(self, symbol: str, brain_id: str | None = None) -> float | None:
        sql = """SELECT MAX(closed_at) FROM trades
                 WHERE symbol=? AND status='CLOSED' AND closed_at IS NOT NULL"""
        params: list[Any] = [str(symbol).upper()]
        if brain_id:
            sql += " AND brain_id=?"
            params.append(str(brain_id))
        with self._lock:
            row = self._conn.execute(sql, params).fetchone()
        return float(row[0]) if row and row[0] is not None else None

    def count_trades_opened_since(
        self, symbol: str, since_ts: float, brain_id: str | None = None
    ) -> int:
        """Number of trades opened for ``symbol`` at or after ``since_ts``."""
        sql = "SELECT COUNT(*) FROM trades WHERE symbol=? AND opened_at>=?"
        params: list[Any] = [str(symbol).upper(), float(since_ts)]
        if brain_id:
            sql += " AND brain_id=?"
            params.append(str(brain_id))
        with self._lock:
            row = self._conn.execute(sql, params).fetchone()
        return int(row[0] or 0)

    def brain_stats(self) -> dict[str, dict[str, Any]]:
        """Per-brain trade comparison totals (open/closed/wins/net PnL)."""
        stats: dict[str, dict[str, Any]] = {}
        for brain in ("v1", "v2", "ens"):
            stats[brain] = {
                "open_trades": 0, "closed_trades": 0,
                "wins": 0, "losses": 0, "net_pnl_usdt": 0.0,
            }
        with self._lock:
            rows = self._conn.execute(
                """SELECT brain_id,
                          SUM(CASE WHEN status='OPEN' THEN 1 ELSE 0 END) AS open_count,
                          SUM(CASE WHEN status='CLOSED' THEN 1 ELSE 0 END) AS closed_count,
                          SUM(CASE WHEN status='CLOSED' AND realized_pnl>0 THEN 1 ELSE 0 END) AS wins,
                          SUM(CASE WHEN status='CLOSED' AND realized_pnl<=0 THEN 1 ELSE 0 END) AS losses,
                          SUM(CASE WHEN status='CLOSED' THEN realized_pnl ELSE 0 END) AS net_pnl
                   FROM trades GROUP BY brain_id"""
            ).fetchall()
        for row in rows:
            brain = str(row["brain_id"] or "v1")
            bucket = stats.setdefault(brain, {
                "open_trades": 0, "closed_trades": 0,
                "wins": 0, "losses": 0, "net_pnl_usdt": 0.0,
            })
            bucket["open_trades"] = int(row["open_count"] or 0)
            bucket["closed_trades"] = int(row["closed_count"] or 0)
            bucket["wins"] = int(row["wins"] or 0)
            bucket["losses"] = int(row["losses"] or 0)
            bucket["net_pnl_usdt"] = float(row["net_pnl"] or 0.0)
        return stats

    def pattern_recent_win_rate(
        self, pattern_key: str, limit: int
    ) -> tuple[float | None, int]:
        """(win-rate %, sample count) over the last ``limit`` closed trades.

        The rolling gate only binds once a full window exists; ``None`` means
        insufficient history.
        """
        key = str(pattern_key or "")
        window = int(limit)
        if not key or window <= 0:
            return None, 0
        with self._lock:
            rows = self._conn.execute(
                """SELECT realized_pnl FROM trades
                   WHERE pattern_key=? AND status='CLOSED' AND realized_pnl IS NOT NULL
                   ORDER BY closed_at DESC, id DESC LIMIT ?""",
                (key, window),
            ).fetchall()
        pnl_values = [float(row[0]) for row in rows]
        if len(pnl_values) < window:
            return None, len(pnl_values)
        wins = sum(1 for value in pnl_values if value > 0)
        return wins * 100.0 / len(pnl_values), len(pnl_values)

    def realized_pnl(self) -> float:
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(SUM(realized_pnl), 0) FROM trades WHERE status='CLOSED'"
            ).fetchone()
        return float(row[0] or 0.0)

    def daily_realized_pnl(self, now: float | None = None) -> float:
        """Net realized PAPER P&L for the current UTC calendar day."""
        timestamp = time.time() if now is None else float(now)
        if not math.isfinite(timestamp):
            raise ValueError("now must be a finite timestamp")
        current = datetime.fromtimestamp(timestamp, timezone.utc)
        day_start = current.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        day_end = day_start + 86_400.0
        with self._lock:
            row = self._conn.execute(
                """SELECT COALESCE(SUM(realized_pnl), 0) FROM trades
                   WHERE status='CLOSED' AND mode!='LIVE'
                     AND closed_at>=? AND closed_at<?""",
                (day_start, day_end),
            ).fetchone()
        return float(row[0] or 0.0)

    def daily_pnl(self, now: float | None = None, mode: str | None = None) -> float:
        """Estimate current-day P&L for PAPER or LIVE positions.

        PAPER uses the existing midnight market-tick baseline. LIVE is
        deliberately conservative: today's closed P&L plus the full unrealized
        P&L of any open LIVE position, without relying on Hyperliquid prices as
        a midnight reference for a different exchange.
        """
        timestamp = time.time() if now is None else float(now)
        if not math.isfinite(timestamp):
            raise ValueError("now must be a finite timestamp")
        current = datetime.fromtimestamp(timestamp, timezone.utc)
        day_start = current.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        day_end = day_start + 86_400.0
        is_live = str(mode or "PAPER").upper() == "LIVE"

        if is_live:
            with self._lock:
                closed = self._conn.execute(
                    """SELECT COALESCE(SUM(realized_pnl), 0) FROM trades
                       WHERE status='CLOSED' AND mode='LIVE' AND closed_at>=? AND closed_at<?""",
                    (day_start, day_end),
                ).fetchone()
                opened = self._conn.execute(
                    """SELECT COALESCE(SUM(unrealized_pnl), 0) FROM trades
                       WHERE status='OPEN' AND mode='LIVE'"""
                ).fetchone()
            return float((closed[0] or 0.0) + (opened[0] or 0.0))

        # PAPER history is always evaluated with its paper fee model. Venue
        # fees are reserved for explicit LIVE trades and use their mode branch.
        fee_rate = FEE_RATE_PER_SIDE

        def mark_pnl(row: sqlite3.Row, mark_price: float) -> float:
            entry = float(row["entry_price"])
            quantity = float(row["quantity"])
            direction = 1.0 if str(row["side"]).upper() == "LONG" else -1.0
            gross = (float(mark_price) - entry) * quantity * direction
            fees = quantity * (entry + float(mark_price)) * fee_rate
            return gross - fees

        with self._lock:
            closed_rows = self._conn.execute(
                """SELECT symbol, opened_at, side, quantity, entry_price, current_price,
                          realized_pnl
                   FROM trades
                   WHERE status='CLOSED' AND mode!='LIVE'
                     AND closed_at>=? AND closed_at<?""",
                (day_start, day_end),
            ).fetchall()
            open_rows = self._conn.execute(
                """SELECT symbol, opened_at, side, quantity, entry_price, current_price,
                          unrealized_pnl
                   FROM trades WHERE status='OPEN' AND mode!='LIVE'"""
            ).fetchall()
            symbols = {str(row["symbol"]) for row in (*closed_rows, *open_rows)}
            reference_prices: dict[str, float | None] = {}
            for symbol in symbols:
                reference = self._conn.execute(
                    """SELECT COALESCE(mark_price, mid) AS price FROM market_ticks
                       WHERE symbol=? AND ts<=? AND ts>=?
                         AND COALESCE(mark_price, mid)>0
                       ORDER BY ts DESC LIMIT 1""",
                    (symbol, day_start, day_start - DAILY_PNL_REFERENCE_MAX_AGE_SECONDS),
                ).fetchone()
                reference_prices[symbol] = (
                    float(reference["price"])
                    if reference is not None and reference["price"] is not None else None
                )

        total = 0.0
        for row in closed_rows:
            baseline = 0.0
            symbol = str(row["symbol"])
            midnight_price = reference_prices.get(symbol)
            if float(row["opened_at"]) < day_start and midnight_price is not None:
                baseline = mark_pnl(row, midnight_price)
            total += float(row["realized_pnl"] or 0.0) - baseline
        for row in open_rows:
            current_price = float(row["current_price"] or row["entry_price"])
            current_pnl = mark_pnl(row, current_price)
            baseline = 0.0
            symbol = str(row["symbol"])
            midnight_price = reference_prices.get(symbol)
            if float(row["opened_at"]) < day_start and midnight_price is not None:
                baseline = mark_pnl(row, midnight_price)
            total += current_pnl - baseline
        return total

    def has_application_data(self) -> bool:
        """Return whether this database already contains market/trading history."""
        tables = ("market_ticks", "signals", "patterns", "trades", "training_samples")
        with self._lock:
            for table in tables:
                row = self._conn.execute(
                    f"SELECT EXISTS(SELECT 1 FROM {table} LIMIT 1)"
                ).fetchone()
                if row and bool(row[0]):
                    return True
        return False

    def bind_instance_mode(self, mode: str) -> None:
        """Permanently bind this SQLite file to PAPER or LIVE, failing closed."""
        selected = str(mode).strip().upper()
        if selected not in {"PAPER", "LIVE"}:
            raise ValueError("database instance mode must be PAPER or LIVE")
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute(
                    "SELECT value_json FROM settings WHERE key='instance_mode'"
                ).fetchone()
                existing = _json_load(row[0], None) if row else None
                if existing is not None and str(existing).upper() != selected:
                    raise ValueError(
                        f"Database is already bound to {str(existing).upper()}; "
                        "PAPER and LIVE require separate HYPERFLOW_DB files"
                    )
                if existing is None:
                    if selected == "LIVE":
                        populated = False
                        for table in ("market_ticks", "signals", "patterns", "trades", "training_samples"):
                            item = self._conn.execute(
                                f"SELECT EXISTS(SELECT 1 FROM {table} LIMIT 1)"
                            ).fetchone()
                            if item and bool(item[0]):
                                populated = True
                                break
                        if populated:
                            raise ValueError(
                                "Refusing to bind an existing unmarked database to LIVE; "
                                "use a new, empty LIVE database"
                            )
                    self._conn.execute(
                        """INSERT INTO settings(key, value_json, updated_at)
                           VALUES ('instance_mode', ?, ?)
                           ON CONFLICT(key) DO UPDATE SET
                             value_json=excluded.value_json, updated_at=excluded.updated_at""",
                        (_json_dump(selected), time.time()),
                    )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._conn.execute(
                "SELECT value_json FROM settings WHERE key=?", (key,)
            ).fetchone()
        return _json_load(row[0], default) if row else default

    def get_settings(
        self, keys: Iterable[str], defaults: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        requested = list(dict.fromkeys(str(key) for key in keys))
        if not requested:
            return {}
        placeholders = ",".join("?" for _ in requested)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT key, value_json FROM settings WHERE key IN ({placeholders})",
                requested,
            ).fetchall()
        result = dict(defaults or {})
        for row in rows:
            result[str(row["key"])] = _json_load(row["value_json"], result.get(str(row["key"])))
        return {key: result.get(key) for key in requested}

    def get_settings_by_prefix(self, prefix: str) -> dict[str, Any]:
        """Return persisted settings whose key begins with ``prefix``."""
        prefix = str(prefix)
        with self._lock:
            rows = self._conn.execute(
                "SELECT key, value_json FROM settings WHERE substr(key, 1, ?)=? ORDER BY key",
                (len(prefix), prefix),
            ).fetchall()
        return {str(row["key"]): _json_load(row["value_json"]) for row in rows}

    def backup_bytes(self) -> bytes:
        """Create a consistent SQLite online-backup snapshot as raw database bytes."""
        with self._lock:
            if hasattr(sqlite3.Connection, "serialize"):
                target = sqlite3.connect(":memory:")
                try:
                    self._conn.backup(target)
                    return target.serialize()
                finally:
                    target.close()
            with tempfile.TemporaryDirectory(prefix="hyperflow-db-backup-") as directory:
                path = Path(directory) / "hyperflow.sqlite3"
                target = sqlite3.connect(path)
                try:
                    self._conn.backup(target)
                finally:
                    target.close()
                return path.read_bytes()

    def set_setting(self, key: str, value: Any) -> None:
        self.set_settings({key: value})

    def set_settings(self, values: dict[str, Any]) -> None:
        """Persist a settings patch atomically in one SQLite transaction."""
        if not values:
            return
        now = time.time()
        rows = [(str(key), _json_dump(value), now) for key, value in values.items()]
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.executemany(
                    """INSERT INTO settings(key, value_json, updated_at) VALUES (?, ?, ?)
                       ON CONFLICT(key) DO UPDATE SET
                         value_json=excluded.value_json, updated_at=excluded.updated_at""",
                    rows,
                )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def journal_mode(self) -> str:
        with self._lock:
            row = self._conn.execute("PRAGMA journal_mode").fetchone()
        return str(row[0]).lower() if row else "unknown"

    def indexes(self, table: str) -> list[str]:
        allowed = {"market_ticks", "signals", "patterns", "trades", "training_samples"}
        if table not in allowed:
            raise ValueError("Unsupported table")
        with self._lock:
            rows = self._conn.execute(f"PRAGMA index_list({table})").fetchall()
        return [str(row["name"]) for row in rows]

    def close(self) -> None:
        with self._lock:
            # سرعت: آمار کوئری را قبل از بستن به‌روز نگه دار (SQLite best practice).
            try:
                self._conn.execute("PRAGMA optimize")
            except Exception:
                pass
            self._conn.close()


    # ==== کیف مجازی مستقل بیت‌یونیکس (Virtual Bitunix Portfolio) ====
    # جدول‌های bx_* جمعیتِ outcome جدا از معاملات Hyperliquid هستند (استقلال داده).
    # هیچ ردیفی با قیمت ساختگی ساخته نمی‌شود: نبودِ داده = SKIPPED با علت.

    def _ensure_bx_tables(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS bx_wallet (
                    wallet_id TEXT PRIMARY KEY,
                    initial_balance_usdt REAL NOT NULL,
                    balance_usdt REAL NOT NULL,
                    realized_pnl_usdt REAL NOT NULL DEFAULT 0,
                    fees_paid_usdt REAL NOT NULL DEFAULT 0,
                    wins INTEGER NOT NULL DEFAULT 0,
                    losses INTEGER NOT NULL DEFAULT 0,
                    flats INTEGER NOT NULL DEFAULT 0,
                    updated_ts REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS bx_trades (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    signal_id INTEGER NOT NULL UNIQUE,
                    brain_id TEXT NOT NULL DEFAULT 'v1',
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'OPEN',
                    pattern_key TEXT,
                    probability REAL,
                    entry_ts REAL, entry_price REAL,
                    position_usdt REAL, leverage REAL, qty REAL,
                    fee_pct REAL, tp_price REAL, sl_price REAL, max_hold_sec REAL,
                    exit_ts REAL, exit_price REAL, exit_reason TEXT,
                    gross_pnl REAL, fee REAL, net_pnl REAL, outcome TEXT,
                    criteria_json TEXT NOT NULL DEFAULT '{}',
                    bc_score REAL,
                    skip_reason TEXT,
                    source TEXT NOT NULL DEFAULT 'HYPERLIQUID_SIGNAL',
                    quality TEXT NOT NULL DEFAULT 'OK',
                    created_ts REAL NOT NULL,
                    closed_at REAL
                );
                CREATE INDEX IF NOT EXISTS idx_bx_trades_status ON bx_trades(status);
                CREATE INDEX IF NOT EXISTS idx_bx_trades_brain ON bx_trades(brain_id);
                CREATE TABLE IF NOT EXISTS bx_weight_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    criterion TEXT NOT NULL,
                    old_value REAL NOT NULL,
                    new_value REAL NOT NULL,
                    reason TEXT NOT NULL,
                    source TEXT NOT NULL,
                    sample_n INTEGER NOT NULL DEFAULT 0
                );
                """
            )
            self._migrate_bx_tables()
            self._ensure_b3b4_tables()
            self._conn.commit()

    def _migrate_bx_tables(self) -> None:
        """مهاجرت امن: دو کیف (B3/ENS) + برچسب معامله + شواهد وزن — بدون حذف تاریخچه."""
        # --- bx_wallet: اسکیمای تک‌ردیفی (id=1) → کلید wallet_id؛ ردیف قدیمی = ENS ---
        info = self._conn.execute("PRAGMA table_info(bx_wallet)").fetchall()
        cols = {str(r["name"]) for r in info}
        if "wallet_id" not in cols:
            self._conn.execute("ALTER TABLE bx_wallet RENAME TO bx_wallet_v1_backup")
            self._conn.execute(
                """CREATE TABLE bx_wallet (
                    wallet_id TEXT PRIMARY KEY,
                    initial_balance_usdt REAL NOT NULL,
                    balance_usdt REAL NOT NULL,
                    realized_pnl_usdt REAL NOT NULL DEFAULT 0,
                    fees_paid_usdt REAL NOT NULL DEFAULT 0,
                    wins INTEGER NOT NULL DEFAULT 0,
                    losses INTEGER NOT NULL DEFAULT 0,
                    flats INTEGER NOT NULL DEFAULT 0,
                    updated_ts REAL NOT NULL)"""
            )
            self._conn.execute(
                """INSERT INTO bx_wallet
                   (wallet_id, initial_balance_usdt, balance_usdt, realized_pnl_usdt,
                    fees_paid_usdt, wins, losses, flats, updated_ts)
                   SELECT 'ENS', initial_balance_usdt, balance_usdt, realized_pnl_usdt,
                    fees_paid_usdt, wins, losses, flats, updated_ts FROM bx_wallet_v1_backup"""
            )
        # --- ستون‌های جدید bx_trades ---
        trade_cols = {
            "wallet_id": "TEXT NOT NULL DEFAULT 'ENS'",
            "brain_ids": "TEXT",
            "is_multi_brain": "INTEGER NOT NULL DEFAULT 0",
            "agreement_type": "TEXT",
            "fill_model": "TEXT",
            "slippage_pct": "REAL",
            "entry_fee": "REAL",
            "exit_fee": "REAL",
            "evidence": "TEXT",
            "best_price": "REAL",
        }
        existing = {str(r["name"]) for r in self._conn.execute("PRAGMA table_info(bx_trades)").fetchall()}
        for name, decl in trade_cols.items():
            if name not in existing:
                self._conn.execute(f"ALTER TABLE bx_trades ADD COLUMN {name} {decl}")
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_bx_trades_wallet ON bx_trades(wallet_id)"
        )
        # --- شواهد در تاریخچهٔ وزن ---
        wl_cols = {str(r["name"]) for r in self._conn.execute("PRAGMA table_info(bx_weight_log)").fetchall()}
        if "evidence" not in wl_cols:
            self._conn.execute("ALTER TABLE bx_weight_log ADD COLUMN evidence TEXT")
        # --- ردیف کیف‌ها ---
        for wallet_id in ("ENS", "B3"):
            self._conn.execute(
                "INSERT OR IGNORE INTO bx_wallet"
                " (wallet_id, initial_balance_usdt, balance_usdt, updated_ts)"
                " VALUES (?, 1000.0, 1000.0, ?)", (wallet_id, time.time()),
            )

    def _ensure_b3b4_tables(self) -> None:
        """مغز ۳ مستقل + مغز ۴ فرادهنده — هویت کامل سیگنال، مالکیت یادگیری، توصیه‌های نسخه‌دار."""
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS b3_signals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                signal_uid TEXT NOT NULL UNIQUE,
                pattern_id TEXT NOT NULL,
                pattern_schema_version TEXT NOT NULL DEFAULT '1.0',
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                price REAL, score REAL, weight REAL,
                ts_generated REAL NOT NULL,
                ts_received REAL NOT NULL,
                conditions_json TEXT NOT NULL DEFAULT '{}',
                decision_version TEXT,
                weight_version INTEGER NOT NULL DEFAULT 0,
                recommendation_id INTEGER,
                confidence REAL,
                source TEXT, origin TEXT NOT NULL DEFAULT 'b3_own',
                trade_id INTEGER,
                created_ts REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS regime_weight_profiles (
                scope TEXT NOT NULL,
                regime_key TEXT NOT NULL,
                version INTEGER NOT NULL DEFAULT 1,
                weights_json TEXT NOT NULL,
                sample_n INTEGER NOT NULL DEFAULT 0,
                reason TEXT NOT NULL DEFAULT '',
                created_ts REAL NOT NULL,
                updated_ts REAL NOT NULL,
                PRIMARY KEY (scope, regime_key)
            );
            CREATE TABLE IF NOT EXISTS regime_weight_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                scope TEXT NOT NULL,
                regime_key TEXT NOT NULL,
                version INTEGER NOT NULL,
                weights_json TEXT NOT NULL,
                sample_n INTEGER NOT NULL DEFAULT 0,
                reason TEXT NOT NULL DEFAULT '',
                ts REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_rv_snap_lookup
                ON regime_weight_snapshots(scope, regime_key, version);
            CREATE TABLE IF NOT EXISTS regime_switch_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                symbol TEXT,
                from_regime TEXT NOT NULL,
                to_regime TEXT NOT NULL,
                saved_scopes_json TEXT NOT NULL DEFAULT '[]',
                loaded_scopes_json TEXT NOT NULL DEFAULT '[]',
                forked_scopes_json TEXT NOT NULL DEFAULT '[]',
                mode TEXT NOT NULL DEFAULT 'ACTIVE',
                reason TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_rv_switch_ts ON regime_switch_log(ts);
            CREATE TABLE IF NOT EXISTS whs_patterns (
                pattern_id TEXT PRIMARY KEY,
                family TEXT NOT NULL,
                label TEXT NOT NULL DEFAULT '',
                signature_json TEXT NOT NULL DEFAULT '{}',
                market_regime TEXT NOT NULL DEFAULT 'UNKNOWN',
                direction TEXT NOT NULL DEFAULT 'NEUTRAL',
                orderbook_behavior TEXT NOT NULL DEFAULT 'STABLE_DEPTH',
                large_order_behavior TEXT NOT NULL DEFAULT 'NONE',
                timeframes_json TEXT NOT NULL DEFAULT '[]',
                parent_pattern_id TEXT,
                classification TEXT NOT NULL DEFAULT 'UNCONFIRMED_PATTERN',
                validation_status TEXT NOT NULL DEFAULT 'SHADOW_CANDIDATE',
                active_version_id TEXT,
                data_source TEXT NOT NULL DEFAULT 'bitunix_futures',
                created_ts REAL NOT NULL,
                last_observed_ts REAL NOT NULL,
                updated_ts REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS whs_model_versions (
                version_id TEXT PRIMARY KEY,
                pattern_id TEXT NOT NULL,
                parent_version_id TEXT,
                version_num INTEGER NOT NULL,
                weights_json TEXT NOT NULL,
                config_json TEXT NOT NULL DEFAULT '{}',
                dataset_hash TEXT NOT NULL,
                checksum TEXT NOT NULL,
                metrics_json TEXT NOT NULL DEFAULT '{}',
                validation_status TEXT NOT NULL DEFAULT 'CANDIDATE',
                is_approved INTEGER NOT NULL DEFAULT 0,
                created_ts REAL NOT NULL,
                validated_ts REAL,
                reason TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_whs_ver_pat ON whs_model_versions(pattern_id, version_num);
            CREATE TABLE IF NOT EXISTS whs_outcomes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                outcome_uid TEXT NOT NULL UNIQUE,
                pattern_id TEXT NOT NULL,
                version_id TEXT,
                symbol TEXT,
                side TEXT,
                market_regime TEXT NOT NULL DEFAULT 'UNKNOWN',
                whale_regime TEXT NOT NULL DEFAULT 'UNKNOWN',
                source_exchange TEXT NOT NULL DEFAULT 'BITUNIX',
                market_type TEXT NOT NULL DEFAULT 'FUTURES',
                data_source TEXT NOT NULL DEFAULT 'bitunix_futures',
                entry_ts REAL NOT NULL,
                outcome_ts REAL NOT NULL,
                gross_pnl_pct REAL NOT NULL DEFAULT 0,
                fees_pct REAL NOT NULL DEFAULT 0,
                slippage_pct REAL NOT NULL DEFAULT 0,
                funding_pct REAL NOT NULL DEFAULT 0,
                net_pnl_pct REAL NOT NULL DEFAULT 0,
                win INTEGER NOT NULL DEFAULT 0,
                is_oos INTEGER NOT NULL DEFAULT 0,
                features_json TEXT NOT NULL DEFAULT '{}'
            );
            CREATE INDEX IF NOT EXISTS idx_whs_out_pat_ts ON whs_outcomes(pattern_id, outcome_ts);
            CREATE TABLE IF NOT EXISTS whs_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                event_type TEXT NOT NULL,
                symbol TEXT,
                pattern_id TEXT,
                version_id TEXT,
                latency_us REAL NOT NULL DEFAULT 0,
                confidence REAL NOT NULL DEFAULT 0,
                decision TEXT NOT NULL DEFAULT '',
                reason TEXT NOT NULL DEFAULT '',
                details_json TEXT NOT NULL DEFAULT '{}'
            );
            CREATE INDEX IF NOT EXISTS idx_whs_evt_ts ON whs_events(ts);
            CREATE TABLE IF NOT EXISTS b3_pattern_weights (
                pattern_id TEXT PRIMARY KEY,
                schema_version TEXT NOT NULL DEFAULT '1.0',
                weight REAL NOT NULL DEFAULT 1.0,
                n_trades INTEGER NOT NULL DEFAULT 0,
                n_wins INTEGER NOT NULL DEFAULT 0,
                net_pnl REAL NOT NULL DEFAULT 0,
                updated_ts REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS b3_weight_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                pattern_id TEXT NOT NULL,
                old_value REAL NOT NULL,
                new_value REAL NOT NULL,
                reason TEXT NOT NULL,
                trade_id INTEGER,
                sample_n INTEGER NOT NULL DEFAULT 0,
                source TEXT NOT NULL DEFAULT 'b3_own_outcomes'
            );
            CREATE TABLE IF NOT EXISTS b4_recommendations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                rec_uid TEXT NOT NULL UNIQUE,
                created_ts REAL NOT NULL,
                applies_from_seq INTEGER NOT NULL DEFAULT 0,
                model_version TEXT, weight_version INTEGER NOT NULL DEFAULT 0,
                direction TEXT, target_pattern TEXT, side TEXT,
                condition TEXT, evidence_json TEXT NOT NULL DEFAULT '{}',
                sample_n INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'active'
            );
            CREATE TABLE IF NOT EXISTS b4_observations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                b3_signal_id INTEGER NOT NULL,
                b3_signal_uid TEXT,
                ts REAL NOT NULL,
                hl_snapshot_json TEXT NOT NULL DEFAULT '{}',
                hl_snapshot_status TEXT NOT NULL DEFAULT 'MISSING',
                b1b2_refs_json TEXT NOT NULL DEFAULT '[]',
                b3_decision_version TEXT,
                b3_weight_version INTEGER NOT NULL DEFAULT 0,
                created_ts REAL NOT NULL
            );
            """
        )

    # ==== مغز ۳ مستقل: سیگنال‌ها / وزن‌های الگو / انتساب یادگیری ====

    def b3_ensure_pattern_weight(self, pattern_id: str, schema_version: str, default_weight: float) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO b3_pattern_weights"
                " (pattern_id, schema_version, weight, updated_ts) VALUES (?, ?, ?, ?)",
                (str(pattern_id), str(schema_version), float(default_weight), time.time()),
            )
            self._conn.commit()

    def b3_get_pattern_weight(self, pattern_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM b3_pattern_weights WHERE pattern_id=?", (str(pattern_id),)
            ).fetchone()
        return dict(row) if row else None

    def b3_get_all_pattern_weights(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM b3_pattern_weights ORDER BY pattern_id"
            ).fetchall()
        return [dict(r) for r in rows]

    # ==== Phase 12: Regime Weight Vault persistence (append-only snapshots) ====

    def rv_get_all_pattern_stats(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM pattern_stats ORDER BY pattern_key"
            ).fetchall()
        return [dict(r) for r in rows]

    def rv_restore_pattern_stats(self, payload: dict[str, Any]) -> None:
        now = time.time()
        with self._lock:
            for pattern_key, fields in (payload or {}).items():
                self._conn.execute(
                    """INSERT INTO pattern_stats
                       (pattern_key, samples_seen, net_return_mean, flow_exit_samples, flow_exit_mean, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT(pattern_key) DO UPDATE SET
                         samples_seen=excluded.samples_seen,
                         net_return_mean=excluded.net_return_mean,
                         flow_exit_samples=excluded.flow_exit_samples,
                         flow_exit_mean=excluded.flow_exit_mean,
                         updated_at=excluded.updated_at""",
                    (
                        str(pattern_key),
                        int(fields.get("samples_seen") or 0),
                        fields.get("net_return_mean"),
                        int(fields.get("flow_exit_samples") or 0),
                        fields.get("flow_exit_mean"),
                        now,
                    ),
                )
            self._conn.commit()

    def rv_get_profile(self, scope: str, regime_key: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM regime_weight_profiles WHERE scope=? AND regime_key=?",
                (str(scope), str(regime_key)),
            ).fetchone()
        if not row:
            return None
        d = dict(row)
        try:
            d["weights"] = json.loads(d.get("weights_json") or "{}")
        except (TypeError, ValueError):
            d["weights"] = {}
        return d

    def rv_upsert_profile(
        self,
        *,
        scope: str,
        regime_key: str,
        payload: dict[str, Any],
        sample_n: int = 0,
        reason: str = "",
        ts: float | None = None,
    ) -> int:
        now = float(ts if ts is not None else time.time())
        encoded = json.dumps(payload or {}, sort_keys=True, ensure_ascii=False, default=str)
        with self._lock:
            cur_row = self._conn.execute(
                "SELECT version FROM regime_weight_profiles WHERE scope=? AND regime_key=?",
                (str(scope), str(regime_key)),
            ).fetchone()
            new_ver = (int(cur_row["version"]) + 1) if cur_row else 1
            self._conn.execute(
                """INSERT INTO regime_weight_profiles
                   (scope, regime_key, version, weights_json, sample_n, reason, created_ts, updated_ts)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(scope, regime_key) DO UPDATE SET
                     version=excluded.version,
                     weights_json=excluded.weights_json,
                     sample_n=excluded.sample_n,
                     reason=excluded.reason,
                     updated_ts=excluded.updated_ts""",
                (str(scope), str(regime_key), new_ver, encoded, int(sample_n), str(reason or ""), now, now),
            )
            self._conn.execute(
                """INSERT INTO regime_weight_snapshots
                   (scope, regime_key, version, weights_json, sample_n, reason, ts)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (str(scope), str(regime_key), new_ver, encoded, int(sample_n), str(reason or ""), now),
            )
            self._conn.commit()
            return new_ver

    def rv_list_profiles(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT scope, regime_key, version, sample_n, reason, created_ts, updated_ts"
                " FROM regime_weight_profiles ORDER BY regime_key, scope"
            ).fetchall()
        return [dict(r) for r in rows]

    def rv_log_switch(self, evt: dict[str, Any]) -> int:
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO regime_switch_log
                   (ts, symbol, from_regime, to_regime, saved_scopes_json, loaded_scopes_json, forked_scopes_json, mode, reason)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    float(evt.get("ts") or time.time()),
                    evt.get("symbol"),
                    str(evt.get("from_regime") or "UNKNOWN"),
                    str(evt.get("to_regime") or "UNKNOWN"),
                    json.dumps(list(evt.get("saved_scopes") or [])),
                    json.dumps(list(evt.get("loaded_scopes") or [])),
                    json.dumps(list(evt.get("forked_scopes") or [])),
                    str(evt.get("mode") or "ACTIVE"),
                    str(evt.get("reason") or ""),
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def rv_get_switches(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM regime_switch_log ORDER BY id DESC LIMIT ?", (max(1, int(limit)),)
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            for k in ("saved_scopes", "loaded_scopes", "forked_scopes"):
                try:
                    d[k] = json.loads(d.pop(f"{k}_json") or "[]")
                except (TypeError, ValueError):
                    d[k] = []
            out.append(d)
        return out

    def rv_count_switches(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS n FROM regime_switch_log").fetchone()
        return int(row["n"] or 0) if row else 0

    # ==== Phase 13: WALL HUNTER SHADOW persistent pattern library ====

    @staticmethod
    def _whs_decode_pattern(row: Any) -> dict[str, Any]:
        d = dict(row)
        for col in ("signature", "timeframes"):
            raw = d.pop(f"{col}_json", "{}" if col == "signature" else "[]")
            try:
                d[col] = json.loads(raw or ("{}" if col == "signature" else "[]"))
            except (TypeError, ValueError):
                d[col] = {} if col == "signature" else []
        return d

    @staticmethod
    def _whs_decode_version(row: Any) -> dict[str, Any]:
        d = dict(row)
        for col in ("weights", "config", "metrics"):
            raw = d.pop(f"{col}_json", "{}")
            try:
                d[col] = json.loads(raw or "{}")
            except (TypeError, ValueError):
                d[col] = {}
        return d

    def whs_upsert_pattern(self, rec: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                """INSERT INTO whs_patterns (
                     pattern_id, family, label, signature_json, market_regime, direction,
                     orderbook_behavior, large_order_behavior, timeframes_json, parent_pattern_id,
                     classification, validation_status, active_version_id, data_source,
                     created_ts, last_observed_ts, updated_ts
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(pattern_id) DO UPDATE SET
                     family=excluded.family,
                     label=excluded.label,
                     signature_json=excluded.signature_json,
                     market_regime=excluded.market_regime,
                     direction=excluded.direction,
                     orderbook_behavior=excluded.orderbook_behavior,
                     large_order_behavior=excluded.large_order_behavior,
                     timeframes_json=excluded.timeframes_json,
                     parent_pattern_id=excluded.parent_pattern_id,
                     classification=excluded.classification,
                     validation_status=excluded.validation_status,
                     active_version_id=excluded.active_version_id,
                     updated_ts=excluded.updated_ts""",
                (
                    str(rec["pattern_id"]), str(rec["family"]), str(rec.get("label") or ""),
                    json.dumps(rec.get("signature") or {}, sort_keys=True),
                    str(rec.get("market_regime") or "UNKNOWN"),
                    str(rec.get("direction") or "NEUTRAL"),
                    str(rec.get("orderbook_behavior") or "STABLE_DEPTH"),
                    str(rec.get("large_order_behavior") or "NONE"),
                    json.dumps(list(rec.get("timeframes") or [])),
                    rec.get("parent_pattern_id"),
                    str(rec.get("classification") or "UNCONFIRMED_PATTERN"),
                    str(rec.get("validation_status") or "SHADOW_CANDIDATE"),
                    rec.get("active_version_id"),
                    str(rec.get("data_source") or "bitunix_futures"),
                    float(rec.get("created_ts") or time.time()),
                    float(rec.get("last_observed_ts") or time.time()),
                    float(rec.get("updated_ts") or time.time()),
                ),
            )
            self._conn.commit()

    def whs_update_pattern_fields(self, pattern_id: str, fields: dict[str, Any]) -> None:
        if not fields:
            return
        allowed = {
            "classification", "validation_status", "active_version_id",
            "last_observed_ts", "updated_ts", "label",
        }
        clean = {k: v for k, v in fields.items() if k in allowed}
        if not clean:
            return
        sets = ", ".join(f"{k}=?" for k in clean)
        with self._lock:
            self._conn.execute(
                f"UPDATE whs_patterns SET {sets} WHERE pattern_id=?",
                (*clean.values(), str(pattern_id)),
            )
            self._conn.commit()

    def whs_touch_pattern(self, pattern_id: str, ts: float) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE whs_patterns SET last_observed_ts=? WHERE pattern_id=?",
                (float(ts), str(pattern_id)),
            )
            self._conn.commit()

    def whs_get_pattern(self, pattern_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM whs_patterns WHERE pattern_id=?", (str(pattern_id),)
            ).fetchone()
        return self._whs_decode_pattern(row) if row else None

    def whs_list_patterns(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM whs_patterns ORDER BY family, pattern_id"
            ).fetchall()
        return [self._whs_decode_pattern(r) for r in rows]

    def whs_insert_version(self, rec: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                """INSERT OR IGNORE INTO whs_model_versions (
                     version_id, pattern_id, parent_version_id, version_num,
                     weights_json, config_json, dataset_hash, checksum, metrics_json,
                     validation_status, is_approved, created_ts, validated_ts, reason
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    str(rec["version_id"]), str(rec["pattern_id"]), rec.get("parent_version_id"),
                    int(rec["version_num"]),
                    json.dumps(rec.get("weights") or {}, sort_keys=True),
                    json.dumps(rec.get("config") or {}, sort_keys=True),
                    str(rec.get("dataset_hash") or ""),
                    str(rec.get("checksum") or ""),
                    json.dumps(rec.get("metrics") or {}, sort_keys=True),
                    str(rec.get("validation_status") or "CANDIDATE"),
                    int(bool(rec.get("is_approved", 0))),
                    float(rec.get("created_ts") or time.time()),
                    rec.get("validated_ts"),
                    str(rec.get("reason") or ""),
                ),
            )
            self._conn.commit()

    def whs_update_version(self, version_id: str, fields: dict[str, Any]) -> None:
        allowed = {"validation_status", "is_approved", "validated_ts", "reason"}
        clean = {k: v for k, v in fields.items() if k in allowed}
        if not clean:
            return
        sets = ", ".join(f"{k}=?" for k in clean)
        with self._lock:
            self._conn.execute(
                f"UPDATE whs_model_versions SET {sets} WHERE version_id=?",
                (*clean.values(), str(version_id)),
            )
            self._conn.commit()

    def whs_get_version(self, version_id: str | None) -> dict[str, Any] | None:
        if not version_id:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM whs_model_versions WHERE version_id=?", (str(version_id),)
            ).fetchone()
        return self._whs_decode_version(row) if row else None

    def whs_list_versions(self, pattern_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM whs_model_versions WHERE pattern_id=? ORDER BY version_num DESC",
                (str(pattern_id),),
            ).fetchall()
        return [self._whs_decode_version(r) for r in rows]

    def whs_next_version_num(self, pattern_id: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT MAX(version_num) AS m FROM whs_model_versions WHERE pattern_id=?",
                (str(pattern_id),),
            ).fetchone()
        return (int(row["m"]) + 1) if (row and row["m"] is not None) else 1

    def whs_insert_outcome(self, rec: dict[str, Any]) -> bool:
        with self._lock:
            cur = self._conn.execute(
                """INSERT OR IGNORE INTO whs_outcomes (
                     outcome_uid, pattern_id, version_id, symbol, side,
                     market_regime, whale_regime, source_exchange, market_type, data_source,
                     entry_ts, outcome_ts, gross_pnl_pct, fees_pct, slippage_pct, funding_pct,
                     net_pnl_pct, win, is_oos, features_json
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    str(rec["outcome_uid"]), str(rec["pattern_id"]), rec.get("version_id"),
                    str(rec.get("symbol") or ""), str(rec.get("side") or ""),
                    str(rec.get("market_regime") or "UNKNOWN"),
                    str(rec.get("whale_regime") or "UNKNOWN"),
                    str(rec.get("source_exchange") or "BITUNIX"),
                    str(rec.get("market_type") or "FUTURES"),
                    str(rec.get("data_source") or "bitunix_futures"),
                    float(rec.get("entry_ts") or time.time()),
                    float(rec.get("outcome_ts") or time.time()),
                    float(rec.get("gross_pnl_pct") or 0.0),
                    float(rec.get("fees_pct") or 0.0),
                    float(rec.get("slippage_pct") or 0.0),
                    float(rec.get("funding_pct") or 0.0),
                    float(rec.get("net_pnl_pct") or 0.0),
                    int(bool(rec.get("win", 0))),
                    int(bool(rec.get("is_oos", 0))),
                    json.dumps(rec.get("features") or {}, sort_keys=True),
                ),
            )
            self._conn.commit()
            return int(cur.rowcount or 0) > 0

    def whs_get_outcomes(self, pattern_id: str, limit: int = 500) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM whs_outcomes WHERE pattern_id=? ORDER BY outcome_ts ASC, id ASC LIMIT ?",
                (str(pattern_id), max(1, int(limit))),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["features"] = json.loads(d.pop("features_json") or "{}")
            except (TypeError, ValueError):
                d["features"] = {}
            out.append(d)
        return out

    def whs_get_all_outcomes(self, limit: int = 5000) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM whs_outcomes ORDER BY outcome_ts ASC, id ASC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["features"] = json.loads(d.pop("features_json") or "{}")
            except (TypeError, ValueError):
                d["features"] = {}
            out.append(d)
        return out

    def whs_log_event(self, evt: dict[str, Any]) -> int:
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO whs_events (
                     ts, event_type, symbol, pattern_id, version_id,
                     latency_us, confidence, decision, reason, details_json
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    float(evt.get("ts") or time.time()),
                    str(evt.get("event_type") or "INFO"),
                    evt.get("symbol"),
                    evt.get("pattern_id"),
                    evt.get("version_id"),
                    float(evt.get("latency_us") or 0.0),
                    float(evt.get("confidence") or 0.0),
                    str(evt.get("decision") or ""),
                    str(evt.get("reason") or ""),
                    json.dumps(evt.get("details") or {}, default=str),
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def whs_get_events(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM whs_events ORDER BY id DESC LIMIT ?", (max(1, int(limit)),)
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["details"] = json.loads(d.pop("details_json") or "{}")
            except (TypeError, ValueError):
                d["details"] = {}
            out.append(d)
        return out

    def b3_update_pattern_weight(self, pattern_id: str, fields: dict[str, Any]) -> None:
        allowed = {"schema_version", "weight", "n_trades", "n_wins", "net_pnl"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        updates["updated_ts"] = time.time()
        sets = ", ".join(f"{k}=?" for k in updates)
        with self._lock:
            self._conn.execute(
                f"UPDATE b3_pattern_weights SET {sets} WHERE pattern_id=?",
                (*updates.values(), str(pattern_id)),
            )
            self._conn.commit()

    def b3_log_weight_change(self, rec: dict[str, Any]) -> int | None:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO b3_weight_log (ts, pattern_id, old_value, new_value, reason, trade_id, sample_n, source)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (float(rec.get("ts") or time.time()), str(rec.get("pattern_id")),
                 float(rec.get("old_value")), float(rec.get("new_value")),
                 str(rec.get("reason") or ""), rec.get("trade_id"),
                 int(rec.get("sample_n") or 0), str(rec.get("source") or "b3_own_outcomes")),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def b3_has_weight_log_for_trade(self, trade_id: int) -> bool:
        """Return True if this B3 trade_id has already logged a weight change."""
        tid = int(trade_id or 0)
        if tid <= 0:
            return False
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM b3_weight_log WHERE trade_id=? LIMIT 1",
                (tid,),
            ).fetchone()
        return row is not None

    def b3_get_weight_log(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM b3_weight_log ORDER BY id DESC LIMIT ?", (max(1, int(limit)),)
            ).fetchall()
        return [dict(r) for r in rows]

    def b3_weight_version(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS n FROM b3_weight_log").fetchone()
        return int(row["n"] or 0) if row else 0

    def b3_insert_signal(self, rec: dict[str, Any]) -> int | None:
        cols = (
            "signal_uid", "pattern_id", "pattern_schema_version", "symbol", "side",
            "price", "score", "weight", "ts_generated", "ts_received", "conditions_json",
            "decision_version", "weight_version", "recommendation_id", "confidence",
            "source", "origin", "created_ts",
        )
        values = {c: rec.get(c) for c in cols if rec.get(c) is not None}
        values.setdefault("created_ts", time.time())
        values.setdefault("conditions_json", "{}")
        values.setdefault("origin", "b3_own")
        names = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        with self._lock:
            cur = self._conn.execute(
                f"INSERT INTO b3_signals ({names}) VALUES ({marks})",
                tuple(values.values()),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def b3_attach_trade(self, signal_id: int, trade_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE b3_signals SET trade_id=? WHERE id=?", (int(trade_id), int(signal_id))
            )
            self._conn.commit()

    def b3_get_signals(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM b3_signals ORDER BY id DESC LIMIT ?", (max(1, int(limit)),)
            ).fetchall()
        return [dict(r) for r in rows]

    def b3_signal_count(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS n FROM b3_signals").fetchone()
        return int(row["n"] or 0) if row else 0

    # ==== مغز ۴: توصیه‌های نسخه‌دار + مشاهدات immutable ====

    def b4_next_rec_seq(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS n FROM b4_recommendations").fetchone()
        return int(row["n"] or 0) if row else 0

    def b4_insert_recommendation(self, rec: dict[str, Any]) -> int | None:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO b4_recommendations"
                " (rec_uid, created_ts, applies_from_seq, model_version, weight_version,"
                "  direction, target_pattern, side, condition, evidence_json, sample_n, status)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (str(rec.get("rec_uid")), float(rec.get("created_ts") or time.time()),
                 int(rec.get("applies_from_seq") or 0), str(rec.get("model_version") or ""),
                 int(rec.get("weight_version") or 0), str(rec.get("direction") or ""),
                 str(rec.get("target_pattern") or "*"), str(rec.get("side") or "*"),
                 str(rec.get("condition") or ""), str(rec.get("evidence_json") or "{}"),
                 int(rec.get("sample_n") or 0), str(rec.get("status") or "active")),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def b4_get_recommendations(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM b4_recommendations ORDER BY id DESC LIMIT ?", (max(1, int(limit)),)
            ).fetchall()
        return [dict(r) for r in rows]

    def b4_insert_observation(self, rec: dict[str, Any]) -> int | None:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO b4_observations"
                " (b3_signal_id, b3_signal_uid, ts, hl_snapshot_json, hl_snapshot_status,"
                "  b1b2_refs_json, b3_decision_version, b3_weight_version, created_ts)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (int(rec.get("b3_signal_id") or 0), str(rec.get("b3_signal_uid") or ""),
                 float(rec.get("ts") or 0.0), str(rec.get("hl_snapshot_json") or "{}"),
                 str(rec.get("hl_snapshot_status") or "MISSING"),
                 str(rec.get("b1b2_refs_json") or "[]"),
                 str(rec.get("b3_decision_version") or ""),
                 int(rec.get("b3_weight_version") or 0), time.time()),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def b4_get_observations(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM b4_observations ORDER BY id DESC LIMIT ?", (max(1, int(limit)),)
            ).fetchall()
        return [dict(r) for r in rows]

    def bx_insert_trade(self, rec: dict[str, Any]) -> int | None:
        """ثبت معاملهٔ مجازی بیت‌یونیکس — یکتایی per signal_id (dedupe)."""
        cols = (
            "signal_id", "brain_id", "symbol", "side", "status", "pattern_key",
            "probability", "entry_ts", "entry_price", "position_usdt", "leverage",
            "qty", "fee_pct", "tp_price", "sl_price", "max_hold_sec", "exit_ts",
            "exit_price", "exit_reason", "gross_pnl", "fee", "net_pnl", "outcome",
            "criteria_json", "bc_score", "skip_reason", "source", "quality",
            "created_ts", "closed_at",
            "wallet_id", "brain_ids", "is_multi_brain", "agreement_type",
            "fill_model", "slippage_pct", "entry_fee", "exit_fee", "evidence",
            "best_price",
        )
        values = {c: rec.get(c) for c in cols if rec.get(c) is not None}
        values.setdefault("created_ts", time.time())
        values.setdefault("criteria_json", "{}")
        names = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                existing = self._conn.execute(
                    "SELECT id FROM bx_trades WHERE signal_id=?",
                    (int(rec.get("signal_id") or 0),),
                ).fetchone()
                if existing is not None:
                    self._conn.commit()
                    return int(existing["id"])
                cur = self._conn.execute(
                    f"INSERT INTO bx_trades ({names}) VALUES ({marks})",
                    tuple(values.values()),
                )
                self._conn.commit()
                return int(cur.lastrowid)
            except Exception:
                self._conn.rollback()
                return None

    _BX_TRADE_COLUMNS = {
        "status", "exit_ts", "exit_price", "exit_reason", "gross_pnl", "fee",
        "net_pnl", "outcome", "closed_at", "quality", "skip_reason",
        "entry_fee", "exit_fee", "best_price",
        "qty", "position_usdt", "sl_price",
    }

    def bx_update_trade(self, trade_id: int, fields: dict[str, Any]) -> None:
        updates = {k: v for k, v in fields.items() if k in self._BX_TRADE_COLUMNS}
        if not updates:
            return
        sets = ", ".join(f"{k}=?" for k in updates)
        with self._lock:
            self._conn.execute(
                f"UPDATE bx_trades SET {sets} WHERE id=?", (*updates.values(), int(trade_id))
            )
            self._conn.commit()

    def bx_get_open_trades(self, symbol: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM bx_trades WHERE status='OPEN'"
        params: list[Any] = []
        if symbol:
            sql += " AND symbol=?"
            params.append(str(symbol).upper())
        sql += " ORDER BY id ASC"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def bx_get_trades(
        self, limit: int = 50, status: str | None = None, brain_id: str | None = None,
        wallet_id: str | None = None,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        sql = "SELECT * FROM bx_trades"
        filters, params = [], []
        if status:
            filters.append("status=?")
            params.append(str(status).upper())
        if brain_id:
            filters.append("brain_id=?")
            params.append(str(brain_id))
        if wallet_id:
            filters.append("wallet_id=?")
            params.append(str(wallet_id).upper())
        if filters:
            sql += " WHERE " + " AND ".join(filters)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def bx_get_all_trades(
        self, status: str | None = None, brain_id: str | None = None,
        wallet_id: str | None = None, order: str = "ASC",
    ) -> list[dict[str, Any]]:
        """خواندن همهٔ ردیف‌های bx_trades بدون سقف ۵۰۰تایی API وب (برای یادگیری/بازپخش)."""
        sql = "SELECT * FROM bx_trades"
        filters, params = [], []
        if status:
            filters.append("status=?")
            params.append(str(status).upper())
        if brain_id:
            filters.append("brain_id=?")
            params.append(str(brain_id))
        if wallet_id:
            filters.append("wallet_id=?")
            params.append(str(wallet_id).upper())
        if filters:
            sql += " WHERE " + " AND ".join(filters)
        direction = "DESC" if str(order).upper() == "DESC" else "ASC"
        sql += f" ORDER BY id {direction}"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def bx_get_wallet(self, initial_default: float = 1000.0, wallet_id: str = "ENS") -> dict[str, Any]:
        """کیفِ یک دفتر (پیش‌فرض ENS برای سازگاری). ردیف نباشد با موجودی اولیه ساخته می‌شود."""
        wid = str(wallet_id or "ENS").upper()
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM bx_wallet WHERE wallet_id=?", (wid,)
            ).fetchone()
            if row is None:
                self._conn.execute(
                    "INSERT INTO bx_wallet (wallet_id, initial_balance_usdt, balance_usdt, updated_ts)"
                    " VALUES (?, ?, ?, ?)",
                    (wid, float(initial_default), float(initial_default), time.time()),
                )
                self._conn.commit()
                row = self._conn.execute(
                    "SELECT * FROM bx_wallet WHERE wallet_id=?", (wid,)
                ).fetchone()
        return dict(row)

    def bx_get_wallets(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM bx_wallet ORDER BY wallet_id"
            ).fetchall()
        return [dict(r) for r in rows]

    def bx_update_wallet_after_close(
        self, net_pnl: float, fee: float, outcome: str, wallet_id: str = "ENS"
    ) -> None:
        wid = str(wallet_id or "ENS").upper()
        col = {"WIN": "wins", "LOSS": "losses"}.get(str(outcome), "flats")
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO bx_wallet (wallet_id, initial_balance_usdt, balance_usdt, updated_ts)"
                " VALUES (?, 1000.0, 1000.0, ?)", (wid, time.time()),
            )
            self._conn.execute(
                f"""UPDATE bx_wallet SET
                        balance_usdt = balance_usdt + ?,
                        realized_pnl_usdt = realized_pnl_usdt + ?,
                        fees_paid_usdt = fees_paid_usdt + ?,
                        {col} = {col} + 1,
                        updated_ts = ?
                    WHERE wallet_id=?""",
                (float(net_pnl), float(net_pnl), float(fee), time.time(), wid),
            )
            self._conn.commit()

    def bx_log_weight_change(self, rec: dict[str, Any]) -> int | None:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO bx_weight_log (ts, criterion, old_value, new_value, reason, source, sample_n, evidence)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    float(rec.get("ts") or time.time()), str(rec.get("criterion")),
                    float(rec.get("old_value")), float(rec.get("new_value")),
                    str(rec.get("reason") or ""), str(rec.get("source") or ""),
                    int(rec.get("sample_n") or 0),
                    str(rec.get("evidence") or ""),
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def bx_get_weight_log(self, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM bx_weight_log ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    def bx_last_weight_change_ts(self) -> float:
        with self._lock:
            row = self._conn.execute("SELECT MAX(ts) AS ts FROM bx_weight_log").fetchone()
        return float(row["ts"] or 0.0) if row else 0.0

    def bx_performance_by_brain(self, wallet_id: str | None = None) -> list[dict[str, Any]]:
        """عملکرد هر مغز روی هر کیف — جدا از نتایج Hyperliquid."""
        sql = """SELECT wallet_id, brain_id,
                        COUNT(*) AS n,
                        SUM(CASE WHEN outcome='WIN' THEN 1 ELSE 0 END) AS wins,
                        SUM(CASE WHEN outcome='LOSS' THEN 1 ELSE 0 END) AS losses,
                        SUM(CASE WHEN status='SKIPPED' THEN 1 ELSE 0 END) AS skipped,
                        SUM(CASE WHEN is_multi_brain=1 THEN 1 ELSE 0 END) AS multi_brain_n,
                        COALESCE(SUM(net_pnl), 0) AS net_pnl,
                        COALESCE(SUM(fee), 0) AS fees,
                        COALESCE(SUM(gross_pnl), 0) AS gross_pnl
                 FROM bx_trades"""
        params: list[Any] = []
        if wallet_id:
            sql += " WHERE wallet_id=?"
            params.append(str(wallet_id).upper())
        sql += " GROUP BY wallet_id, brain_id ORDER BY wallet_id, brain_id"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]


    def bx_before_after_weight_changes(self) -> dict[str, Any]:
        """مقایسهٔ عملکرد قبل/بعد از نخستین اصلاح وزن (کالیبراسیون)."""
        first_ts = self.bx_last_weight_change_ts()
        with self._lock:
            rows = self._conn.execute(
                """SELECT closed_at, outcome, net_pnl FROM bx_trades
                   WHERE status='CLOSED' AND quality='OK' ORDER BY closed_at ASC"""
            ).fetchall()
        def _agg(items: list) -> dict[str, Any]:
            n = len(items)
            wins = sum(1 for r in items if r["outcome"] == "WIN")
            net = sum(float(r["net_pnl"] or 0.0) for r in items)
            return {"n": n, "wins": wins, "win_rate_pct": round(wins / n * 100, 2) if n else None,
                    "net_pnl": round(net, 4)}
        if not first_ts:
            return {"first_change_ts": None, "before": _agg([]), "after": _agg([dict(r) for r in rows])}
        before = [dict(r) for r in rows if float(r["closed_at"] or 0.0) < first_ts]
        after = [dict(r) for r in rows if float(r["closed_at"] or 0.0) >= first_ts]
        return {"first_change_ts": first_ts, "before": _agg(before), "after": _agg(after)}
