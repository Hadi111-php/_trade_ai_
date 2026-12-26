"""Read-only, zero-dependency Data Connector for external projects.

Lets ANY external Python project (analytics, backtester, ML trainer, Android API gateway,
MFE/MAE analyzer, or second dashboard) safely read from HyperFlow Desk SQLite databases
WITHOUT locking, modifying, or risking the live PAPER server.

All connections are opened strictly with SQLite URI `?mode=ro`.
Supports BOTH:
  - Unified layout: `hyperflow.sqlite3` + `brain_c_intel.sqlite3`
  - Split layout  : `hyperflow.sqlite3` (brains/trades/users/alerts)
                  + `market_data.sqlite3` (ticks/obs/snapshots)
                  + `observation_archive.sqlite3` (archived raw events)
                  + `brain_c_intel.sqlite3` (Brain_C raw L2/basis/funding)

Example:
    from core.data_connector import HyperFlowDataReader
    reader = HyperFlowDataReader("hyperflow-desk/data")
    print(reader.inventory())
    print(reader.get_b3_weights())
    print(reader.get_closed_bx_trades(wallet_id="B3", limit=50))
    print(reader.get_market_ticks("BTC", limit=200))
    reader.close()
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

_ALLOWED_READ_PREFIXES = ("select", "with", "pragma", "explain")


class HyperFlowDataReader:
    """Strictly read-only facade over HyperFlow Desk SQLite databases."""

    def __init__(self, data_dir: str | Path = "hyperflow-desk/data") -> None:
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.paths: dict[str, Path] = {
            "brains": self.data_dir / "hyperflow.sqlite3",
            "market": self.data_dir / "market_data.sqlite3",
            "obs_archive": self.data_dir / "observation_archive.sqlite3",
            "brain_c": self.data_dir / "brain_c_intel.sqlite3",
        }
        self._conns: dict[str, sqlite3.Connection] = {}

    def _conn(self, db_name: str) -> sqlite3.Connection | None:
        if db_name not in self.paths:
            raise ValueError(f"Unknown db_name '{db_name}'. Use one of: {sorted(self.paths)}")
        path = self.paths[db_name]
        if not path.exists():
            return None
        if db_name not in self._conns:
            c = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=15.0)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA query_only=ON")
            self._conns[db_name] = c
        return self._conns[db_name]

    def _has_table(self, db_name: str, table: str) -> bool:
        c = self._conn(db_name)
        if c is None:
            return False
        row = c.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table,),
        ).fetchone()
        return row is not None

    def _pick_db_for_table(self, table: str, preferred: tuple[str, ...]) -> str | None:
        for name in preferred:
            if self._has_table(name, table):
                return name
        return None

    def close(self) -> None:
        for c in list(self._conns.values()):
            try:
                c.close()
            except Exception:
                pass
        self._conns.clear()

    def __enter__(self) -> "HyperFlowDataReader":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    # ==== Discovery & safe custom SQL ====

    def inventory(self) -> dict[str, Any]:
        """Return existing DB files, sizes in MB, and all user table names."""
        out: dict[str, Any] = {}
        for name, path in self.paths.items():
            if not path.exists():
                out[name] = {"exists": False, "path": str(path)}
                continue
            c = self._conn(name)
            tables = (
                [
                    str(r[0])
                    for r in c.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
                    ).fetchall()
                ]
                if c is not None
                else []
            )
            out[name] = {
                "exists": True,
                "path": str(path),
                "size_mb": round(path.stat().st_size / (1024 * 1024), 2),
                "tables": tables,
            }
        return out

    def query_readonly(self, db_name: str, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> list[dict[str, Any]]:
        """Execute a strictly read-only SELECT/WITH/PRAGMA query against one DB."""
        stripped = str(sql or "").strip()
        if not stripped:
            raise ValueError("Empty SQL query")
        first = stripped.split(None, 1)[0].lower()
        if first not in _ALLOWED_READ_PREFIXES:
            raise PermissionError(f"Only read-only queries are allowed ({_ALLOWED_READ_PREFIXES}); got '{first}'")
        if ";" in stripped.rstrip(";"):
            raise PermissionError("Multiple SQL statements are not allowed")
        c = self._conn(db_name)
        if c is None:
            return []
        return [dict(r) for r in c.execute(stripped, tuple(params)).fetchall()]

    # ==== Brains, Weights & Trades (from `brains` DB) ====

    def get_b3_weights(self) -> list[dict[str, Any]]:
        if not self._has_table("brains", "b3_pattern_weights"):
            return []
        return self.query_readonly("brains", "SELECT * FROM b3_pattern_weights ORDER BY pattern_id")

    def get_b3_weight_log(self, limit: int = 100) -> list[dict[str, Any]]:
        if not self._has_table("brains", "b3_weight_log"):
            return []
        return self.query_readonly(
            "brains",
            "SELECT * FROM b3_weight_log ORDER BY id DESC LIMIT ?",
            (max(1, int(limit)),),
        )

    def get_b4_recommendations(self, limit: int = 100) -> list[dict[str, Any]]:
        if not self._has_table("brains", "b4_recommendations"):
            return []
        return self.query_readonly(
            "brains",
            "SELECT * FROM b4_recommendations ORDER BY id DESC LIMIT ?",
            (max(1, int(limit)),),
        )

    def get_closed_bx_trades(
        self,
        *,
        wallet_id: str | None = None,
        symbol: str | None = None,
        start_ts: float | None = None,
        end_ts: float | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        if not self._has_table("brains", "bx_trades"):
            return []
        clauses = ["status='CLOSED'"]
        params: list[Any] = []
        if wallet_id:
            clauses.append("UPPER(wallet_id)=?")
            params.append(wallet_id.upper())
        if symbol:
            clauses.append("UPPER(symbol)=?")
            params.append(symbol.upper())
        if start_ts is not None:
            clauses.append("COALESCE(exit_ts, entry_ts, 0) >= ?")
            params.append(float(start_ts))
        if end_ts is not None:
            clauses.append("COALESCE(exit_ts, entry_ts, 0) <= ?")
            params.append(float(end_ts))
        params.append(max(1, int(limit)))
        sql = f"SELECT * FROM bx_trades WHERE {' AND '.join(clauses)} ORDER BY COALESCE(exit_ts, entry_ts, 0) DESC LIMIT ?"
        return self.query_readonly("brains", sql, params)

    def get_training_samples(self, *, symbol: str | None = None, limit: int = 1000) -> list[dict[str, Any]]:
        if not self._has_table("brains", "training_samples"):
            return []
        if symbol:
            return self.query_readonly(
                "brains",
                "SELECT * FROM training_samples WHERE UPPER(symbol)=? ORDER BY ts DESC LIMIT ?",
                (symbol.upper(), max(1, int(limit))),
            )
        return self.query_readonly(
            "brains",
            "SELECT * FROM training_samples ORDER BY ts DESC LIMIT ?",
            (max(1, int(limit)),),
        )

    def get_whs_patterns(self) -> list[dict[str, Any]]:
        if not self._has_table("brains", "whs_patterns"):
            return []
        return self.query_readonly("brains", "SELECT * FROM whs_patterns ORDER BY pattern_id")

    def get_whs_outcomes(self, pattern_id: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        if not self._has_table("brains", "whs_outcomes"):
            return []
        if pattern_id:
            return self.query_readonly(
                "brains",
                "SELECT * FROM whs_outcomes WHERE pattern_id=? ORDER BY outcome_ts DESC LIMIT ?",
                (pattern_id, max(1, int(limit))),
            )
        return self.query_readonly(
            "brains",
            "SELECT * FROM whs_outcomes ORDER BY outcome_ts DESC LIMIT ?",
            (max(1, int(limit)),),
        )

    def get_whs_versions(self, pattern_id: str | None = None) -> list[dict[str, Any]]:
        if not self._has_table("brains", "whs_model_versions"):
            return []
        if pattern_id:
            return self.query_readonly(
                "brains",
                "SELECT * FROM whs_model_versions WHERE pattern_id=? ORDER BY version_num DESC",
                (pattern_id,),
            )
        return self.query_readonly("brains", "SELECT * FROM whs_model_versions ORDER BY pattern_id, version_num DESC")

    def get_regime_vault_profiles(self) -> list[dict[str, Any]]:
        if not self._has_table("brains", "regime_weight_profiles"):
            return []
        return self.query_readonly("brains", "SELECT * FROM regime_weight_profiles ORDER BY scope, regime_key")

    def get_settings(self, keys: list[str] | None = None) -> dict[str, Any]:
        if not self._has_table("brains", "settings"):
            return {}
        if keys:
            ph = ",".join("?" for _ in keys)
            rows = self.query_readonly("brains", f"SELECT key, value_json FROM settings WHERE key IN ({ph})", keys)
        else:
            rows = self.query_readonly("brains", "SELECT key, value_json FROM settings")
        out: dict[str, Any] = {}
        for r in rows:
            try:
                out[str(r["key"])] = json.loads(r["value_json"]) if r.get("value_json") is not None else None
            except Exception:
                out[str(r["key"])] = r.get("value_json")
        return out

    # ==== Raw Exchange Market Data (prefers split `market_data.sqlite3`, falls back to `brains`) ====

    def get_market_ticks(
        self,
        symbol: str,
        *,
        start_ts: float | None = None,
        end_ts: float | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        db_name = self._pick_db_for_table("market_ticks", ("market", "brains"))
        if db_name is None:
            return []
        clauses = ["UPPER(symbol)=?"]
        params: list[Any] = [symbol.upper()]
        if start_ts is not None:
            clauses.append("ts >= ?")
            params.append(float(start_ts))
        if end_ts is not None:
            clauses.append("ts <= ?")
            params.append(float(end_ts))
        params.append(max(1, int(limit)))
        return self.query_readonly(
            db_name,
            f"SELECT * FROM market_ticks WHERE {' AND '.join(clauses)} ORDER BY ts DESC LIMIT ?",
            params,
        )

    def get_observation_events(
        self,
        *,
        source: str = "auto",
        start_ts: float | None = None,
        end_ts: float | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        """Read observation_events from `market`, `obs_archive`, or `brains` (read-only)."""
        order = (
            (source,) if source in ("market", "obs_archive", "brains") else ("market", "obs_archive", "brains")
        )
        db_name = self._pick_db_for_table("observation_events", order)
        if db_name is None:
            return []
        clauses: list[str] = []
        params: list[Any] = []
        if start_ts is not None:
            clauses.append("ts >= ?")
            params.append(float(start_ts))
        if end_ts is not None:
            clauses.append("ts <= ?")
            params.append(float(end_ts))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit)))
        return self.query_readonly(db_name, f"SELECT * FROM observation_events {where} ORDER BY ts DESC LIMIT ?", params)

    def get_brain_c_cycles(
        self,
        symbol: str | None = None,
        *,
        start_ts: float | None = None,
        end_ts: float | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        if not self._has_table("brain_c", "brain_c_cycles"):
            return []
        clauses: list[str] = []
        params: list[Any] = []
        if symbol:
            clauses.append("UPPER(symbol)=?")
            params.append(symbol.upper())
        if start_ts is not None:
            clauses.append("ts >= ?")
            params.append(float(start_ts))
        if end_ts is not None:
            clauses.append("ts <= ?")
            params.append(float(end_ts))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit)))
        return self.query_readonly("brain_c", f"SELECT * FROM brain_c_cycles {where} ORDER BY ts DESC LIMIT ?", params)
