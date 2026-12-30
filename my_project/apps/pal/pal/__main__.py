"""PAL command line: ``python3 -m pal <command>``.

validate      check config, paths, and the schema of every enabled source (exit 2 if not ready)
capabilities  print the capability map for every enabled source
sample        print a few normalized events: --source bitunix --category trades --limit 3
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import config as pal_config
from .bus import SOURCE_CATEGORIES, RawMarketBus, SourceNotFound, UnavailableError, capability_report, open_readonly
from contextlib import closing


def _enabled_sources(cfg: dict[str, Any]) -> list[str]:
    return [name for name, body in cfg["data_sources"].items() if body.get("enabled")]


def _path_status(p: str) -> dict[str, Any]:
    path = Path(p)
    return {"path": p, "exists": path.exists()}


def _cmd_validate(cfg: dict[str, Any]) -> int:
    resolved = cfg["resolved_paths"]
    report: dict[str, Any] = {
        "config": "OK",
        "mode": cfg["project"]["mode"],
        "execution_enabled": False,
        "inputs": {k: _path_status(resolved[k]) for k in ("raw_market_db", "brains_db", "replay_price_db", "rebuild_status")},
        "outputs_created_on_demand": {k: resolved[k] for k in ("database", "logs", "events", "reports", "experiments", "archive")},
        "sources": {},
    }
    ready = True
    bus = RawMarketBus(resolved["raw_market_db"], max_receive_delay_ms=cfg["quality"]["max_receive_delay_ms"])
    for source in _enabled_sources(cfg):
        try:
            cap = bus.capabilities(source)
            statuses = {c: v.get("status") for c, v in cap["categories"].items()}
            bad = [c for c, s in statuses.items() if s in ("UNAVAILABLE", "SCHEMA_MISMATCH")]
            report["sources"][source] = {"status": "SCHEMA_MISMATCH" if bad else "OK", "categories": statuses}
            if bad:
                ready = False
        except SourceNotFound as exc:
            report["sources"][source] = {"status": "NOT_FOUND", "detail": str(exc)}
            ready = False
    report["ready"] = ready
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if ready else 2


def _cmd_capabilities(cfg: dict[str, Any]) -> int:
    bus = RawMarketBus(cfg["resolved_paths"]["raw_market_db"])
    out: dict[str, Any] = {}
    for source in _enabled_sources(cfg):
        try:
            out[source] = bus.capabilities(source)
        except SourceNotFound as exc:
            out[source] = {"status": "NOT_FOUND", "detail": str(exc)}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def _cmd_sample(cfg: dict[str, Any], args: argparse.Namespace) -> int:
    bus = RawMarketBus(cfg["resolved_paths"]["raw_market_db"],
                       max_receive_delay_ms=cfg["quality"]["max_receive_delay_ms"])
    try:
        for event in bus.iter_events(args.source, args.category, limit=args.limit):
            print(json.dumps(event, ensure_ascii=False, indent=2))
    except (SourceNotFound, UnavailableError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pal", description="PAL research lab (read-only, no execution)")
    parser.add_argument("--config", default=None, help="path to pal config (default: config/pal.json)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("validate")
    sub.add_parser("capabilities")
    sample = sub.add_parser("sample")
    sample.add_argument("--source", required=True, choices=sorted(SOURCE_CATEGORIES))
    sample.add_argument("--category", required=True, choices=["books", "trades", "quotes", "context", "gaps"])
    sample.add_argument("--limit", type=int, default=3)
    args = parser.parse_args(argv)
    try:
        cfg = pal_config.load(args.config)
    except pal_config.ConfigError as exc:
        print(json.dumps({"config": "INVALID", "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    if args.command == "validate":
        return _cmd_validate(cfg)
    if args.command == "capabilities":
        return _cmd_capabilities(cfg)
    return _cmd_sample(cfg, args)


if __name__ == "__main__":
    raise SystemExit(main())
