#!/usr/bin/env python3
"""MFE/MAE replay report — تحلیل خروج از داده واقعی تیک‌ها (فقط-خواندنی).

WHY (دلیل): پارامترهای خروج (TP/BE/trail) نباید دستی انتخاب شوند؛ باید از
منحنی expectancy محاسبه‌شده روی مسیر واقعی قیمت بهینه شوند. این ابزار روی
دیتابیس قدیمی (hyperflow.sqlite3 با market_ticks کامل) اجرا می‌شود و:

  ۱. برای هر معامله بسته‌شده: MFE/MAE زمان‌بندی‌شده (+1/+3/+5/+10/+20 دقیقه)
     و کل دوره، از تیک‌های ثبت‌شده بین باز/بسته شدن.
  ۲. شبیه‌سازی خروج (تحلیلی/سایه) روی شبکه TP × BE × trail با همان مسیر تیک‌ها.
  ۳. بهترین ترکیب‌ها بر اساس expectancy + توزیع بُردها/بازنده‌ها + تفکیک نماد.

قواعد صداقت:
- فقط داده واقعی ثبت‌شده در دیتابیس؛ اگر تیک کافی نبود، معامله با برچسب
  INSUFFICIENT_TICKS کنار می‌رود (حدس/پرکردن ممنوع).
- خروجی «تحلیل» است نه معامله؛ هیچ چیزی وارد جداول سیستم نمی‌شود.
- فیل با فرض «تماس قیمت» (touch) است و در خروجی برچسب می‌خورد.

اجرا (روی دستگاهی که دیتابیس قدیمی هست):
    python3 tools/mfe_mae_report.py data/hyperflow.sqlite3 --export-json /tmp/mfe.json
"""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_HORIZONS_MIN = (1, 3, 5, 10, 20)
# کارمزد هر سمت (%) — Hyperliquid: maker 0.02 / taker 0.06
MAKER_FEE_PCT = 0.02
TAKER_FEE_PCT = 0.06
# فاصله بیش از این بین تیک‌ها = بازه کم‌اعتماد (در خروجی برچسب می‌خورد)
TICK_GAP_LOW_CONFIDENCE_SEC = 30.0


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def load_trades(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """همه ستون‌های موجود (SELECT *) — با اسکیمای قدیمی (دوره ۷۸ معامله، بدون brain_id)
    و اسکیمای جدید هر دو کار می‌کند؛ ستون‌های ناموجود با .get() مدیریت می‌شوند."""
    rows = conn.execute("SELECT * FROM trades").fetchall()
    trades: list[dict[str, Any]] = []
    for row in rows:
        trade = dict(row)
        status = str(trade.get("status") or "").upper()
        closed_ok = trade.get("closed_at") is not None
        if closed_ok and (status == "CLOSED" or not status):
            trades.append(trade)
    trades.sort(key=lambda t: t.get("opened_at") or 0.0)
    return trades


def load_ticks(conn: sqlite3.Connection, symbol: str, start: float, end: float) -> list[tuple[float, float]]:
    """تیک‌های (ts, price) یک نماد در بازه — قیمت: mark سپس mid سپس میانه bid/ask (سازگار با اسکیمای قدیمی)."""
    rows = conn.execute(
        """SELECT * FROM market_ticks
           WHERE symbol=? AND ts>=? AND ts<=? ORDER BY ts ASC""",
        (symbol, start, end),
    ).fetchall()
    ticks: list[tuple[float, float]] = []
    for row in rows:
        record = dict(row)
        price = record.get("mark_price") or record.get("mid")
        if price is None:
            bid, ask = record.get("best_bid"), record.get("best_ask")
            if bid is not None and ask is not None:
                price = (bid + ask) / 2.0
            else:
                price = bid if bid is not None else ask
        price_f = _finite(price)
        ts_f = _finite(record.get("ts"))
        if price_f is not None and price_f > 0 and ts_f is not None:
            ticks.append((ts_f, price_f))
    return ticks


def excursion(ticks: list[tuple[float, float]], entry: float, side: str, window_end: float) -> tuple[float | None, float | None]:
    """(MFE, MAE) درصدی از entry تا window_end — با قیمت‌های واقعی تیک."""
    sign = 1.0 if side == "LONG" else -1.0
    best = worst = None
    for ts, price in ticks:
        if ts > window_end:
            break
        move = (price - entry) / entry * 100.0 * sign
        best = move if best is None else max(best, move)
        worst = move if worst is None else min(worst, move)
    return best, worst


def simulate_exit(
    ticks: list[tuple[float, float]],
    entry: float,
    side: str,
    opened_at: float,
    sl_price: float | None,
    tp_pct: float,
    be_lock_pct: float | None,
    trail_start_pct: float | None,
    trail_dist_pct: float | None,
    max_hold_sec: float | None,
) -> dict[str, Any] | None:
    """شبیه‌سازی تحلیلی ماشین خروج روی مسیر تیک‌ها (بدون نوشتن در هیچ‌جا).

    قواعد (همان ترتیب منطق سیستم، ساده‌شده برای تحلیل):
      - قیمت به TP (entry ± tp_pct) برسد → خروج limit (کارمزد maker).
      - قیمت از SL عبور کند → خروج marketable (کارمزد taker، با همان قیمت تیک).
      - سود به be_lock برسد → حد ضرر به entry (کارمزد سمت خروج).
      - سود به trail_start برسد → حد ضرر = peak − trail_dist (دنبال‌کننده).
      - max_hold → خروج با قیمت آخر (تیک‌دار)، اگر تعریف شده باشد.
    خروجی با برچسب fill_model=TOUCH_INSTRUMENTAL فقط برای تحلیل است.
    """
    if len(ticks) < 2:
        return None
    sign = 1.0 if side == "LONG" else -1.0
    tp_price = entry * (1 + sign * tp_pct / 100.0)
    stop = sl_price
    peak = entry
    # be_done فقط وقتی True است که BE تعریف نشده (کاری برای انجام نیست) یا اعمال شده
    be_done = be_lock_pct is None
    trail_active = trail_start_pct is not None
    last_price = ticks[0][1]
    for ts, price in ticks:
        last_price = price
        move = (price - entry) / entry * 100.0 * sign
        peak = max(peak, price) if side == "LONG" else min(peak, price)
        # TP (limit)
        if (side == "LONG" and price >= tp_price) or (side == "SHORT" and price <= tp_price):
            gross = tp_pct
            return {"exit": "TP", "ts": ts, "net_pct": gross - (MAKER_FEE_PCT + MAKER_FEE_PCT), "hold_sec": ts - opened_at}
        # SL (marketable)
        if stop is not None and ((side == "LONG" and price <= stop) or (side == "SHORT" and price >= stop)):
            gross = (stop - entry) / entry * 100.0 * sign
            return {"exit": "SL", "ts": ts, "net_pct": gross - (MAKER_FEE_PCT + TAKER_FEE_PCT), "hold_sec": ts - opened_at}
        # BE lock
        if not be_done and be_lock_pct is not None and move >= be_lock_pct:
            stop = entry
            be_done = True
        # trailing
        if trail_active and trail_start_pct is not None and trail_dist_pct is not None and move >= trail_start_pct:
            candidate = (peak * (1 - sign * trail_dist_pct / 100.0))
            if stop is None or (side == "LONG" and candidate > stop) or (side == "SHORT" and candidate < stop):
                stop = candidate
        if max_hold_sec is not None and ts - opened_at >= max_hold_sec:
            gross = (price - entry) / entry * 100.0 * sign
            return {"exit": "TIME", "ts": ts, "net_pct": gross - (MAKER_FEE_PCT + TAKER_FEE_PCT), "hold_sec": ts - opened_at}
    gross = (last_price - entry) / entry * 100.0 * sign
    return {"exit": "END_OF_TICKS", "ts": ticks[-1][0], "net_pct": gross - (MAKER_FEE_PCT + TAKER_FEE_PCT), "hold_sec": ticks[-1][0] - opened_at}


def main() -> None:
    parser = argparse.ArgumentParser(description="MFE/MAE + exit-machine grid report (read-only, analysis only)")
    parser.add_argument("db_path", help="مسیر hyperflow.sqlite3 قدیمی (فقط خواندنی)")
    parser.add_argument("--export-json", default=None, help="مسیر خروجی JSON گزارش")
    parser.add_argument("--horizons", default="1,3,5,10,20", help="افق‌های MFE/MAE به دقیقه")
    parser.add_argument("--max-hold-min", type=float, default=20.0, help="تایم‌استاپ شبیه‌سازی (دقیقه؛ 0=خاموش)")
    args = parser.parse_args()

    path = Path(args.db_path).expanduser()
    if not path.is_file():
        print(f"DB not found: {path}", file=sys.stderr)
        sys.exit(1)
    # فقط-خواندنی: هیچ نوشتنی در دیتابیس انجام نمی‌شود.
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    horizons = [float(x) for x in args.horizons.split(",") if x.strip()]

    trades = load_trades(conn)
    stamps = [t.get("opened_at") for t in trades if t.get("opened_at")]
    span = (f"{datetime.fromtimestamp(min(stamps), timezone.utc):%Y-%m-%d} .. "
            f"{datetime.fromtimestamp(max(stamps), timezone.utc):%Y-%m-%d} UTC") if stamps else "n/a"
    print(f"closed trades: {len(trades)} (opened range: {span})")

    per_trade: list[dict[str, Any]] = []
    skipped = 0
    for trade in trades:
        entry = _finite(trade["entry_price"])
        opened = _finite(trade["opened_at"])
        closed = _finite(trade["closed_at"])
        if entry is None or opened is None or closed is None or entry <= 0:
            skipped += 1
            continue
        ticks = load_ticks(conn, str(trade["symbol"]), opened - 5.0, closed + 5.0)
        if len(ticks) < 2:
            skipped += 1
            per_trade.append({**{k: trade.get(k) for k in ("id", "symbol", "close_reason")},
                              "opened_at": opened, "quality": "INSUFFICIENT_TICKS"})
            continue
        gap_max = max((ticks[i + 1][0] - ticks[i][0]) for i in range(len(ticks) - 1))
        quality = "OK" if gap_max <= TICK_GAP_LOW_CONFIDENCE_SEC else "LOW_CONFIDENCE_GAPS"
        sign = 1.0 if str(trade.get("side")) == "LONG" else -1.0
        sl_f, tp_f = _finite(trade.get("sl_price")), _finite(trade.get("tp_price"))
        # استاپ اولیه برای شبیه‌سازی: initial_sl_price (استاپ نهاییِ تریل‌شده «وضعیت» است نه پارامتر)
        sl_initial = _finite(trade.get("initial_sl_price"))
        sim_sl = sl_initial if sl_initial is not None else sl_f
        entry_row: dict[str, Any] = {
            "id": trade["id"], "symbol": trade["symbol"], "side": trade["side"],
            "close_reason": trade["close_reason"], "quality": quality,
            "ticks": len(ticks), "max_tick_gap_sec": round(gap_max, 1),
            "hold_sec": closed - opened,
            "opened_at": opened,
            "opened_at_iso": datetime.fromtimestamp(opened, timezone.utc).isoformat(),
            "actual_net_pct": _finite(trade["realized_pnl_pct"]),
            # پارامترهای هر معامله — برای تفکیک دوره‌های پارامتری (era-splitting)
            "sl_dist_pct": None if sl_f is None else round((sl_f - entry) / entry * 100.0 * sign, 4),
            "initial_sl_dist_pct": None if sl_initial is None else round((sl_initial - entry) / entry * 100.0 * sign, 4),
            "sim_sl_source": "initial" if sl_initial is not None else "final_state",
            "tp_dist_pct": None if tp_f is None else round((tp_f - entry) / entry * 100.0 * sign, 4),
            "tp_enabled": trade.get("tp_enabled"),
            "break_even": trade.get("break_even"),
            "pattern_key": trade.get("pattern_key"),
        }
        full_mfe, full_mae = excursion(ticks, entry, str(trade["side"]), closed)
        entry_row["mfe_full_pct"] = full_mfe
        entry_row["mae_full_pct"] = full_mae
        for minutes in horizons:
            mfe_h, mae_h = excursion(ticks, entry, str(trade["side"]), opened + minutes * 60.0)
            entry_row[f"mfe_{int(minutes)}m_pct"] = mfe_h
            entry_row[f"mae_{int(minutes)}m_pct"] = mae_h
        per_trade.append(entry_row)

    good = [row for row in per_trade if row.get("quality") in ("OK", "LOW_CONFIDENCE_GAPS")]
    print(f"trades with usable ticks: {len(good)} (skipped/insufficient: {skipped})")

    # ---- توزیع‌ها ----
    def dist(values: list[float], label: str) -> None:
        if not values:
            print(f"{label}: no data")
            return
        values = sorted(values)
        print(f"{label}: n={len(values)} mean={statistics.mean(values):.3f} "
              f"p25={values[len(values)//4]:.3f} med={statistics.median(values):.3f} "
              f"p75={values[3*len(values)//4]:.3f}")

    winners = [row for row in good if (row.get("actual_net_pct") or 0) > 0]
    losers = [row for row in good if (row.get("actual_net_pct") or 0) <= 0]
    dist([row["mfe_full_pct"] for row in winners if row.get("mfe_full_pct") is not None], "winners MFE full")
    dist([row["mae_full_pct"] for row in winners if row.get("mae_full_pct") is not None], "winners MAE full")
    dist([row["mfe_full_pct"] for row in losers if row.get("mfe_full_pct") is not None], "losers  MFE full")
    dist([row["mae_full_pct"] for row in losers if row.get("mae_full_pct") is not None], "losers  MAE full")

    # ---- شبکه TP × BE × trail (تحلیلی) ----
    tp_grid = [round(0.1 + 0.05 * i, 2) for i in range(19)]
    be_grid: list[float | None] = [None, 0.15, 0.20, 0.25, 0.30]
    trail_grid: list[tuple[float | None, float | None]] = [(None, None), (0.20, 0.10), (0.25, 0.15), (0.30, 0.20), (0.35, 0.15)]
    max_hold_sec = args.max_hold_min * 60.0 if args.max_hold_min > 0 else None

    results: list[dict[str, Any]] = []
    for trade in trades:
        entry = _finite(trade["entry_price"])
        opened = _finite(trade["opened_at"])
        closed = _finite(trade["closed_at"])
        if entry is None or opened is None or closed is None or entry <= 0:
            continue
        ticks = load_ticks(conn, str(trade["symbol"]), opened - 5.0, closed + 5.0)
        if len(ticks) < 2:
            continue
        for tp in tp_grid:
            for be in be_grid:
                for t_start, t_dist in trail_grid:
                    # استاپ اولیه واقعی برای شبیه‌سازی (initial_sl_price اگر باشد)
                    sl_sim = _finite(trade.get("initial_sl_price"))
                    if sl_sim is None:
                        sl_sim = _finite(trade.get("sl_price"))
                    sim = simulate_exit(
                        ticks, entry, str(trade["side"]), opened,
                        sl_sim, tp, be, t_start, t_dist, max_hold_sec,
                    )
                    if sim is None:
                        continue
                    results.append({
                        "tp": tp, "be": be, "trail_start": t_start, "trail_dist": t_dist,
                        "net": sim["net_pct"], "exit": sim["exit"], "hold_sec": sim["hold_sec"],
                        "symbol": trade["symbol"],
                    })

    if results:
        print(f"\ngrid simulations: {len(results)} (TP×BE×trail per trade)")
        combos: dict[tuple, list[float]] = {}
        exits: dict[tuple, dict[str, int]] = {}
        for row in results:
            key = (row["tp"], row["be"], row["trail_start"], row["trail_dist"])
            combos.setdefault(key, []).append(row["net"])
            bucket = exits.setdefault(key, {})
            bucket[row["exit"]] = bucket.get(row["exit"], 0) + 1
        ranked = sorted(
            ((key, statistics.mean(vals), len(vals), exits.get(key, {})) for key, vals in combos.items()),
            key=lambda item: -item[1],
        )
        print(f"{'TP':>5} {'BE':>5} {'trail':>7} {'E%/trade':>9} {'n':>4}  exits")
        for key, mean, count, exit_mix in ranked[:12]:
            tp, be, t_start, t_dist = key
            trail_label = "-" if t_start is None else f"{t_start}/{t_dist}"
            print(f"{tp:>5.2f} {('-' if be is None else f'{be:.2f}'):>5} {trail_label:>7} "
                  f"{mean:>9.4f} {count:>4}  {exit_mix}")
        worst = ranked[-1]
        print(f"\nworst combo: TP={worst[0][0]} BE={worst[0][1]} trail={worst[0][2]}/{worst[0][3]} E={worst[1]:.4f}%")
    else:
        print("\nno usable ticks for grid simulation — run on the device that holds the full market_ticks history")

    # ---- تفکیک نماد (همیشه از رکوردهای واقعی معاملات، حتی بدون تیک) ----
    print("\nper-symbol (actual):")
    for symbol in sorted({str(t["symbol"]) for t in trades}):
        sub = [t for t in trades if str(t["symbol"]) == symbol and _finite(t["realized_pnl_pct"]) is not None]
        if sub:
            net = sum(float(t["realized_pnl_pct"]) for t in sub)
            print(f"  {symbol:6} n={len(sub):2} net={net:7.2f}%")

    conn.close()

    if args.export_json:
        payload = {
            "schema": "hyperflow-mfe-mae-v1",
            "note": "ANALYSIS ONLY — counterfactual exit simulation on recorded ticks; not realized PnL",
            "fill_model": "TOUCH_INSTRUMENTAL",
            "horizons_min": horizons,
            "per_trade": per_trade,
            # همه ترکیب‌های grid (نه فقط ۵۰ تای اول) — برای اعلام قابل‌اتکای بهترین ترکیب
            "grid_results": [
                {"tp": key[0], "be": key[1], "trail_start": key[2], "trail_dist": key[3],
                 "expectancy_pct": mean, "n": count, "exits": exit_mix}
                for key, mean, count, exit_mix in (ranked if results else [])
            ],
            "grid_results_top": [
                {"tp": key[0], "be": key[1], "trail_start": key[2], "trail_dist": key[3],
                 "expectancy_pct": mean, "n": count, "exits": exit_mix}
                for key, mean, count, exit_mix in (ranked[:50] if results else [])
            ],
        }
        Path(args.export_json).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nreport written: {args.export_json}")


if __name__ == "__main__":
    main()
