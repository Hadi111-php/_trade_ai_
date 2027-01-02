"""Launch HyperFlow Desk in offline PAPER mode.

- Installs the socket guard before any app code runs (no outbound network).
- Forces PAPER mode, binds to 127.0.0.1, and uses package-local DB and audit files.
- Never points at the original HyperFlow or Shadow databases.

usage: python3 run_offline.py [--check]
  --check  import the app and print the resolved settings, then exit (no server).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

PKG = Path(__file__).resolve().parent
APP = PKG / "app"

# Defaults; an explicit environment value wins, except the ones that must hold.
_FORCED = {
    "HYPERFLOW_INSTANCE_MODE": "PAPER",
    "HYPERFLOW_HOST": "127.0.0.1",
}
_DEFAULTS = {
    "HYPERFLOW_DB": str(PKG / "data" / "hyperflow.sqlite3"),
    "HYPERFLOW_AUDIT": str(PKG / "data" / "logs" / "hyperflow.jsonl"),
    "PORT": "8080",
    "HYPERFLOW_OBSERVER_PORT": "8081",
}


def _prepare_env() -> None:
    for key, value in _FORCED.items():
        if os.environ.get(key) not in (None, "", value):
            raise SystemExit(f"REFUSED: {key} must be {value} in offline mode (got {os.environ[key]!r})")
        os.environ[key] = value
    for key, value in _DEFAULTS.items():
        os.environ.setdefault(key, value)
    # Live unlock flags must never be set in the offline package.
    for key in ("HYPERFLOW_LIVE_UNLOCKED", "HYPERFLOW_HL_LIVE_UNLOCKED"):
        if os.environ.get(key):
            raise SystemExit(f"REFUSED: {key} is set; offline package never enables live trading")
    Path(os.environ["HYPERFLOW_DB"]).parent.mkdir(parents=True, exist_ok=True)
    Path(os.environ["HYPERFLOW_AUDIT"]).parent.mkdir(parents=True, exist_ok=True)


def main(argv: list[str]) -> int:
    if not (APP / "core" / "server.py").exists():
        print(f"MISSING_APP: {APP}/core/server.py not found. Run install_offline.sh first.", file=sys.stderr)
        return 2
    _prepare_env()
    sys.path.insert(0, str(PKG))
    import offline_guard

    offline_guard.install()
    os.chdir(APP)
    sys.path.insert(0, str(APP))
    if "--check" in argv:
        from core import settings  # noqa: F401  (import check only)
        print("OFFLINE_CHECK_OK")
        print(f"mode={os.environ['HYPERFLOW_INSTANCE_MODE']} host={os.environ['HYPERFLOW_HOST']}")
        print(f"db={os.environ['HYPERFLOW_DB']}")
        print(f"guard_installed={offline_guard.is_installed()}")
        return 0
    from core import server

    server.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
