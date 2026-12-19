"""ingest: منبع واقعی → اعتبارسنجی → validated/ + quarantine/ + manifest.

- هیچ ردیفی بی‌صدا حذف نمی‌شود؛ هر ردیف رد شده با دلیل در quarantine ثبت می‌شود.
- هیچ کندلی ساخته، اصلاح یا پر نمی‌شود.
- provenance پیش‌فرض UNVERIFIED است. VERIFIED فقط با پرچم صریح --provenance VERIFIED
  و یادداشت منبع تأییدشده ثبت می‌شود.

اجرا (از ریشهٔ research_sandbox):
  python3 -m shared.ingest csv  --exchange bybit --symbol BTCUSDT --interval 1h \
      --input data/raw/bybit/github_mirror/BTCUSDT_LINEAR_1H_from_2021-12-02.csv \
      --fetched-at 2026-12-02T10:57:30Z --note "..."
  python3 -m shared.ingest json --exchange bitunix --symbol BTCUSDT --interval 1h \
      --input data/raw/bitunix/user_paste/btcusdt_futures_1h_user_paste.json --tag _user_paste
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
from collections import Counter
from typing import List, Optional

from . import candles as C
from .adapters import BybitAdapter, BitunixAdapter
from .config import load as load_config

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INTERVAL_MS = {"1h": 3_600_000, "4h": 14_400_000}


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _iso_to_ms(s: str) -> int:
    d = _dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    if d.tzinfo is None:
        raise ValueError(f"زمان باید UTC باشد (با Z یا offset): {s}")
    return int(d.timestamp() * 1000)


def _ms_to_iso(ms: int) -> str:
    return _dt.datetime.fromtimestamp(ms / 1000, tz=_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def run(kind: str, exchange: str, symbol: str, interval: str, input_path: str,
        fetched_at: Optional[str], tag: str = "", provenance: str = C.PROVENANCE_UNVERIFIED,
        note: str = "", start: Optional[str] = None, end: Optional[str] = None,
        now_ms: Optional[int] = None, out_root: str = ROOT) -> dict:
    cfg = load_config()
    if exchange not in cfg["exchanges"]:
        raise ValueError(f"صرافی غیرمجاز: {exchange}")
    if interval not in INTERVAL_MS or not cfg["timeframes"].get(interval, {}).get("enabled"):
        raise ValueError(f"تایم‌فریم فعال نیست: {interval}")
    if symbol not in cfg["assets"] or not cfg["assets"][symbol].get("enabled"):
        raise ValueError(f"دارایی فعال نیست: {symbol}")
    if provenance not in (C.PROVENANCE_UNVERIFIED, C.PROVENANCE_VERIFIED):
        raise ValueError("provenance فقط UNVERIFIED یا VERIFIED")

    interval_ms = INTERVAL_MS[interval]
    fetched_ms = _iso_to_ms(fetched_at) if fetched_at else None
    if fetched_ms is not None and now_ms is not None and fetched_ms > now_ms:
        raise ValueError("fetched-at در آینده است")

    if kind == "csv":
        rows = C.read_csv(input_path)
    elif kind == "json":
        import json as _json
        with open(input_path, encoding="utf-8") as f:
            payload = _json.load(f)
        if exchange == "bybit":
            rows = BybitAdapter.parse_klines(payload)
        elif exchange == "bitunix":
            rows = BitunixAdapter.parse_klines(payload)
        else:
            raise ValueError("json فقط برای bybit/bitunix")
    else:
        raise ValueError("kind باید csv یا json باشد")

    rows_raw = len(rows)
    if start:
        s_ms = _iso_to_ms(start)
        rows = [r for r in rows if r.ts >= s_ms]
    if end:
        e_ms = _iso_to_ms(end)
        rows = [r for r in rows if r.ts < e_ms]

    tol = float((cfg.get("validation") or {}).get("ohlc_tolerance_pct", 0.0))
    tolerated: list = []
    accepted, rejected = C.check_candles(rows, interval_ms, fetched_ms, ohlc_tol_pct=tol, tolerated=tolerated)
    gaps = C.find_gaps(accepted, interval_ms)

    base = os.path.join(out_root, "validated", exchange, symbol)
    qbase = os.path.join(out_root, "quarantine", exchange, symbol)
    os.makedirs(base, exist_ok=True)
    os.makedirs(qbase, exist_ok=True)
    stem = f"{interval}{tag}"
    csv_path = os.path.join(base, f"{stem}.csv")
    C.write_csv(csv_path, accepted)

    q_path = os.path.join(qbase, f"{stem}.rejected.jsonl")
    with open(q_path, "w", encoding="utf-8") as f:
        for r in rejected:
            f.write(json.dumps({**r, "ts_iso": _ms_to_iso(r["ts"]) if r.get("ts") else None,
                                "exchange": exchange, "symbol": symbol, "interval": interval},
                               ensure_ascii=False) + "\n")

    manifest = {
        "schema_version": 1,
        "exchange": exchange,
        "market": "futures",
        "role": cfg["exchanges"][exchange]["role"],
        "symbol": symbol,
        "interval": interval,
        "provenance": provenance,
        "provenance_note": note,
        "source_kind": kind,
        "source_file": os.path.relpath(input_path, out_root),
        "source_sha256": _sha256(input_path),
        "fetched_at": fetched_at,
        "requested_window": {"start": start, "end": end},
        "validated_file": os.path.relpath(csv_path, out_root),
        "validated_sha256": _sha256(csv_path) if accepted else None,
        "quarantine_file": os.path.relpath(q_path, out_root),
        "rows_source": rows_raw,
        "rows_accepted": len(accepted),
        "rows_rejected": len(rejected),
        "ohlc_tolerance_pct": tol,
        "rows_tolerated": len(tolerated),
        "tolerated_first_20": tolerated[:20],
        "rejected_reasons": dict(Counter(r["reason"] for r in rejected)),
        "first_ts": accepted[0].ts if accepted else None,
        "last_ts": accepted[-1].ts if accepted else None,
        "first_iso": _ms_to_iso(accepted[0].ts) if accepted else None,
        "last_iso": _ms_to_iso(accepted[-1].ts) if accepted else None,
        "gap_count": len(gaps),
        "gaps_first_20": [{"after": _ms_to_iso(a), "before": _ms_to_iso(b)} for a, b in gaps[:20]],
        "created_at": _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "live_trading": False,
    }
    man_path = os.path.join(base, f"{stem}.manifest.json")
    with open(man_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
        f.write("\n")
    manifest["manifest_file"] = os.path.relpath(man_path, out_root)
    return manifest


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="shared.ingest")
    sub = p.add_subparsers(dest="kind", required=True)
    for kind in ("csv", "json"):
        sp = sub.add_parser(kind)
        sp.add_argument("--exchange", required=True, choices=["bybit", "bitunix"])
        sp.add_argument("--symbol", required=True)
        sp.add_argument("--interval", required=True, choices=sorted(INTERVAL_MS))
        sp.add_argument("--input", required=True)
        sp.add_argument("--fetched-at", default=None, help="ISO UTC؛ بدونش هیچ کندلی بسته‌بودنش ثابت نمی‌شود")
        sp.add_argument("--tag", default="")
        sp.add_argument("--provenance", default=C.PROVENANCE_UNVERIFIED,
                        choices=[C.PROVENANCE_UNVERIFIED, C.PROVENANCE_VERIFIED])
        sp.add_argument("--note", default="")
        sp.add_argument("--start", default=None)
        sp.add_argument("--end", default=None)
    a = p.parse_args(argv)
    now = int(_dt.datetime.now(_dt.timezone.utc).timestamp() * 1000)
    m = run(a.kind, a.exchange, a.symbol, a.interval, a.input, a.fetched_at, a.tag,
            a.provenance, a.note, a.start, a.end, now_ms=now)
    summary = {k: m[k] for k in ("exchange", "symbol", "interval", "provenance", "rows_source",
                                 "rows_accepted", "rows_rejected", "rejected_reasons",
                                 "first_iso", "last_iso", "gap_count", "validated_file",
                                 "quarantine_file", "manifest_file")}
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
