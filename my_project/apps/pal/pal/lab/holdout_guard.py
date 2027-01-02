"""Holdout accounting for Generation 2.

The closed holdout (the plan's `test` period) may be read ONCE per plan. This module:
  * records every consumption in a write-once ledger (tracked in git: docs/repro/holdout_ledger.json);
  * refuses a second consumption of the same holdout period under the same dataset hash;
  * provides a development-only guard that refuses any read of the holdout period.

Development work (algorithm corrections, parameter checks) must call `assert_dev_only`.
Nothing here reads data rows. No network.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

LEDGER_REL = "docs/repro/holdout_ledger.json"


class HoldoutError(RuntimeError):
    pass


def _key(plan: dict[str, Any]) -> str:
    # Keyed on the holdout PERIOD only. Re-reading the same period with a different dataset file,
    # plan id or parameter set is still a second look at the same holdout, so it is refused too.
    t = plan["periods"]["test"]
    return f"{t[0]}..{t[1]}"


def load_ledger(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"ledger_version": 1, "entries": []}
    return json.loads(path.read_text(encoding="utf-8"))


def assert_dev_only(purpose: str, requested_period: str) -> None:
    """Refuse any development-time access to the holdout period."""
    if requested_period.strip().lower() in ("test", "holdout"):
        raise HoldoutError(f"{purpose}: development work may not read the closed holdout '{requested_period}'")


def consume(plan: dict[str, Any], ledger_path: Path, *, run_id: str, authorized_by: str) -> dict[str, Any]:
    """Record one consumption of the plan's holdout. Raises if this holdout was already consumed."""
    ledger = load_ledger(ledger_path)
    key = _key(plan)
    for e in ledger["entries"]:
        if e["key"] == key:
            raise HoldoutError(f"holdout already consumed by {e['run_id']} on {e['consumed_on']}; "
                               "a second read needs a new preregistered plan and a new holdout period")
    entry = {"key": key, "plan_id": plan["plan_id"], "run_id": run_id, "authorized_by": authorized_by,
             "test_period": plan["periods"]["test"], "dataset_sha256": plan["dataset"]["file_sha256"],
             "consumed_on": "2026-12-30"}
    ledger["entries"].append(entry)
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    ledger_path.write_text(json.dumps(ledger, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return entry
