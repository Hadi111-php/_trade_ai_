"""تست زندهٔ کیف پول بیت‌یونیکس با دادهٔ نمونه — PAPER DEMO (هرگز ذخیره نمی‌شود).

هدف (درخواست کاربر): اثبات اینکه «کیف پول + مقدار آن + باز کردن معامله» واقعاً کار
می‌کند؛ با دادهٔ نمونهٔ خودمان، روی یک دیتابیس موقت که بعد از اجرا پاک می‌شود —
پایگاه دادهٔ اصلی (`data/hyperflow.sqlite3`) هرگز لمس نمی‌شود.

این ماژول همان کدهای واقعی را اجرا می‌کند (نه شبیه‌سازیِ جایگزین):
  - Brain3Independent: الگوهای واقعی مغز ۳ روی تیک‌های نمونه → سیگنال b3_own
  - BitunixPortfolio.open_from_b3_signal: باز کردن معاملهٔ مجازی در کیف B3
  - BitunixPortfolio.open_from_signal: معاملهٔ ارزیابی V1 در کیف ENS
  - on_quote: بستن معامله با TP/SL/مهلت + کارمزد + به‌روزرسانی موجودی کیف
  - learn_from_trade: یادگیری وزن الگو از نتیجهٔ معاملات بسته (مالکیت سخت B3)

خروجی: سری قیمت، نشانگرهای BUY/SELL، معاملات، کیف‌ها، گزارش یادگیری —
قالب آمادهٔ رسم نمودار (Lightweight Charts) برای صفحهٔ wallet-demo.
"""
from __future__ import annotations

import random
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

from .brain3_independent import B3_PATTERNS, Brain3Independent
from .bx_portfolio import BitunixPortfolio
from .db import Database

DEMO_LABEL = "PAPER DEMO — دادهٔ نمونهٔ آزمایشی؛ ذخیره نمی‌شود"


def _f(value: Any) -> float | None:
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _build_series() -> list[tuple[str, float, list[tuple[float, float]]]]:
    """سناریوهای قطعی و بازتولیدپذیر؛ هر نماد = یک الگو/سناریو (بدون تداخل پنجره).

    خروجی: (symbol, start_price, [(ts, price), ...])
    """
    rng = random.Random(7)  # قطعی — هر بار اجرا یکسان
    t0 = 1_734_500_000.0
    step = 2.0
    out: list[tuple[str, float, list[tuple[float, float]]]] = []

    def walk(name: str, start: float, phases: list[tuple[int, float]]) -> None:
        ts = t0 + len(out) * 400.0
        price = start
        ticks: list[tuple[float, float]] = []
        for count, drift_pct in phases:
            for _ in range(count):
                jitter = (rng.random() - 0.5) * 0.00006  # ±0.003% نویز واقع‌گرایانه
                price *= 1.0 + drift_pct + jitter
                ts += step
                ticks.append((ts, price))
        out.append((name, start, ticks))

    # BTCT: سه چرخهٔ «مومنتوم ↑ → TP» → سه معاملهٔ برنده برای نمایش یادگیری وزن
    for _ in range(3):
        walk("BTCT", 45_000.0, [(30, 0.0), (12, 0.00045), (22, 0.0003), (10, 0.0)])
    # ETHT: اسپایک ↑ → بازگشت به میانگین (SHORT) → نزول تا TP
    walk("ETHT", 3_000.0, [(30, 0.0), (4, 0.0012), (25, -0.001), (10, 0.0)])
    # SOLT: فشردگی → شکست ↑ (LONG) → صعود تا TP
    walk("SOLT", 180.0, [(30, 0.0), (1, 0.0), (22, 0.0005), (10, 0.0)])
    return out


