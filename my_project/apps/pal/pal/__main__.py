"""PAL command line: ``python3 -m pal <command>``.

validate      check config, paths, and the schema of every enabled source (exit 2 if not ready)
capabilities  print the capability map for every enabled source
sample        print a few normalized events: --source bitunix --category trades --limit 3
ingest        copy raw rows into pal.db (idempotent; re-running adds nothing new)
db-status     row counts in pal.db
lab           algorithmic lab: registry, run, sweep, report, demo (synthetic only)
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import config as pal_config
from . import store
from .bus import SOURCE_CATEGORIES, RawMarketBus, SourceNotFound, UnavailableError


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


ALL_CATEGORIES = ["books", "trades", "quotes", "context", "gaps"]


def _pal_db(cfg: dict[str, Any]):
    rp = cfg["resolved_paths"]
    return store.connect(rp["database"], forbidden_paths=[rp["raw_market_db"], rp["brains_db"], rp["replay_price_db"]])


def _cmd_ingest(cfg: dict[str, Any], args: argparse.Namespace) -> int:
    bus = RawMarketBus(cfg["resolved_paths"]["raw_market_db"],
                       max_receive_delay_ms=cfg["quality"]["max_receive_delay_ms"])
    sources = [args.source] if args.source else _enabled_sources(cfg)
    categories = [args.category] if args.category else ALL_CATEGORIES
    run_id = store.new_run_id()
    command = f"ingest source={args.source or 'all-enabled'} category={args.category or 'all'} limit={args.limit}"
    results: dict[str, Any] = {}
    try:
        conn = _pal_db(cfg)
    except store.StoreError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    try:
        store.start_run(conn, run_id, command)
        for src in sources:
            for cat in categories:
                if cat not in SOURCE_CATEGORIES[src] + ("gaps",):
                    continue
                try:
                    results[f"{src}/{cat}"] = store.ingest(conn, bus, src, cat, run_id=run_id, limit=args.limit)
                except UnavailableError as exc:
                    results[f"{src}/{cat}"] = {"skipped": str(exc)}
        store.finish_run(conn, run_id, "OK", results)
        status = 0
    except SourceNotFound as exc:
        store.finish_run(conn, run_id, "FAILED", {"error": str(exc)})
        print(json.dumps({"run_id": run_id, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        status = 2
    except Exception as exc:  # any other failure: logged, then reported
        store.finish_run(conn, run_id, "FAILED", {"error": f"{type(exc).__name__}: {exc}"})
        print(json.dumps({"run_id": run_id, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False), file=sys.stderr)
        status = 2
    finally:
        conn.close()
    print(json.dumps({"run_id": run_id, "results": results}, ensure_ascii=False, indent=2))
    return status


def _cmd_db_status(cfg: dict[str, Any]) -> int:
    conn = _pal_db(cfg)
    try:
        print(json.dumps(store.status(conn), ensure_ascii=False, indent=2))
    finally:
        conn.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pal", description="PAL research lab (read-only, no execution)")
    parser.add_argument("--config", default=None, help="path to pal config (default: config/pal.json)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("validate")
    sub.add_parser("capabilities")
    ing = sub.add_parser("ingest", help="copy raw rows into pal.db (idempotent, read-only on sources)")
    ing.add_argument("--source", choices=sorted(SOURCE_CATEGORIES), default=None)
    ing.add_argument("--category", choices=ALL_CATEGORIES, default=None)
    ing.add_argument("--limit", type=int, default=None)
    sub.add_parser("db-status", help="row counts in pal.db")
    sample = sub.add_parser("sample")
    sample.add_argument("--source", required=True, choices=sorted(SOURCE_CATEGORIES))
    sample.add_argument("--category", required=True, choices=["books", "trades", "quotes", "context", "gaps"])
    sample.add_argument("--limit", type=int, default=3)
    lab_p = sub.add_parser("lab", help="algorithmic lab (synthetic fixtures only)")
    lab_p.add_argument("lab_args", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    try:
        cfg = pal_config.load(args.config)
    except pal_config.ConfigError as exc:
        print(json.dumps({"config": "INVALID", "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    if args.command == "lab":
        from .lab import cli as lab_cli
        return lab_cli.main(cfg, args.lab_args)
    if args.command == "validate":
        return _cmd_validate(cfg)
    if args.command == "capabilities":
        return _cmd_capabilities(cfg)
    if args.command == "ingest":
        return _cmd_ingest(cfg, args)
    if args.command == "db-status":
        return _cmd_db_status(cfg)
    return _cmd_sample(cfg, args)


if __name__ == "__main__":
    raise SystemExit(main())
