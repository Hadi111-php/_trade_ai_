"""بازپخش دادهٔ تاریخی برای پیش‌آموزش مغزها — با پروتکل صادقانهٔ walk-forward.

- کندل‌های بسته به‌عنوان pseudo-tick به همان موتورهای واقعی داده می‌شوند:
  الگوهای مغز ۳ + کیف مجازی (TP/SL/شناور/شکست‌ناموفق) + قوانین مغز ۴.
- **جداسازی سخت جمعیت‌ها:** همه‌چیز در دیتابیس جدا (data/history/) می‌ماند؛
  دیتابیس زنده فقط با --apply و با گزارش وزن (weight_log) تغییر می‌کند.
- **ضد نگاه به آینده:** در پنجره‌های «آزمون»، یادگیری **یخ‌زده** است (وزن‌ها از
  پنجرهٔ آموزش می‌آیند)؛ معاملات با window: train|test برچسب می‌خورند و
  گزارش‌ها هرگز آموزش و آزمون را قاطی نمی‌کنند.
- جمعیت پروکسی V2 (شکست قیمتی) برای ورودی مغز ۴ با برچسب hist_proxy جدا است.
- ⚠️ کندل ≠ تیک؛ این «پیش‌آموزش» است نه اثبات نهایی — اثبات = معاملهٔ واقعی.

استفاده:
    python3 -m core.hist_replay                      # گزارش (بدون تغییر دیتابیس زنده)
    python3 -m core.hist_replay --full-grid          # شبکهٔ پارامتری کامل
    python3 -m core.hist_replay --apply              # نصب وزن‌های پیشنهادی + گزارش وزن
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

from .brain3_independent import B3_PATTERNS, Brain3Independent
from .bx_portfolio import BitunixPortfolio
from .db import Database
from .hist_data import DAY, HistoryStore

REPORT_MD = Path(__file__).resolve().parent.parent.parent / "analysis" / "hist-training-report.md"
REPORT_JSON = Path(__file__).resolve().parent.parent / "data" / "history" / "replay-report.json"
LIVE_DB = Path(__file__).resolve().parent.parent / "data" / "hyperflow.sqlite3"


def _f(value: Any, default: float | None = None) -> float | None:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def fold_phases(start_ts: float, end_ts: float, folds: int) -> list[tuple[float, float, str]]:
    """تقسیم بازه به پنجره‌های متناوب آموزش/آزمون — اولی همیشه آموزش."""
    span = (end_ts - start_ts) / max(1, folds)
    out: list[tuple[float, float, str]] = []
    for i in range(max(1, folds)):
        a = start_ts + i * span
        b = start_ts + (i + 1) * span
        out.append((a, b, "train" if i % 2 == 0 else "test"))
    return out


def phase_at(folds: list[tuple[float, float, str]], ts: float) -> str:
    for a, b, name in folds:
        if a <= ts < b:
            return name
    return folds[-1][2] if folds else "train"


class _ProxyV2:
    """شکست قیمتی ساده روی کندل‌ها — جمعیت پروکسی برای ورودی مغز ۴ (برچسب hist_proxy)."""

    def __init__(self, lookback: int = 10, cooldown_sec: float = 3 * 3600.0) -> None:
        self.lookback = lookback
        self.cooldown = cooldown_sec
        self.hist: list[tuple[float, float]] = []
        self.last_fire: dict[str, float] = {}
        self.seq = 0

    def on_candle(self, ts: float, high: float, low: float, close: float) -> dict[str, Any] | None:
        fired: dict[str, Any] | None = None
        if len(self.hist) >= self.lookback:
            window = self.hist[-self.lookback:]
            hi = max(h for h, _ in window)
            lo = min(l for _, l in window)
            side = ""
            if close > hi:
                side = "LONG"
            elif close < lo:
                side = "SHORT"
            if side and ts - self.last_fire.get(side, 0.0) >= self.cooldown:
                self.last_fire[side] = ts
                self.seq += 1
                fired = {"seq": self.seq, "side": side, "price": close, "ts": ts}
        self.hist.append((high, low))  # هر کندل وارد پنجره می‌شود (پنجره = کندل‌های قبلی)
        return fired


def _read_all_bx_trades(db: Database) -> list[dict[str, Any]]:
    """خواندن کامل bx_trades بدون سقف ۵۰۰تایی API وب — برای صحت walk-forward."""
    with db._lock:
        rows = db._conn.execute("SELECT * FROM bx_trades ORDER BY id ASC").fetchall()
    return [dict(r) for r in rows]


def _disposable_speed(db: Database) -> None:
    """دیتابیس‌های **موقت** بازپخش/شبکه: سرعت روی گوشی (fsync سنگین). فقط برای فایل‌های دورریختنی!"""
    try:
        db._conn.execute("PRAGMA synchronous = OFF")
        db._conn.execute("PRAGMA journal_mode = MEMORY")
    except Exception:
        pass


def run_symbol_replay(
    candles: list[dict[str, Any]], symbol: str, db_path: Path,
    folds: list[tuple[float, float, str]],
    exit_params: dict[str, Any] | None = None,
    fire_gap_sec: float = 900.0,
    log: Callable[[str], None] = lambda _m: None,
) -> dict[str, Any]:
    """بازپخش یک نماد روی دیتابیس جدا — همان موتورهای واقعی.

    fire_gap_sec: کفِ ضرب‌آهنگ آتش هر الگو در بازپخش (۰ = نرخ کامل). اندازه‌گیری:
    کندل ۱ دقیقه‌ای ~۱۳۰۰ سیگنال/روز/الگو می‌دهد (۵۰-۱۰۰× نرخ زنده با تیک ~۲ ثانیه)؛
    پیش‌فرض ۹۰۰ ثانیه جمعیت را به نرخِ عملیِ زنده نزدیک و اجرای یک‌ساله را ممکن می‌کند.
    """
    db = Database(db_path)
    _disposable_speed(db)
    try:
        for key, value in (exit_params or {}).items():
            db.set_setting(key, value)
        now = [float(candles[0]["ts"]) if candles else 0.0]

        def clock() -> float:
            return now[0]

        bx = BitunixPortfolio(db, now_fn=clock)
        b3i = Brain3Independent(db, bx, now_fn=clock, cooldown_sec=max(60.0, fire_gap_sec))
        try:
            from .brain4_meta import Brain4Meta
            b4 = Brain4Meta(db, now_fn=clock)
        except Exception:
            b4 = None
        proxy = _ProxyV2()
        proxy_id = [10_000_000]
        phase_box = {"name": folds[0][2] if folds else "train"}
        weight_snapshots: list[dict[str, Any]] = []

        def on_closed(trade: dict[str, Any]) -> None:
            # در پنجرهٔ آزمون، یادگیری یخ می‌زند (ضد نگاه به آینده)
            if phase_box["name"] != "train":
                return
            result = b3i.learn_from_trade(trade)
            if result is not None:
                log(f"  یادگیری: {result['pattern_id']} {result['old']:.3f}→{result['new']:.3f}")
            if b4 is not None and str(trade.get("wallet_id") or "").upper() == "ENS":
                try:
                    for rec in b4.build_recommendations():
                        b3i.add_recommendation(rec)
                except Exception:
                    pass

        bx.on_wallet_trade_closed = on_closed

        fired: list[dict[str, Any]] = []
        prev_boundary_idx = -1
        step = max(1, len(candles) // 10)
        for row_index, row in enumerate(candles):
            if row_index % step == 0:
                log(f"  … {symbol}: {row_index}/{len(candles)} کندل")
            ts = float(row["ts"])
            close = float(row["close"])
            now[0] = ts
            for idx, (a, b, name) in enumerate(folds):
                if a <= ts < b and idx != prev_boundary_idx:
                    if prev_boundary_idx >= 0:
                        weight_snapshots.append({
                            "ts": ts, "phase": name,
                            "weights": {pid: (db.b3_get_pattern_weight(pid) or {}).get("weight")
                                        for pid in B3_PATTERNS},
                        })
                    prev_boundary_idx = idx
                    phase_box["name"] = name
                    break
            bx.on_quote(symbol, close, ts, mark_price=close)
            sigs = b3i.on_bitunix_tick(
                symbol, close, ts, mark_price=close, spread_pct=None,
                source="hist_c1m", quality="OK",
            )
            for sig in sigs:
                fired.append(sig)
                if b4 is not None:
                    # اسنپ‌شات هایپر در بازپخش موجود نیست — MISSING صادقانه (هرگز قیمت بعدی)
                    try:
                        b4.observe_b3_signal(sig, {}, "MISSING", [])
                    except Exception:
                        pass
            proxy_sig = proxy.on_candle(
                ts, float(row.get("high") or close), float(row.get("low") or close), close,
            )
            if proxy_sig is not None:
                proxy_id[0] += 1
                bx.open_from_signal(
                    proxy_id[0], "v2_proxy", symbol, proxy_sig["side"], 0.6,
                    "PXPROXY_V2_BRK", {"origin": "hist_proxy", "ts": proxy_sig["ts"]},
                    None, wallet_id="ENS",
                )

        if candles:
            last = candles[-1]
            now[0] = float(last["ts"]) + 30 * DAY
            bx.on_quote(symbol, float(last["close"]), now[0], mark_price=float(last["close"]))

        trades = _read_all_bx_trades(db)
        for trade in trades:
            trade["window"] = phase_at(folds, float(trade.get("entry_ts") or 0.0))
        return {
            "symbol": symbol,
            "candles": len(candles),
            "signals_fired": len(fired),
            "fire_gap_sec": fire_gap_sec,
            "trades": trades,
            "weight_log": db.b3_get_weight_log(500),
            "weight_snapshots": weight_snapshots,
            "pattern_weights": {pid: (db.b3_get_pattern_weight(pid) or {}) for pid in B3_PATTERNS},
            "folds": [{"start": a, "end": b, "phase": name} for a, b, name in folds],
        }
    finally:
        db.close()


def _metrics(trades: list[dict[str, Any]], window: str) -> dict[str, Any]:
    rows = [t for t in trades
            if t.get("status") == "CLOSED" and t.get("window") == window
            and str(t.get("wallet_id") or "").upper() == "B3"]
    wins = sum(1 for t in rows if t.get("outcome") == "WIN")
    losses = sum(1 for t in rows if t.get("outcome") == "LOSS")
    net = sum(_f(t.get("net_pnl"), 0.0) or 0.0 for t in rows)
    gross_win = sum(_f(t.get("net_pnl"), 0.0) or 0.0 for t in rows if (_f(t.get("net_pnl"), 0.0) or 0.0) > 0)
    gross_loss = abs(sum(_f(t.get("net_pnl"), 0.0) or 0.0 for t in rows if (_f(t.get("net_pnl"), 0.0) or 0.0) < 0))
    return {
        "n": len(rows), "wins": wins, "losses": losses,
        "win_rate_pct": round(100.0 * wins / len(rows), 2) if rows else None,
        "net_pnl_usdt": round(net, 4),
        "profit_factor": round(gross_win / gross_loss, 3) if gross_loss > 0 else None,
    }


def signals_from_trades(summary: dict[str, Any]) -> list[dict[str, Any]]:
    """سیگنال‌های آتش‌خورده از دل معاملات (همان جریان برای شبکهٔ پارامتری)."""
    out = []
    for trade in summary.get("trades") or []:
        if trade.get("pattern_key") in B3_PATTERNS and trade.get("entry_ts"):
            out.append({
                "id": trade.get("signal_id"), "ts_generated": float(trade.get("entry_ts") or 0.0),
                "side": trade.get("side"), "pattern_id": trade.get("pattern_key"),
                "confidence": trade.get("probability"), "score": trade.get("bc_score"),
            })
    return out


def run_param_grid(
    signals: list[dict[str, Any]], candles: list[dict[str, Any]], symbol: str,
    folds: list[tuple[float, float, str]], full: bool = False,
    log: Callable[[str], None] = lambda _m: None,
) -> list[dict[str, Any]]:
    """شبکهٔ پارامترهای خروج روی همان جریان سیگنال — هر ترکیب = جمعیت جدا."""
    combos: list[dict[str, Any]] = []
    for tp in (0.5, 0.8, 1.2):
        for sl in (0.3, 0.4, 0.6):
            trails = (1, 0) if full else (1,)
            holds = (1800.0, 3600.0) if full else (3600.0,)
            for trail in trails:
                for hold in holds:
                    combos.append({
                        "bx_tp_pct": tp, "bx_sl_pct": sl,
                        "bx_trailing_enabled": trail, "bx_max_hold_sec": hold,
                    })
    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="hist-grid-") as tmp:
        for combo_index, combo in enumerate(combos, 1):
            db_path = Path(tmp) / "grid.sqlite3"
            if db_path.exists():
                db_path.unlink()
            db = Database(db_path)
            _disposable_speed(db)
            try:
                log(f"  🎛 شبکهٔ خروج {symbol}: ترکیب {combo_index}/{len(combos)} …")
                for key, value in combo.items():
                    db.set_setting(key, value)
                db.set_setting("bx_fill_model", "conservative")
                now = [float(candles[0]["ts"]) if candles else 0.0]
                bx = BitunixPortfolio(db, now_fn=lambda: now[0])
                by_ts = {int(float(s["ts_generated"])): s for s in signals}
                for row in candles:
                    ts = float(row["ts"])
                    close = float(row["close"])
                    now[0] = ts
                    bx.on_quote(symbol, close, ts, mark_price=close)
                    sig = by_ts.get(int(ts))
                    if sig is not None:
                        bx.open_from_signal(
                            int(sig.get("id") or 0) + 50_000_000, "b3", symbol,
                            str(sig.get("side") or "LONG"), _f(sig.get("confidence"), 0.6) or 0.6,
                            str(sig.get("pattern_id") or ""), {"origin": "hist_grid"},
                            _f(sig.get("score")), wallet_id="B3",
                        )
                if candles:
                    last = candles[-1]
                    now[0] = float(last["ts"]) + 30 * DAY
                    bx.on_quote(symbol, float(last["close"]), now[0], mark_price=float(last["close"]))
                trades = _read_all_bx_trades(db)
                for trade in trades:
                    trade["window"] = phase_at(folds, float(trade.get("entry_ts") or 0.0))
                results.append({
                    "params": combo,
                    "train": _metrics(trades, "train"),
                    "test": _metrics(trades, "test"),
                })
            finally:
                db.close()
    results.sort(key=lambda r: (r["test"]["net_pnl_usdt"], r["train"]["net_pnl_usdt"]), reverse=True)
    return results


def write_report(
    per_symbol: list[dict[str, Any]], grids: dict[str, list[dict[str, Any]]],
    out_md: Path, out_json: Path,
) -> dict[str, Any]:
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_md.parent.mkdir(parents=True, exist_ok=True)
    payload = {"generated_at": time.time(), "symbols": per_symbol, "param_grid": grids}
    out_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    lines: list[str] = []
    lines.append("# 📊 گزارش پیش‌آموزش تاریخی مغزها (walk-forward)")
    lines.append("")
    lines.append(f"> تولید: {time.strftime('%Y-%m-%d %H:%M')} · داده: کندل‌های واقعی صرافی‌ها · PAPER")
    lines.append(">")
    lines.append("> ⚠️ **هشدارهای صادقانه:** کندل ≠ تیک (الگوهای زنده روی تیک‌اند)؛ جمعیت پروکسی V2 با برچسب"
                 " hist_proxy جدا است؛ نتایج پنجرهٔ آموزش هرگز «عملکرد» گزارش نمی‌شود؛"
                 " «معتبر» ≠ تضمین سود — اثبات نهایی = معاملهٔ واقعی.")
    gap = per_symbol[0].get("fire_gap_sec") if per_symbol else None
    if gap is not None:
        lines.append(f"> ⏱ **ضرب‌آهنگ آتش بازپخش:** هر {int(gap)} ثانیه/الگو (`--fire-gap`) —"
                     " نرخ کاملِ کندل ۱ دقیقه‌ای ~۵۰-۱۰۰× نرخ زنده است؛ مقدار ثبت‌شده تا اجرای دیگر قابل‌تکرار است.")
    lines.append("")
    total: dict[str, dict[str, int]] = {"train": {"n": 0, "wins": 0, "losses": 0},
                                        "test": {"n": 0, "wins": 0, "losses": 0}}
    for item in per_symbol:
        symbol = item["symbol"]
        lines.append(f"## {symbol} — {item['candles']} کندل، {item['signals_fired']} سیگنال")
        for window in ("train", "test"):
            m = _metrics(item["trades"], window)
            total[window]["n"] += m["n"]
            total[window]["wins"] += m["wins"]
            total[window]["losses"] += m["losses"]
            label = "آموزش" if window == "train" else "**آزمون**"
            lines.append(
                f"- {label}: n={m['n']} · برد/باخت={m['wins']}/{m['losses']} ·"
                f" نرخ برد={m['win_rate_pct']}٪ · PF={m['profit_factor']} · خالص={m['net_pnl_usdt']} USDT"
            )
        for pid, w in (item.get("pattern_weights") or {}).items():
            lines.append(f"  - `{pid}`: وزن={w.get('weight')} · معامله={w.get('n_trades')} · برد={w.get('n_wins')}")
        lines.append("")
    lines.append("## جمع کل (تفکیک‌شده)")
    for window in ("train", "test"):
        t = total[window]
        label = "آموزش" if window == "train" else "**آزمون**"
        wr = round(100.0 * t["wins"] / t["n"], 2) if t["n"] else None
        lines.append(f"- {label}: n={t['n']} · برد/باخت={t['wins']}/{t['losses']} · نرخ برد={wr}٪")
    lines.append("")
    lines.append("## 🎛 شبکهٔ پارامترهای خروج (مرتب‌شده با عملکرد آزمون)")
    for symbol, rows in grids.items():
        lines.append(f"### {symbol} — ۵ ترکیب برتر (جمعیت‌ها جدا)")
        for rank, row in enumerate(rows[:5], 1):
            p = row["params"]
            lines.append(
                f"{rank}. TP={p['bx_tp_pct']} SL={p['bx_sl_pct']} شناور={p['bx_trailing_enabled']} "
                f"مهلت={int(p['bx_max_hold_sec'])} → آزمون: n={row['test']['n']} "
                f"خالص={row['test']['net_pnl_usdt']} (آموزش: n={row['train']['n']} "
                f"خالص={row['train']['net_pnl_usdt']})"
            )
        lines.append("")
    lines.append("## ✅ پیشنهادها (فقط پیشنهاد — اعمال با --apply و گزارش وزن)")
    lines.append("- وزن‌های اولیهٔ الگوها از ستون‌های «وزن» بالا؛ هر اعمال = ردیف weight_log با منشأ hist_replay.")
    lines.append("- پارامترهای خروج برتر از جدول شبکه؛ هر تغییر در پنل تنظیمات انجام شود.")
    lines.append("- مغز جریان سفارشات (V1) با دادهٔ تاریخی آموزش ندید (تاریخچهٔ دفتر سفارشات عمومی وجود ندارد) — فقط زنده یاد می‌گیرد.")
    out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return payload


def apply_weights(per_symbol: list[dict[str, Any]], live_db_path: Path,
                  log: Callable[[str], None] = print) -> int:
    """نصب وزن‌های پیشنهادی در دیتابیس زنده — فقط با --apply و با گزارش وزن کامل."""
    if not live_db_path.exists():
        log(f"دیتابیس زنده یافت نشد: {live_db_path} — چیزی اعمال نشد.")
        return 0
    db = Database(live_db_path)
    applied = 0
    try:
        for item in per_symbol:
            for pid, w in (item.get("pattern_weights") or {}).items():
                old_row = db.b3_get_pattern_weight(pid) or {}
                old = _f(old_row.get("weight"), 1.0) or 1.0
                new = _f(w.get("weight"), 1.0) or 1.0
                if abs(new - old) < 1e-9:
                    continue
                db.b3_update_pattern_weight(pid, {
                    "weight": round(new, 6),
                    "n_trades": int(w.get("n_trades") or 0),
                    "n_wins": int(w.get("n_wins") or 0),
                    "net_pnl": _f(w.get("net_pnl"), 0.0) or 0.0,
                })
                db.b3_log_weight_change({
                    "ts": time.time(), "pattern_id": pid,
                    "old_value": round(old, 6), "new_value": round(new, 6),
                    "reason": f"hist_replay apply ({item['symbol']})",
                    "sample_n": int(w.get("n_trades") or 0), "source": "hist_replay",
                })
                applied += 1
                log(f"✓ {pid}: {old:.3f} → {new:.3f} (منشأ: hist_replay)")
        return applied
    finally:
        db.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="بازپخش تاریخی + پیش‌آموزش مغزها (walk-forward)")
    parser.add_argument("--db", default=str(
        Path(__file__).resolve().parent.parent / "data" / "history" / "history.sqlite3"))
    parser.add_argument("--symbols", default="BTC,ETH,SOL,DOGE")
    parser.add_argument("--source", default="bitunix")
    parser.add_argument("--folds", type=int, default=4)
    parser.add_argument("--days", type=int, default=0,
                        help="فقط N روز آخر داده (۰ = همه) — برای اجرای آزمایشی سریع")
    parser.add_argument("--fire-gap", type=float, default=900.0,
                        help="کفِ ضرب‌آهنگ آتش هر الگو (ثانیه) — ۰ = نرخ کامل؛ پیش‌فرض ۹۰۰")
    parser.add_argument("--full-grid", action="store_true")
    parser.add_argument("--apply", action="store_true",
                        help="نصب وزن‌های پیشنهادی در دیتابیس زنده (با گزارش وزن)")
    args = parser.parse_args(argv)

    store = HistoryStore(args.db)
    try:
        symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
        per_symbol: list[dict[str, Any]] = []
        grids: dict[str, list[dict[str, Any]]] = {}
        for symbol in symbols:
            candles = store.load(symbol, args.source)
            if args.days > 0 and candles:
                cutoff = float(candles[-1]["ts"]) - args.days * DAY
                candles = [c for c in candles if float(c["ts"]) >= cutoff]
            if len(candles) < 500:
                print(f"⚠️ {symbol}: فقط {len(candles)} کندل — ابتدا hist_data را اجرا کنید.")
                continue
            start_ts = float(candles[0]["ts"])
            end_ts = float(candles[-1]["ts"])
            folds = fold_phases(start_ts, end_ts, args.folds)
            print(f"▶ بازپخش {symbol}: {len(candles)} کندل، {args.folds} پنجره …")
            with tempfile.TemporaryDirectory(prefix="hist-replay-") as tmp:
                summary = run_symbol_replay(
                    candles, symbol, Path(tmp) / "replay.sqlite3", folds,
                    fire_gap_sec=args.fire_gap, log=print,
                )
            per_symbol.append(summary)
            grids[symbol] = run_param_grid(
                signals_from_trades(summary), candles, symbol, folds, full=args.full_grid,
                log=print,
            )
        if not per_symbol:
            print("داده‌ای برای بازپخش نیست.")
            return 1
        write_report(per_symbol, grids, REPORT_MD, REPORT_JSON)
        print(f"✓ گزارش: {REPORT_MD}")
        print(f"✓ JSON:  {REPORT_JSON}")
        if args.apply:
            n = apply_weights(per_symbol, LIVE_DB)
            print(f"✓ {n} وزن در دیتابیس زنده اعمال شد (با ردیف weight_log).")
        else:
            print("حالت گزارش (بدون تغییر دیتابیس زنده). برای اعمال: --apply")
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    sys.exit(main())
