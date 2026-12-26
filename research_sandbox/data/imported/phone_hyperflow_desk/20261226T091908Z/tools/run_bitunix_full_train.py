"""پیش‌آموزش کامل از صفر (NO warm-start) روی دادهٔ Bitunix — تفکیک سخت train / validation / test.

ویژگی‌ها:
- هیچ وزنی را روی دیتابیس زنده اعمال نمی‌کند (applied_to_live: false).
- برای هر نماد، دیتابیس موقت کاملاً خالی می‌سازد (شروع صفر مطلق).
- تقسیم زمانی صادقانه: ۶۰٪ train (یادگیری فعال) · ۲۰٪ validation (یخ‌زده) · ۲۰٪ test (یخ‌زده).
- تطبیق کامل تعداد معاملات با SQLite (بدون سقف ۵۰۰تایی API وب).
- تفکیک دقیق اصطکاک بر اساس نوع خروج (بازاری ۰.۲۰٪ در برابر TP لیمیت با کارمزد ۰.۰۸٪) + بازده خام mid→mid.
- بررسی یکپارچگی OHLC و شکاف زمانی هر نماد.

استفاده در Termux:
    python3 -u tools/run_bitunix_full_train.py --ingest-eth-gap
    python3 -u tools/run_bitunix_full_train.py --db data/history/history.sqlite3 --symbols BTC,ETH --source bitunix
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

DESK_DIR = Path(__file__).resolve().parent.parent
if str(DESK_DIR) not in sys.path:
    sys.path.insert(0, str(DESK_DIR))

from core.brain3_independent import B3_PATTERNS, Brain3Independent  # noqa: E402
from core.bx_portfolio import BitunixPortfolio  # noqa: E402
from core.db import Database  # noqa: E402
from core.hist_data import DEFAULT_DB, HistoryStore, import_files  # noqa: E402
from core.hist_replay import _disposable_speed, _read_all_bx_trades  # noqa: E402


def split_tvt(start_ts: float, end_ts: float, train_frac: float = 0.60, val_frac: float = 0.20) -> list[tuple[float, float, str]]:
    """تقسیم زمانی پیوسته (ضد نگاه به آینده): train → validation → test."""
    span = end_ts - start_ts
    t1 = start_ts + span * train_frac
    t2 = start_ts + span * (train_frac + val_frac)
    return [(start_ts, t1, "train"), (t1, t2, "validation"), (t2, end_ts + 1.0, "test")]


def phase_of(splits: list[tuple[float, float, str]], ts: float) -> str:
    for a, b, name in splits:
        if a <= ts < b:
            return name
    return splits[-1][2]


def check_candles(candles: list[dict[str, Any]]) -> dict[str, Any]:
    if not candles:
        return {"n": 0}
    tss = [int(round(float(c["ts"]))) for c in candles]
    expected = (tss[-1] - tss[0]) // 60 + 1 if tss[-1] >= tss[0] else 0
    missing = max(0, expected - len(set(tss)))
    bad_high = sum(1 for c in candles if float(c["high"]) < max(float(c["open"]), float(c["close"])) - 1e-9)
    bad_low = sum(1 for c in candles if float(c["low"]) > min(float(c["open"]), float(c["close"])) + 1e-9)
    bad_hl = sum(1 for c in candles if float(c["high"]) < float(c["low"]) - 1e-9)
    zeros = sum(1 for c in candles if float(c["close"]) <= 0 or float(c["open"]) <= 0)
    return {
        "n": len(candles),
        "unique_ts": len(set(tss)),
        "expected_1m_slots": expected,
        "missing_1m_slots": missing,
        "coverage_pct": round(100.0 * len(set(tss)) / expected, 3) if expected else None,
        "first_utc": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(tss[0])),
        "last_utc": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(tss[-1])),
        "low": min(float(c["low"]) for c in candles),
        "high": max(float(c["high"]) for c in candles),
        "ohlc_bad_high_vs_oc": bad_high,
        "ohlc_bad_low_vs_oc": bad_low,
        "ohlc_bad_high_lt_low": bad_hl,
        "zero_or_neg_prices": zeros,
    }


def _stats(rows: list[dict[str, Any]], px_map: dict[int, float]) -> dict[str, Any]:
    n = len(rows)
    if not n:
        return {"n": 0, "wins": 0, "losses": 0, "win_rate_pct": None, "gross_pnl": 0.0,
                "fee": 0.0, "net_pnl": 0.0, "profit_factor": None, "raw_mid_avg_pct": None, "raw_mid_wr_pct": None}
    wins = sum(1 for t in rows if t.get("outcome") == "WIN")
    losses = sum(1 for t in rows if t.get("outcome") == "LOSS")
    gross = sum(float(t.get("gross_pnl") or 0.0) for t in rows)
    fee = sum(float(t.get("fee") or 0.0) for t in rows)
    net = sum(float(t.get("net_pnl") or 0.0) for t in rows)
    gw = sum(float(t.get("net_pnl") or 0.0) for t in rows if float(t.get("net_pnl") or 0.0) > 0)
    gl = abs(sum(float(t.get("net_pnl") or 0.0) for t in rows if float(t.get("net_pnl") or 0.0) < 0))
    raws = []
    for t in rows:
        p0 = px_map.get(int(round(float(t.get("entry_ts") or 0))))
        p1 = px_map.get(int(round(float(t.get("exit_ts") or 0))))
        if p0 and p1 and p0 > 0:
            mult = 1.0 if str(t.get("side") or "").upper() == "LONG" else -1.0
            raws.append((p1 - p0) / p0 * 100.0 * mult)
    return {
        "n": n, "wins": wins, "losses": losses,
        "win_rate_pct": round(100.0 * wins / n, 2),
        "gross_pnl": round(gross, 4),
        "fee": round(fee, 4),
        "net_pnl": round(net, 4),
        "profit_factor": round(gw / gl, 3) if gl > 0 else None,
        "raw_mid_avg_pct": round(statistics.mean(raws), 4) if raws else None,
        "raw_mid_wr_pct": round(100.0 * sum(1 for r in raws if r > 0) / len(raws), 2) if raws else None,
    }


def run_symbol_tvt(candles: list[dict[str, Any]], symbol: str, fire_gap_sec: float = 900.0) -> dict[str, Any]:
    t0 = time.time()
    integrity = check_candles(candles)
    start_ts = float(candles[0]["ts"])
    end_ts = float(candles[-1]["ts"])
    splits = split_tvt(start_ts, end_ts, 0.60, 0.20)
    px_map = {int(round(float(c["ts"]))): float(c["close"]) for c in candles}

    with tempfile.TemporaryDirectory(prefix=f"tvt-{symbol}-") as tmp:
        db = Database(Path(tmp) / "fresh.sqlite3")
        _disposable_speed(db)
        try:
            now = [start_ts]
            bx = BitunixPortfolio(db, now_fn=lambda: now[0])
            b3i = Brain3Independent(db, bx, now_fn=lambda: now[0], cooldown_sec=max(60.0, fire_gap_sec))
            phase_box = {"name": "train"}
            snapshots: list[dict[str, Any]] = []

            def on_closed(trade: dict[str, Any]) -> None:
                # یادگیری فقط در پنجرهٔ train فعال است — validation و test کاملاً یخ‌زده‌اند
                if phase_box["name"] != "train":
                    return
                b3i.learn_from_trade(trade)

            bx.on_wallet_trade_closed = on_closed

            fired = 0
            prev_phase = "train"
            step = max(1, len(candles) // 10)
            for idx, row in enumerate(candles):
                if idx > 0 and idx % step == 0:
                    print(f"  … {symbol}: {idx}/{len(candles)} ({time.time() - t0:.0f}s)", flush=True)
                ts = float(row["ts"])
                close = float(row["close"])
                now[0] = ts
                cur_phase = phase_of(splits, ts)
                if cur_phase != prev_phase:
                    snapshots.append({
                        "transition": f"{prev_phase}->{cur_phase}",
                        "ts_utc": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(ts)),
                        "weights": {pid: (db.b3_get_pattern_weight(pid) or {}).get("weight") for pid in B3_PATTERNS},
                    })
                    prev_phase = cur_phase
                phase_box["name"] = cur_phase
                bx.on_quote(symbol, close, ts, mark_price=close)
                sigs = b3i.on_bitunix_tick(
                    symbol, close, ts, mark_price=close, spread_pct=None,
                    source="hist_bitunix_1m", quality="OK",
                )
                fired += len(sigs)

            # بستن معامله‌های باز در انتهای داده با مهلت کافی
            now[0] = end_ts + 30 * 86_400.0
            bx.on_quote(symbol, float(candles[-1]["close"]), now[0], mark_price=float(candles[-1]["close"]))

            all_trades = _read_all_bx_trades(db)
            db_count = int(db._conn.execute("SELECT COUNT(*) FROM bx_trades").fetchone()[0])
            assert len(all_trades) == db_count, f"Reconciliation mismatch: {len(all_trades)} != {db_count}"
            b3_closed = [t for t in all_trades if t.get("status") == "CLOSED" and str(t.get("wallet_id") or "").upper() == "B3"]
            for t in b3_closed:
                t["split"] = phase_of(splits, float(t.get("entry_ts") or 0.0))

            pw = {pid: (db.b3_get_pattern_weight(pid) or {}) for pid in B3_PATTERNS}
            wlog_n = int(db._conn.execute("SELECT COUNT(*) FROM b3_weight_log").fetchone()[0])
        finally:
            db.close()

    by_split = {name: _stats([t for t in b3_closed if t["split"] == name], px_map) for _, _, name in splits}
    by_pat_split: dict[str, Any] = {}
    for pid in B3_PATTERNS:
        for _, _, name in splits:
            rows = [t for t in b3_closed if t.get("pattern_key") == pid and t["split"] == name]
            by_pat_split[f"{pid}|{name}"] = _stats(rows, px_map)

    by_exit: dict[str, Any] = {}
    for er in sorted({str(t.get("exit_reason") or "UNKNOWN") for t in b3_closed}):
        rows = [t for t in b3_closed if str(t.get("exit_reason") or "UNKNOWN") == er]
        st = _stats(rows, px_map)
        notional = 100.0  # bx_position_usdt=50 * bx_leverage=2
        st["fee_avg_pct"] = round((st["fee"] / st["n"]) / notional * 100.0, 4) if st["n"] else 0.0
        st["gross_avg_pct"] = round((st["gross_pnl"] / st["n"]) / notional * 100.0, 4) if st["n"] else 0.0
        st["net_avg_pct"] = round((st["net_pnl"] / st["n"]) / notional * 100.0, 4) if st["n"] else 0.0
        by_exit[er] = st

    return {
        "symbol": symbol,
        "integrity": integrity,
        "splits_utc": [
            {"name": name,
             "start_utc": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(a)),
             "end_utc": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(b))}
            for a, b, name in splits
        ],
        "fire_gap_sec": fire_gap_sec,
        "signals_fired": fired,
        "db_trade_count_reconciled": db_count,
        "b3_closed_total": len(b3_closed),
        "weight_log_count": wlog_n,
        "by_split": by_split,
        "by_pattern_split": by_pat_split,
        "by_exit_reason": by_exit,
        "weight_snapshots": snapshots,
        "learned_weights_raw": {
            pid: {
                "weight": w.get("weight"),
                "n_trades": w.get("n_trades"),
                "n_wins": w.get("n_wins"),
                "net_pnl": round(float(w.get("net_pnl") or 0.0), 4),
            }
            for pid, w in pw.items()
        },
        "elapsed_sec": round(time.time() - t0, 1),
    }


def write_outputs(results: dict[str, Any], out_json: Path, out_md: Path) -> None:
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "# گزارش آموزش از صفر مغز ۳ روی دادهٔ Bitunix (train / validation / test)",
        "",
        f"> تولید: {results['generated_at_utc']} · وضعیت: **{results['data_status']}** · شروع: صفر مطلق (NO warm-start)",
        f"> اعمال روی دیتابیس زنده: **خیر (`applied_to_live: false`)**",
        "",
    ]
    for key, d in results["datasets"].items():
        ig = d["integrity"]
        lines.append(f"## {key} — {ig['n']:,} کندل ({ig['first_utc']} → {ig['last_utc']} UTC)")
        lines.append(f"- پوشش: **{ig['coverage_pct']}%** (جامانده: {ig['missing_1m_slots']}) · صفر/منفی: {ig['zero_or_neg_prices']} · `h<l`: {ig['ohlc_bad_high_lt_low']} · تطبیق دیتابیس: `{d['db_trade_count_reconciled']}` ردیف")
        lines.append("")
        lines.append("| بازه | n | برد/باخت | WR% | `mid→mid` | سود ناخالص | کارمزد | خالص (USDT) | PF |")
        lines.append("|---|---:|---|---:|---:|---:|---:|---:|---:|")
        for sname in ("train", "validation", "test"):
            s = d["by_split"][sname]
            lines.append(
                f"| **{sname}** | {s['n']} | {s['wins']}/{s['losses']} | {s['win_rate_pct']}٪ | "
                f"{s['raw_mid_avg_pct']}% | {s['gross_pnl']} | {s['fee']} | **{s['net_pnl']}** | {s['profit_factor']} |"
            )
        lines.append("")
        lines.append("### تفکیک الگو × بازه")
        lines.append("| الگو × بازه | n | WR% | `mid→mid` | `mid→mid WR` | خالص (USDT) |")
        lines.append("|---|---:|---:|---:|---:|---:|")
        for pk, s in sorted(d["by_pattern_split"].items()):
            if s["n"] == 0:
                continue
            lines.append(f"| `{pk}` | {s['n']} | {s['win_rate_pct']}٪ | {s['raw_mid_avg_pct']}% | {s['raw_mid_wr_pct']}٪ | {s['net_pnl']} |")
        lines.append("")
        lines.append("### تفکیک نوع خروج (کل B3)")
        lines.append("| نوع خروج | n | `mid→mid` | کارمزد میانگین | خالص میانگین | خالص کل |")
        lines.append("|---|---:|---:|---:|---:|---:|")
        for er, s in sorted(d["by_exit_reason"].items()):
            lines.append(f"| `{er}` | {s['n']} | {s['raw_mid_avg_pct']}% | {s['fee_avg_pct']}% | {s['net_avg_pct']}% | {s['net_pnl']} |")
        lines.append("")
    out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="آموزش از صفر Bitunix با تقسیم train/validation/test")
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument("--symbols", default="BTC,ETH")
    parser.add_argument("--source", default="bitunix")
    parser.add_argument("--fire-gap", type=float, default=900.0)
    parser.add_argument("--ingest-file", default="")
    parser.add_argument("--ingest-symbol", default="ETH")
    parser.add_argument("--ingest-eth-gap", action="store_true",
                        help="جست‌وجو و ingest خودکار فایل bitunix_futures_ETHUSDT_1m_2026-11-11_to_2026-11-30.csv از Download")
    parser.add_argument("--out-json", default=str(DESK_DIR.parent / "analysis" / "bitunix-full-weights.json"))
    parser.add_argument("--out-md", default=str(DESK_DIR.parent / "analysis" / "bitunix-full-report.md"))
    parser.add_argument("--data-status", default="BITUNIX_FULL_FROM_SCRATCH")
    args = parser.parse_args(argv)

    store = HistoryStore(args.db)
    try:
        ingest_paths: list[Path] = []
        if args.ingest_file:
            ingest_paths.append(Path(args.ingest_file))
        if args.ingest_eth_gap:
            candidates = [
                Path.home() / "storage" / "downloads" / "bitunix_futures_ETHUSDT_1m_2026-11-11_to_2026-11-30.csv",
                Path("/sdcard/Download/bitunix_futures_ETHUSDT_1m_2026-11-11_to_2026-11-30.csv"),
            ]
            found = next((p for p in candidates if p.exists()), None)
            if found is None:
                print("⚠️ فایل gap در Download پیدا نشد — با --ingest-file مسیر دقیق را بدهید.")
                return 1
            ingest_paths.append(found)
        if ingest_paths:
            import_files(store, ingest_paths, args.source, symbol_hint=args.ingest_symbol)

        symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
        datasets: dict[str, Any] = {}
        for sym in symbols:
            candles = store.load(sym, args.source)
            if len(candles) < 500:
                print(f"⚠️ {sym} × {args.source}: فقط {len(candles)} کندل — رد شد.")
                continue
            print(f"▶ شروع آموزش از صفر {sym} × {args.source} ({len(candles):,} کندل) …", flush=True)
            res = run_symbol_tvt(candles, sym, fire_gap_sec=args.fire_gap)
            datasets[f"{sym}_{args.source}"] = res
            t_s = res["by_split"]["test"]
            v_s = res["by_split"]["validation"]
            print(f"✓ {sym} ({res['elapsed_sec']}s) | VAL: n={v_s['n']} net={v_s['net_pnl']} | TEST: n={t_s['n']} net={t_s['net_pnl']}", flush=True)

        payload = {
            "schema_version": "3.0-tvt",
            "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "data_status": args.data_status,
            "warm_start": False,
            "applied_to_live": False,
            "split_protocol": "chronological 60% train (learning ON) / 20% validation (frozen) / 20% test (frozen)",
            "datasets": datasets,
        }
        write_outputs(payload, Path(args.out_json), Path(args.out_md))
        print(f"✅ JSON ذخیره شد: {args.out_json}")
        print(f"✅ گزارش ذخیره شد: {args.out_md}")
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    sys.exit(main())