def run_wallet_demo(now_fn: Callable[[], float] | None = None) -> dict[str, Any]:
    """تست کامل را روی دیتابیس موقت اجرا و نتیجه را برمی‌گرداند (چیزی ذخیره نمی‌شود)."""
    del now_fn  # ساعت نمونه داخلی است؛ با دادهٔ نمونه همگام می‌ماند
    summary: dict[str, Any] = {"demo": True, "saved": False, "label": DEMO_LABEL}
    with tempfile.TemporaryDirectory(prefix="hyperflow-wallet-demo-") as tmp:
        db = Database(Path(tmp) / "demo.sqlite3")  # موقت — با خروج پاک می‌شود
        try:
            now = [1_734_500_000.0]
            clock = lambda: now[0]  # noqa: E731
            # ریاضی شفاف: مدل دقیق + بدون حاشیهٔ تأیید (همان تنظیمات تست‌های مصوب)
            db.set_setting("bx_enabled", 1)
            db.set_setting("bx_fill_model", "exact")
            db.set_setting("bx_fill_confirm_bps", 0.0)
            db.set_setting("bx_maker_fee_pct", 0.02)
            db.set_setting("bx_taker_fee_pct", 0.06)
            db.set_setting("bx_b3_max_hold_sec", 120.0)

            bx = BitunixPortfolio(db, now_fn=clock)
            b3i = Brain3Independent(db, bx, now_fn=clock)

            series: dict[str, list[dict[str, Any]]] = {}
            fired: list[dict[str, Any]] = []

            def feed(sym: str, ticks: list[tuple[float, float]]) -> None:
                rows = series.setdefault(sym, [])
                for ts, price in ticks:
                    now[0] = max(now[0], ts)
                    rows.append({"time": int(ts), "value": round(price, 6)})
                    sigs = b3i.on_bitunix_tick(
                        sym, price, ts, mark_price=price,
                        spread_pct=0.02, source="demo_sample", quality="OK",
                    )
                    for sig in sigs:
                        fired.append(sig)
                    bx.on_quote(sym, price, ts, mark_price=price, spread_pct=0.02)

            # === سناریوهای مغز ۳ (الگوهای واقعی → کیف B3) ===
            for sym, start, ticks in _build_series():
                feed(sym, ticks)
                now[0] += 1.0

            # === یک معاملهٔ ارزیابی V1 (سیگنال هایپر) در کیف ENS ===
            ens_ts = now[0] + 5.0
            now[0] = ens_ts
            bx.on_quote("DOGET", 1.20, ens_ts, mark_price=1.20, spread_pct=0.02)
            bx.open_from_signal(901, "v1", "DOGET", "LONG", 0.72, "PX_DEMO",
                                {"details": {"price_move": 0.8}}, 0.7)
            feed("DOGET", [(ens_ts, 1.20)] + [(ens_ts + 2.0 * (i + 1), 1.20 * (1.001 ** (i + 1)))
                                              for i in range(14)])

            # === بیمهٔ بستن: هر معاملهٔ باز با گذشتن مهلت بسته می‌شود (MAX_HOLD) ===
            for sym in list(series):
                last = series[sym][-1]
                now[0] = last["time"] + 300.0
                bx.on_quote(sym, last["value"], now[0],
                            mark_price=last["value"], spread_pct=0.02)
                series[sym].append({"time": int(now[0]), "value": round(last["value"], 6)})

            # === یادگیری مغز ۳ از معاملات بستهٔ کیف خودش (مالکیت سخت) ===
            learning: list[dict[str, Any]] = []
            for trade in db.bx_get_trades(200, "CLOSED", None):
                result = b3i.learn_from_trade(trade)
                if result is not None:
                    learning.append(result)

            trades = db.bx_get_trades(200, None, None)
            wallets = db.bx_get_wallets()
            markers: list[dict[str, Any]] = []
            valid_times = {
                sym: {int(point["time"]) for point in rows}
                for sym, rows in series.items()
            }
            for trade in trades:
                if str(trade.get("status") or "") != "CLOSED":
                    continue
                side = str(trade.get("side") or "").upper()
                is_long = side == "LONG"
                entry_ts = trade.get("entry_ts")
                exit_ts = trade.get("exit_ts")
                sym_times = valid_times.get(str(trade.get("symbol") or ""), set())
                if entry_ts is not None and int(entry_ts) in sym_times:
                    markers.append({
                        "symbol": trade.get("symbol"), "time": int(entry_ts),
                        "position": "belowBar" if is_long else "aboveBar",
                        "color": "#43d49d" if is_long else "#ff687e",
                        "shape": "arrowUp" if is_long else "arrowDown",
                        "text": f"BUY {side}" if is_long else f"SELL {side}",
                    })
                if exit_ts is not None and int(exit_ts) in sym_times:
                    markers.append({
                        "symbol": trade.get("symbol"), "time": int(exit_ts),
                        "position": "aboveBar" if is_long else "belowBar",
                        "color": "#e2b66f",
                        "shape": "circle",
                        "text": f"{trade.get('exit_reason') or 'EXIT'} · "
                                f"{trade.get('outcome') or ''}",
                    })

            total_fees = sum(_f(t.get("fee")) or 0.0 for t in trades)
            net_total = sum(_f(t.get("net_pnl")) or 0.0 for t in trades)
            summary.update({
                "ok": True,
                "series": series,
                "markers": sorted(markers, key=lambda m: m["time"]),
                "trades": trades,
                "wallets": wallets,
                "signals": db.b3_get_signals(50),
                "pattern_weights": [
                    db.b3_get_pattern_weight(pid) or {} for pid in B3_PATTERNS
                ],
                "weight_log": db.b3_get_weight_log(20),
                "learning": learning,
                "counters": {
                    "ticks_fed": sum(len(v) for v in series.values()),
                    "signals_fired": len(fired),
                    "trades_total": len(trades),
                    "trades_open": sum(1 for t in trades if t.get("status") == "OPEN"),
                    "trades_closed": sum(1 for t in trades if t.get("status") == "CLOSED"),
                    "wins": sum(1 for t in trades if t.get("outcome") == "WIN"),
                    "losses": sum(1 for t in trades if t.get("outcome") == "LOSS"),
                    "total_fees_usdt": round(total_fees, 6),
                    "net_pnl_usdt": round(net_total, 6),
                },
            })
        finally:
            db.close()
    return summary


def main() -> None:
    result = run_wallet_demo()
    counters = result.get("counters") or {}
    wallets = result.get("wallets") or []
    print("=== تست کیف پول بیت‌یونیکس (PAPER DEMO — ذخیره نمی‌شود) ===")
    print(f"تیک‌های نمونه: {counters.get('ticks_fed')} | سیگنال‌ها: "
          f"{counters.get('signals_fired')} | معاملات: {counters.get('trades_total')} "
          f"(باز: {counters.get('trades_open')} بسته: {counters.get('trades_closed')})")
    for wallet in wallets:
        print(f"کیف {wallet.get('wallet_id')}: شروع {wallet.get('initial_balance_usdt')} → "
              f"حالا {wallet.get('balance_usdt')} USDT | برد {wallet.get('wins')} / "
              f"باخت {wallet.get('losses')}")
    print(f"سود/زیان خالص: {counters.get('net_pnl_usdt')} USDT | مجموع کارمزد: "
          f"{counters.get('total_fees_usdt')} USDT")
    print(f"گام‌های یادگیری وزن: {len(result.get('learning') or [])} | "
          f"گزارش وزن: {len(result.get('weight_log') or [])} ردیف")
    ok = bool(result.get("ok")) and counters.get("trades_closed", 0) >= 3
    print("DEMO OK" if ok else "DEMO FAILED")


if __name__ == "__main__":
    main()
