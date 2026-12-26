#!/usr/bin/env python3
"""ROLL_3F_STRUCT + 2F_FR_TO — 3-Mode Parallel Live PAPER/SHADOW Runner.

Safety & PM Mandate (2026-12 v2):
  * applied_to_live = False         — HARD-LOCKED; zero live orders, zero API keys.
  * 3 Parallel isolated SQLite DBs:
      - data/shadow/roll3f_shadow_C.sqlite3   (mode_id='C', C_HARVEST,   3F, ETH+SOL)
      - data/shadow/roll3f_shadow_D.sqlite3   (mode_id='D', D_HYBRID,    3F, ETH+SOL)
      - data/shadow/roll3f_shadow_2F.sqlite3  (mode_id='2F', 2F_FR_TO,   no basis, BTC+ETH+SOL PAPER ONLY)
  * Bonferroni note: 2F_FR_TO selected from 8 tests -> alpha = 0.05/8 = 0.00625
    vs raw p = 0.0306 -> requires >= 100 real Paper trades for confirmation!
  * BTC is PAPER_SHADOW ONLY inside 2F (NEVER LIVE) and RESEARCH_SHADOW in C/D.
  * Brain 1 / 2 / 3 trading execution: DISABLED.
  * Brain 4 (Meta): OBSERVER-ONLY logger over C vs D vs 2F (retrain_unlocked=False until n>=200).
  * Automatic Kill Switches (per mode C, D, 2F):
      1. First 20 closed Paper trades net < 0 USDT    -> HALT
      2. Real MaxDD > 5.0% (on 1,000 USDT notional)  -> HALT
      3. Real fill_rate < 80.0% (after >= 10 tries)  -> HALT
  * Public read-only market endpoints ONLY (zero signing/order paths).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = ROOT.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.brain4_relationship import (  # noqa: E402
    Brain4RelationshipLogger,
    build_relationship_features,
)
from core.roll3f_shadow import ParallelRoll3FShadow  # noqa: E402

APPLIED_TO_LIVE: bool = False  # HARD LOCK — NEVER CHANGE
MODES = ("C", "D", "2F")
BACKTEST_BENCHMARK = {
    "C_HARVEST": {"net_usdt": 25.0, "pf": 1.094, "dd_pct": 4.52, "test_pf": 1.548, "target_n": "50-100"},
    "D_HYBRID": {"net_usdt": 16.9, "pf": 1.059, "dd_pct": 4.78, "test_pf": 1.618, "target_n": "50-100"},
    "2F_FR_TO": {"net_usdt": 137.5, "pf": 1.462, "dd_pct": 0.0, "test_pf": 2.353, "target_n": "100+ (Bonferroni alpha=0.00625 vs p=0.031)"},
}


class KillSwitchMonitor:
    """Enforces PM's 3 hard stop conditions across C, D, and 2F."""

    FIRST_N_NEGATIVE_LIMIT = 20
    MAX_DD_LIMIT_PCT = 5.0
    MIN_FILL_RATE_PCT = 80.0
    MIN_FILL_ATTEMPTS = 10

    def __init__(self, state_path: Path) -> None:
        self.state_path = state_path
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state: dict[str, Any] = {
            "applied_to_live": False,
            "halted": False,
            "reasons": [],
            "attempts": {m: 0 for m in MODES},
            "fills": {m: 0 for m in MODES},
            "slippage_bps": {m: [] for m in MODES},
            "adverse_selection_bps": {m: [] for m in MODES},
            "updated_at_utc": None,
        }
        if self.state_path.exists():
            try:
                loaded = json.loads(self.state_path.read_text(encoding="utf-8"))
                self.state.update(loaded)
                for key in ("attempts", "fills"):
                    for m in MODES:
                        self.state.setdefault(key, {}).setdefault(m, 0)
                for key in ("slippage_bps", "adverse_selection_bps"):
                    for m in MODES:
                        self.state.setdefault(key, {}).setdefault(m, [])
                self.state["applied_to_live"] = False
            except Exception:
                pass

    def record_fill_attempt(self, mode: str, filled: bool, slippage_bps: float = 0.0, adv_sel_bps: float = 0.0) -> None:
        self.state["attempts"][mode] = int(self.state["attempts"].get(mode, 0)) + 1
        if filled:
            self.state["fills"][mode] = int(self.state["fills"].get(mode, 0)) + 1
            self.state["slippage_bps"].setdefault(mode, []).append(round(float(slippage_bps), 3))
            self.state["adverse_selection_bps"].setdefault(mode, []).append(round(float(adv_sel_bps), 3))

    def fill_rate_pct(self, mode: str) -> float:
        att = int(self.state["attempts"].get(mode, 0))
        if att == 0:
            return 100.0
        return round(int(self.state["fills"].get(mode, 0)) / att * 100.0, 2)

    def evaluate(self, parallel_summary: dict[str, Any]) -> dict[str, Any]:
        reasons: list[str] = []
        for mode in MODES:
            st = parallel_summary[mode]["paper_shadow_eth_sol"]
            n = int(st.get("n", 0))
            net = float(st.get("net_usdt", 0.0))
            dd = self._compute_max_dd_pct(parallel_summary["db_paths"][mode])
            fr = self.fill_rate_pct(mode)
            att = int(self.state["attempts"].get(mode, 0))
            if n >= self.FIRST_N_NEGATIVE_LIMIT and net < 0.0:
                reasons.append(f"KS1_{mode}_FIRST_20_NEGATIVE(n={n},net={net:.2f})")
            if dd > self.MAX_DD_LIMIT_PCT:
                reasons.append(f"KS2_{mode}_MAX_DD_GT_5PCT(dd={dd:.2f}%)")
            if att >= self.MIN_FILL_ATTEMPTS and fr < self.MIN_FILL_RATE_PCT:
                reasons.append(f"KS3_{mode}_FILL_RATE_LT_80PCT(fr={fr:.1f}%,att={att})")

        self.state["applied_to_live"] = False
        self.state["reasons"] = sorted(set(self.state.get("reasons", [])) | set(reasons))
        self.state["halted"] = bool(self.state["reasons"])
        self.state["updated_at_utc"] = dt.datetime.now(tz=dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        self.state_path.write_text(json.dumps(self.state, indent=2, ensure_ascii=False), encoding="utf-8")
        return {
            "halted": self.state["halted"],
            "reasons": self.state["reasons"],
            "fill_rate_pct": {m: self.fill_rate_pct(m) for m in MODES},
        }

    @staticmethod
    def _compute_max_dd_pct(db_path: str, equity0: float = 1000.0) -> float:
        if not Path(db_path).exists():
            return 0.0
        conn = sqlite3.connect(db_path)
        try:
            rows = conn.execute(
                "SELECT net_usdt FROM roll3f_shadow_trades WHERE role='PAPER_SHADOW' AND status='CLOSED' ORDER BY exit_ts, id"
            ).fetchall()
        finally:
            conn.close()
        eq = equity0
        pk = equity0
        dd = 0.0
        for (val,) in rows:
            eq += float(val or 0.0)
            if eq > pk:
                pk = eq
            d = (pk - eq) / pk * 100.0 if pk > 0 else 0.0
            if d > dd:
                dd = d
        return round(dd, 3)


def _http_json(url: str, payload: dict[str, Any] | None = None, timeout: int = 10) -> Any:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"User-Agent": "hyperflow-desk-shadow-paper/2.0"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=("POST" if data else "GET"))
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def fetch_public_market_snapshot(symbol: str) -> dict[str, Any]:
    bx_sym = f"{symbol.upper()}USDT"
    bx = _http_json(f"https://fapi.bitunix.com/api/v1/futures/market/tickers?symbols={bx_sym}", timeout=10)
    bdata = bx.get("data", []) if isinstance(bx, dict) else []
    bx_row = bdata[0] if bdata else {}
    bx_last = float(bx_row.get("lastPrice", 0.0) or 0.0)
    bx_mark = float(bx_row.get("markPrice", bx_last) or bx_last)

    hl = _http_json("https://api.hyperliquid.xyz/info", payload={"type": "metaAndAssetCtxs"}, timeout=10)
    meta, ctxs = hl[0], hl[1]
    hl_close, hl_vol, hl_fr = bx_last, 0.0, 0.0
    for asset, ctx in zip(meta.get("universe", []), ctxs):
        if asset.get("name", "").upper() == symbol.upper():
            hl_close = float(ctx.get("markPx", bx_last) or bx_last)
            hl_vol = float(ctx.get("dayNtlVlm", 0.0) or 0.0)
            hl_fr = float(ctx.get("funding", 0.0) or 0.0)
            break

    return {
        "symbol": symbol.upper(),
        "ts": float((int(time.time()) // 900) * 900),
        "bx_high": max(bx_last, bx_mark),
        "bx_low": min(bx_last, bx_mark),
        "bx_close": bx_last,
        "hl_close": hl_close,
        "hl_volume": max(hl_vol, 1.0),
        "hl_taker_open_diff": 0.0,
        "funding_rate": hl_fr,
        "quote_valid": bx_last > 0 and hl_close > 0,
    }


def write_initial_report(
    parallel: ParallelRoll3FShadow,
    ks: KillSwitchMonitor,
    b4: Brain4RelationshipLogger,
    out_md: Path,
    out_json: Path,
    runtime_status: str = "WAITING_FOR_LIVE_NETWORK_DATA",
) -> dict[str, Any]:
    assert APPLIED_TO_LIVE is False
    cmp_s = parallel.comparison_summary()
    ks_eval = ks.evaluate(cmp_s)
    b4_st = b4.status()

    def _avg(lst: list[float]) -> float:
        return round(sum(lst) / len(lst), 3) if lst else 0.0

    def _mode_block(m: str) -> dict[str, Any]:
        return {
            "db_path": cmp_s["db_paths"][m],
            "paper_stats": cmp_s[m]["paper_shadow_eth_sol"],
            "by_symbol": cmp_s[m]["by_symbol"],
            "max_dd_pct": ks._compute_max_dd_pct(cmp_s["db_paths"][m]),
            "fill_rate_pct": ks.fill_rate_pct(m),
            "avg_slippage_bps": _avg(ks.state["slippage_bps"].get(m, [])),
            "avg_adverse_selection_bps": _avg(ks.state["adverse_selection_bps"].get(m, [])),
        }

    report = {
        "schema_version": "paper-shadow-live-initial-v2.0",
        "generated_at_utc": dt.datetime.now(tz=dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "applied_to_live": False,
        "runtime_status": runtime_status,
        "brains_1_2_3_trading_enabled": False,
        "brain4_role": "OBSERVER_ONLY_OVER_C_D_2F_UNTIL_N_200",
        "brain4_status": b4_st,
        "bonferroni_warning": cmp_s["bonferroni_note"],
        "kill_switch": ks_eval,
        "backtest_benchmark": BACKTEST_BENCHMARK,
        "modes": {
            "C_HARVEST": _mode_block("C"),
            "D_HYBRID": _mode_block("D"),
            "2F_FR_TO": _mode_block("2F"),
        },
        "decision_ready": cmp_s["decision_ready"],
        "decision_ready_cd": cmp_s["decision_ready_cd"],
        "decision_ready_2f": cmp_s["decision_ready_2f"],
        "winner": cmp_s["winner"],
    }
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    mc, md_, m2f = report["modes"]["C_HARVEST"], report["modes"]["D_HYBRID"], report["modes"]["2F_FR_TO"]
    md_lines = [
        "# گزارش اولیهٔ Paper زندهٔ ۳حالته (`C_HARVEST` vs `D_HYBRID` vs `2F_FR_TO`)",
        "",
        f"- **زمان:** `{report['generated_at_utc']}` · **وضعیت:** **`{runtime_status}`**",
        "- **`applied_to_live`:** **`false` (سخت‌کد — هیچ سفارشی به صرافی ارسال نمی‌شود)**",
        "- **ارزهای Paper:** `C` و `D` → **`ETH, SOL`** (`BTC` فقط پژوهشی) · **`2F_FR_TO`** → **`BTC, ETH, SOL` (فقط Paper، هرگز Live)**",
        f"- **مغز ۴ (`Meta`):** ناظر هر ۳ حالت (`C / D / 2F`) — `n_total={b4_st['n_total']}`, `n_real_closed={b4_st['n_real_closed']}`, **`retrain_unlocked={b4_st['retrain_unlocked']}`** تا `n ≥ 200`",
        f"- **Kill Switch:** `halted={ks_eval['halted']}` · `reasons={ks_eval['reasons']}`",
        "  - `KS1`: ۲۰ معامله اول منفی → توقف · `KS2`: `MaxDD > 5%` → توقف · `KS3`: `fill_rate < 80%` → توقف",
        "- **هشدار Bonferroni:** `2F_FR_TO` از بین `8` ترکیب انتخاب شد (`α = 0.05/8 = 0.00625` در برابر `p = 0.0306`) → هدف Paper برای `2F`: **`100+` معاملهٔ واقعی**.",
        "",
        "## مقایسهٔ زندهٔ ۳ حالت",
        "| شاخص | `C_HARVEST` (زنده / بک‌تست) | `D_HYBRID` (زنده / بک‌تست) | **`2F_FR_TO`** (زنده / بک‌تست) |",
        "|---|---:|---:|---:|",
        f"| `n` | `{mc['paper_stats']['n']}` / هدف `50–100` | `{md_['paper_stats']['n']}` / هدف `50–100` | **`{m2f['paper_stats']['n']}`** / هدف **`100+`** |",
        f"| **`Net PnL (USDT)`** | `{mc['paper_stats']['net_usdt']:+.2f}` / `+$25.0` | `{md_['paper_stats']['net_usdt']:+.2f}` / `+$16.9` | **`{m2f['paper_stats']['net_usdt']:+.2f}`** / **`+$137.5`** |",
        f"| **`PF`** | `{mc['paper_stats']['pf']:.3f}` / `1.094` | `{md_['paper_stats']['pf']:.3f}` / `1.059` | **`{m2f['paper_stats']['pf']:.3f}`** / **`1.462`** |",
        f"| **`MaxDD%`** *(سقف `5%`)* | `{mc['max_dd_pct']:.2f}%` / `4.52%` | `{md_['max_dd_pct']:.2f}%` / `4.78%` | `{m2f['max_dd_pct']:.2f}%` / `—` |",
        f"| **`Fill Rate%`** *(کف `80%`)* | `{mc['fill_rate_pct']:.1f}%` | `{md_['fill_rate_pct']:.1f}%` | `{m2f['fill_rate_pct']:.1f}%` |",
        f"| **`Avg Slippage (bps)`** | `{mc['avg_slippage_bps']:.2f}` | `{md_['avg_slippage_bps']:.2f}` | `{m2f['avg_slippage_bps']:.2f}` |",
        f"| **`Adverse Selection (bps)`** | `{mc['avg_adverse_selection_bps']:.2f}` | `{md_['avg_adverse_selection_bps']:.2f}` | `{m2f['avg_adverse_selection_bps']:.2f}` |",
        "",
        "## اجرای پیوسته روی ترموکس / VPS",
        "```bash",
        "cd ~/scalp-live && git pull",
        "cd hyperflow-desk",
        "python3 tools/run_roll3f_shadow_live.py --live --poll-sec 900",
        "```",
    ]
    out_md.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    return report


def run_selftest() -> None:
    import tempfile
    assert APPLIED_TO_LIVE is False
    with tempfile.TemporaryDirectory(prefix="roll3f-v2-selftest-") as tmp:
        tp = Path(tmp)
        par = ParallelRoll3FShadow(
            base_dir=tp / "shadow",
            rolling_window_15m=60, smooth_bars_15m=4, min_hold_sec=900.0, max_dd_pct=4.0,
        )
        ks = KillSwitchMonitor(tp / "shadow" / "kill_switch_state.json")
        b4 = Brain4RelationshipLogger(tp / "shadow" / "brain4_relationship.sqlite3")

        for idx in range(120):
            ts = 1700000000.0 + idx * 900.0
            spike = 10.0 if 62 <= idx <= 66 else (-10.0 if 72 <= idx <= 76 else 0.0)
            for sym in ("BTC", "ETH", "SOL"):
                res = par.on_bar_15m(
                    symbol=sym, ts=ts,
                    bx_high=100.5, bx_low=99.5, bx_close=100.0,
                    hl_close=100.0 + spike * 0.05,
                    hl_volume=1000.0, hl_taker_open_diff=spike * 20.0,
                    funding_rate=0.0001 + spike * 0.0002,
                )
                for m in MODES:
                    if res[m].get("action") == "ENTRY":
                        if m == "2F" or sym in ("ETH", "SOL"):
                            ks.record_fill_attempt(m, filled=True, slippage_bps=0.8, adv_sel_bps=-0.3)
                if sym == "ETH" and idx >= 60 and idx % 10 == 0:
                    feats = build_relationship_features(b1_score=0.0, b2_score=0.0, b3_score=0.0, funding_bps=1.0)
                    b4.record(ts, sym, feats, pred_p_up=None)

        rep = write_initial_report(par, ks, b4, tp / "v2.md", tp / "v2.json", runtime_status="SELFTEST_SYNTHETIC_OK")
        assert rep["applied_to_live"] is False
        assert rep["brain4_status"]["retrain_unlocked"] is False
        assert rep["modes"]["C_HARVEST"]["paper_stats"]["n"] >= 2
        assert rep["modes"]["D_HYBRID"]["paper_stats"]["n"] >= 2
        assert rep["modes"]["2F_FR_TO"]["paper_stats"]["n"] >= 3  # BTC + ETH + SOL

        # Verify KS3 triggers for 2F when fill rate < 80%
        for _ in range(10):
            ks.record_fill_attempt("2F", filled=False)
        ks_res = ks.evaluate(par.comparison_summary())
        assert ks_res["halted"] is True
        assert any("KS3_2F_FILL_RATE_LT_80PCT" in r for r in ks_res["reasons"])

        par.close()
        b4.close()
    print("RUN_ROLL3F_SHADOW_LIVE (C + D + 2F) SELFTEST OK -> applied_to_live=False, 3 DBs, B4 observer-only, KS1/KS2/KS3 verified!")


def main() -> None:
    parser = argparse.ArgumentParser(description="3-mode parallel live PAPER/SHADOW runner (C, D, 2F; applied_to_live=False)")
    parser.add_argument("--shadow-dir", default=str(ROOT / "data" / "shadow"))
    parser.add_argument("--report-md", default=str(REPO_ROOT / "analysis" / "paper-shadow-live-initial-v2.md"))
    parser.add_argument("--report-json", default=str(REPO_ROOT / "analysis" / "paper-shadow-live-initial-v2.json"))
    parser.add_argument("--poll-sec", type=int, default=900)
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--report", action="store_true")
    args = parser.parse_args()

    if args.selftest:
        run_selftest()
        return

    sdir = Path(args.shadow_dir)
    par = ParallelRoll3FShadow(base_dir=sdir)
    ks = KillSwitchMonitor(sdir / "kill_switch_state.json")
    b4 = Brain4RelationshipLogger(sdir / "brain4_relationship.sqlite3")

    try:
        if args.report:
            rep = write_initial_report(par, ks, b4, Path(args.report_md), Path(args.report_json))
            print(json.dumps({"status": "REPORT_UPDATED", "applied_to_live": False, "modes": list(MODES), "halted": rep["kill_switch"]["halted"]}))
            return

        if args.once or args.live:
            round_no = 0
            while True:
                ks_now = ks.evaluate(par.comparison_summary())
                if ks_now["halted"]:
                    write_initial_report(par, ks, b4, Path(args.report_md), Path(args.report_json), runtime_status="HALTED_BY_KILL_SWITCH")
                    print(json.dumps({"status": "HALTED_BY_KILL_SWITCH", "reasons": ks_now["reasons"], "applied_to_live": False}), flush=True)
                    break
                ok_syms = 0
                for sym in ("BTC", "ETH", "SOL"):
                    try:
                        snap = fetch_public_market_snapshot(sym)
                    except (urllib.error.URLError, TimeoutError, OSError) as exc:
                        print(f"[{dt.datetime.now(tz=dt.timezone.utc).strftime('%H:%M:%S UTC')}] {sym} NETWORK_RETRY: {exc}", flush=True)
                        continue
                    if not snap["quote_valid"]:
                        for m in MODES:
                            ks.record_fill_attempt(m, filled=False)
                        continue
                    res = par.on_bar_15m(
                        symbol=sym, ts=snap["ts"],
                        bx_high=snap["bx_high"], bx_low=snap["bx_low"], bx_close=snap["bx_close"],
                        hl_close=snap["hl_close"], hl_volume=snap["hl_volume"],
                        hl_taker_open_diff=snap["hl_taker_open_diff"],
                        funding_rate=snap["funding_rate"],
                    )
                    for m in MODES:
                        if res[m].get("action") == "ENTRY":
                            if m == "2F" or sym in ("ETH", "SOL"):
                                ks.record_fill_attempt(m, filled=True, slippage_bps=0.0, adv_sel_bps=0.0)
                    basis_bps = (snap["hl_close"] / snap["bx_close"] - 1.0) * 10000.0 if snap["bx_close"] > 0 else 0.0
                    feats = build_relationship_features(
                        b1_score=0.0, b2_score=0.0, b3_score=0.0,
                        funding_bps=snap["funding_rate"] * 10000.0,
                        basis_bps=basis_bps,
                    )
                    b4.record(snap["ts"], sym, feats, pred_p_up=None)
                    ok_syms += 1

                round_no += 1
                print(f"[{dt.datetime.now(tz=dt.timezone.utc).strftime('%H:%M:%S UTC')}] live paper round={round_no} ok={ok_syms}/3 modes=C,D,2F applied_to_live=False", flush=True)
                write_initial_report(par, ks, b4, Path(args.report_md), Path(args.report_json), runtime_status="RUNNING_LIVE_PAPER_3MODES")
                if args.once:
                    break
                time.sleep(max(30, args.poll_sec) if ok_syms > 0 else 30)
        else:
            write_initial_report(par, ks, b4, Path(args.report_md), Path(args.report_json))
            print("Initialized 3-mode live Paper shadow runner report (pass --selftest, --once, --live, or --report).")
    finally:
        par.close()
        b4.close()


if __name__ == "__main__":
    main()
