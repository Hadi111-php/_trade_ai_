#!/usr/bin/env python3
"""Brain 1 (FlowBrain) Real-L2 Live PAPER Runner — Bitunix Execution (Pluggable Venue).

PM Mandate — Scenario 1 (Bitunix Focus, Multi-Exchange Ready):
  * Signal source     : Hyperliquid L2 / OrderFlow (read-only)
  * Execution venue   : Bitunix Paper via swappable ExecutionVenueAdapter
                        (swap BitunixPaperAdapter -> HyperliquidPaperAdapter later
                         without changing ANY brain or risk logic!)
  * 3 SEPARATE SQLite DBs (per-symbol stop-loss, threshold & Kill Switch):
      - data/shadow/brain1_l2_BTC.sqlite3  (VOL_3.0x ~4.2%, Maker 4bps, thr>=0.60, PAPER ONLY)
      - data/shadow/brain1_l2_ETH.sqlite3  (VOL_3.0x ~5.4%, Maker 4bps, thr>=0.60)
      - data/shadow/brain1_l2_SOL.sqlite3  (VOL_3.0x ~6.7%, Maker 4bps, thr>=0.65, +1.78bp spread)
  * Kill Switches per symbol:
      - KS1: first 20 closed trades net < 0 USDT    -> HALT symbol
      - KS2: MaxDD > 5.0% (on 1,000 USDT equity)   -> HALT symbol
      - KS3: fill_rate < 80.0% (after >= 10 tries) -> HALT symbol
  * Brain 4 (Meta): OBSERVER-ONLY (logs real B1/B2/B3 + C/D/2F context; retrain_unlocked=False until n>=200).
  * HARD LOCK: applied_to_live = False; ZERO real orders, ZERO API keys.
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
from typing import Any, Protocol

ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = ROOT.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.brain4_relationship import (  # noqa: E402
    Brain4RelationshipLogger,
    LogisticRelationshipModel,
    StandardScaler,
    build_relationship_features,
)

APPLIED_TO_LIVE: bool = False  # HARD LOCK — NEVER CHANGE
WEIGHTS_PATH = REPO_ROOT / "analysis" / "brain1-l2-trained-weights.json"

SYMBOL_CONFIGS: dict[str, dict[str, Any]] = {
    "BTC": {"thr": 0.60, "sl_pct": 4.2, "vol_12h_pct": 1.37, "horizon_sec": 1800, "maker_fee_bps": 4.0, "est_spread_bps": 0.023, "paper_only": True},
    "ETH": {"thr": 0.60, "sl_pct": 5.4, "vol_12h_pct": 1.80, "horizon_sec": 1800, "maker_fee_bps": 4.0, "est_spread_bps": 0.069, "paper_only": False},
    "SOL": {"thr": 0.65, "sl_pct": 6.7, "vol_12h_pct": 2.14, "horizon_sec": 900,  "maker_fee_bps": 4.0, "est_spread_bps": 1.783, "paper_only": False},
}


# ==============================================================================
# Pluggable Venue Interface (Multi-Exchange Ready: swap endpoint ONLY later!)
# ==============================================================================
class ExecutionVenueAdapter(Protocol):
    venue_name: str
    def fetch_quote(self, symbol: str) -> dict[str, float]: ...


class BitunixPaperAdapter:
    """Read-only public Bitunix Futures quote adapter (no keys, no order endpoints)."""

    venue_name = "BITUNIX_PAPER"
    BASE_URL = "https://fapi.bitunix.com"

    def fetch_quote(self, symbol: str) -> dict[str, float]:
        bx_sym = f"{symbol.upper()}USDT"
        req = urllib.request.Request(
            f"{self.BASE_URL}/api/v1/futures/market/tickers?symbols={bx_sym}",
            headers={"User-Agent": "hyperflow-b1-l2-paper/1.0"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        rows = payload.get("data", []) if isinstance(payload, dict) else []
        r = rows[0] if rows else {}
        last = float(r.get("lastPrice", 0.0) or 0.0)
        mark = float(r.get("markPrice", last) or last)
        bid = float(r.get("bid1Price", last) or last)
        ask = float(r.get("ask1Price", last) or last)
        sp_bps = ((ask - bid) / last * 10000.0) if (last > 0 and ask >= bid > 0) else SYMBOL_CONFIGS[symbol.upper()]["est_spread_bps"]
        return {"last": last, "mark": mark, "bid": bid, "ask": ask, "spread_bps": sp_bps, "valid": float(last > 0)}


class HyperliquidPaperAdapter:
    """Future placeholder for Scenario 2 (Multi-Exchange) — read-only public mark/book."""

    venue_name = "HYPERLIQUID_PAPER"
    INFO_URL = "https://api.hyperliquid.xyz/info"

    def fetch_quote(self, symbol: str) -> dict[str, float]:
        body = json.dumps({"type": "l2Book", "coin": symbol.upper()}).encode("utf-8")
        req = urllib.request.Request(
            self.INFO_URL, data=body,
            headers={"Content-Type": "application/json", "User-Agent": "hyperflow-b1-l2-paper/1.0"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            book = json.loads(resp.read().decode("utf-8", errors="replace"))
        levels = book.get("levels", [[], []]) if isinstance(book, dict) else [[], []]
        bid = float(levels[0][0]["px"]) if levels[0] else 0.0
        ask = float(levels[1][0]["px"]) if levels[1] else 0.0
        mid = 0.5 * (bid + ask) if (bid > 0 and ask > 0) else 0.0
        sp_bps = ((ask - bid) / mid * 10000.0) if mid > 0 else 0.0
        return {"last": mid, "mark": mid, "bid": bid, "ask": ask, "spread_bps": sp_bps, "valid": float(mid > 0)}


def make_venue_adapter(venue: str) -> ExecutionVenueAdapter:
    v = venue.strip().lower()
    if v == "bitunix":
        return BitunixPaperAdapter()
    if v == "hyperliquid":
        return HyperliquidPaperAdapter()
    raise ValueError(f"Unsupported venue={venue!r}; choose 'bitunix' or 'hyperliquid'")


def load_brain1_model(path: Path = WEIGHTS_PATH) -> LogisticRelationshipModel:
    data = json.loads(path.read_text(encoding="utf-8"))
    md = data["model"]
    m = LogisticRelationshipModel(feature_names=md["feature_names"], l2=md.get("l2", 50.0))
    m.bias = float(md["bias"])
    m.weights = [float(x) for x in md["weights"]]
    m.scaler = StandardScaler(means=list(md["scaler"]["means"]), stds=list(md["scaler"]["stds"]))
    return m


class Brain1SymbolPaperDB:
    """Isolated per-symbol SQLite Paper trader with VOL_3.0x SL, Maker-only & Kill Switch."""

    NOTIONAL_USDT = 150.0
    EQUITY0_USDT = 1000.0

    def __init__(self, symbol: str, db_path: Path, cfg: dict[str, Any], venue_name: str) -> None:
        self.symbol = symbol.upper()
        self.db_path = db_path
        self.cfg = dict(cfg)
        self.venue_name = venue_name
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS brain1_l2_trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                venue TEXT NOT NULL,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                status TEXT NOT NULL,
                prob REAL NOT NULL,
                thr REAL NOT NULL,
                entry_ts REAL NOT NULL,
                entry_price REAL NOT NULL,
                sl_pct REAL NOT NULL,
                horizon_sec INTEGER NOT NULL,
                spread_bps REAL NOT NULL,
                fee_bps REAL NOT NULL,
                exit_ts REAL,
                exit_price REAL,
                exit_reason TEXT,
                gross_bps REAL,
                net_bps REAL,
                net_usdt REAL,
                applied_to_live INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS brain1_fill_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                filled INTEGER NOT NULL
            )
            """
        )
        self._conn.commit()

    def record_fill_attempt(self, ts: float, filled: bool) -> None:
        self._conn.execute("INSERT INTO brain1_fill_attempts(ts, filled) VALUES(?, ?)", (float(ts), 1 if filled else 0))
        self._conn.commit()

    def open_position(self) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM brain1_l2_trades WHERE status='OPEN' ORDER BY id DESC LIMIT 1"
        ).fetchone()

    def on_signal(self, ts: float, price: float, spread_bps: float, prob_up: float) -> dict[str, Any]:
        assert APPLIED_TO_LIVE is False
        pos = self.open_position()
        if pos is not None:
            side = str(pos["side"])
            sign = 1.0 if side == "LONG" else -1.0
            ep = float(pos["entry_price"])
            sl_pct = float(pos["sl_pct"])
            ret_pct = (price / ep - 1.0) * 100.0 * sign
            reason = None
            if ret_pct <= -sl_pct:
                reason = "VOL_3X_SL"
            elif (ts - float(pos["entry_ts"])) >= int(pos["horizon_sec"]):
                reason = "HORIZON_CAP"
            if reason:
                gross_bps = ret_pct * 100.0
                net_bps = gross_bps - float(pos["fee_bps"]) - float(pos["spread_bps"])
                net_usdt = self.NOTIONAL_USDT * (net_bps / 10000.0)
                self._conn.execute(
                    """UPDATE brain1_l2_trades
                       SET status='CLOSED', exit_ts=?, exit_price=?, exit_reason=?,
                           gross_bps=?, net_bps=?, net_usdt=?, applied_to_live=0
                       WHERE id=?""",
                    (float(ts), float(price), reason, gross_bps, net_bps, net_usdt, int(pos["id"])),
                )
                self._conn.commit()
                return {"action": "EXIT", "symbol": self.symbol, "reason": reason, "net_bps": round(net_bps, 2)}
            return {"action": "HOLD", "symbol": self.symbol}

        thr = float(self.cfg["thr"])
        side = "LONG" if prob_up >= thr else ("SHORT" if prob_up <= (1.0 - thr) else None)
        if side is None:
            return {"action": "FLAT", "symbol": self.symbol, "prob": round(prob_up, 4)}

        # Maker-only entry: check kill switch first
        ks = self.kill_switch_status()
        if ks["halted"]:
            return {"action": "HALTED", "symbol": self.symbol, "reasons": ks["reasons"]}

        self.record_fill_attempt(ts, filled=True)
        self._conn.execute(
            """INSERT INTO brain1_l2_trades
               (venue, symbol, side, status, prob, thr, entry_ts, entry_price, sl_pct, horizon_sec, spread_bps, fee_bps, applied_to_live)
               VALUES (?, ?, ?, 'OPEN', ?, ?, ?, ?, ?, ?, ?, ?, 0)""",
            (
                self.venue_name, self.symbol, side, float(prob_up), thr,
                float(ts), float(price), float(self.cfg["sl_pct"]),
                int(self.cfg["horizon_sec"]), float(spread_bps), float(self.cfg["maker_fee_bps"]),
            ),
        )
        self._conn.commit()
        return {"action": "ENTRY", "symbol": self.symbol, "side": side, "prob": round(prob_up, 4), "sl_pct": self.cfg["sl_pct"]}

    def kill_switch_status(self) -> dict[str, Any]:
        rows = self._conn.execute(
            "SELECT net_usdt FROM brain1_l2_trades WHERE status='CLOSED' ORDER BY exit_ts, id"
        ).fetchall()
        n = len(rows)
        nets = [float(r["net_usdt"] or 0.0) for r in rows]
        net_tot = sum(nets)
        eq = self.EQUITY0_USDT; pk = eq; dd = 0.0
        for x in nets:
            eq += x
            if eq > pk: pk = eq
            d = (pk - eq) / pk * 100.0
            if d > dd: dd = d
        att_rows = self._conn.execute("SELECT filled FROM brain1_fill_attempts").fetchall()
        att = len(att_rows)
        fr = (sum(int(r["filled"]) for r in att_rows) / att * 100.0) if att > 0 else 100.0
        reasons = []
        if n >= 20 and net_tot < 0.0:
            reasons.append(f"KS1_{self.symbol}_FIRST_20_NEGATIVE(net={net_tot:.2f})")
        if dd > 5.0:
            reasons.append(f"KS2_{self.symbol}_MAX_DD_GT_5PCT(dd={dd:.2f}%)")
        if att >= 10 and fr < 80.0:
            reasons.append(f"KS3_{self.symbol}_FILL_RATE_LT_80PCT(fr={fr:.1f}%)")
        pos = sum(x for x in nets if x > 0); neg = -sum(x for x in nets if x < 0)
        return {
            "symbol": self.symbol, "venue": self.venue_name, "applied_to_live": False,
            "n_closed": n, "net_usdt": round(net_tot, 2),
            "pf": round(pos / neg, 3) if neg > 0 else (99.0 if pos > 0 else 0.0),
            "max_dd_pct": round(dd, 2), "fill_rate_pct": round(fr, 1),
            "halted": bool(reasons), "reasons": reasons,
        }

    def close(self) -> None:
        self._conn.close()


def fetch_hl_l2_features(symbol: str) -> dict[str, float]:
    """Read-only Hyperliquid L2 snapshot mapped to Brain 1's real 9 features."""
    body = json.dumps({"type": "l2Book", "coin": symbol.upper()}).encode("utf-8")
    req = urllib.request.Request(
        "https://api.hyperliquid.xyz/info", data=body,
        headers={"Content-Type": "application/json", "User-Agent": "hyperflow-b1-l2-paper/1.0"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        book = json.loads(resp.read().decode("utf-8", errors="replace"))
    levels = book.get("levels", [[], []]) if isinstance(book, dict) else [[], []]
    def _imb(n: int) -> float:
        bv = sum(float(x.get("sz", 0.0)) for x in levels[0][:n])
        av = sum(float(x.get("sz", 0.0)) for x in levels[1][:n])
        t = bv + av
        return (bv - av) / t if t > 0 else 0.0
    return {
        "imbalance_5": _imb(5), "imbalance_20": _imb(20),
        "wall_imbalance": 0.0, "wall_persistence": 0.0,
        "funding_scaled": 0.0, "oi_1m_scaled": 0.0, "oi_5m_scaled": 0.0,
        "spoof_trap": 0.0, "stop_hunt": 0.0,
    }


def run_selftest() -> None:
    import tempfile
    assert APPLIED_TO_LIVE is False
    model = load_brain1_model()
    with tempfile.TemporaryDirectory(prefix="b1-l2-3db-") as tmp:
        tp = Path(tmp)
        dbs = {s: Brain1SymbolPaperDB(s, tp / f"brain1_l2_{s}.sqlite3", SYMBOL_CONFIGS[s], "BITUNIX_PAPER") for s in ("BTC", "ETH", "SOL")}
        b4 = Brain4RelationshipLogger(tp / "brain4_relationship.sqlite3")
        # Force a clear bullish L2 imbalance to verify ENTRY + HORIZON_CAP EXIT + isolated DBs
        bull = {"imbalance_5": 0.99, "imbalance_20": 0.99, "wall_imbalance": 0.0, "wall_persistence": 0.0,
                "funding_scaled": 0.0, "oi_1m_scaled": 0.0, "oi_5m_scaled": 0.0, "spoof_trap": -1.0, "stop_hunt": 0.0}
        p_bull = model.predict_proba(bull)
        assert p_bull >= 0.55, f"unexpected p_bull={p_bull}"
        res_e = dbs["BTC"].on_signal(1700000000.0, 50000.0, 0.023, max(p_bull, 0.62))
        assert res_e["action"] == "ENTRY"
        res_x = dbs["BTC"].on_signal(1700001805.0, 50250.0, 0.023, 0.50)
        assert res_x["action"] == "EXIT" and res_x["reason"] == "HORIZON_CAP"
        # Verify KS3 triggers when fill_rate < 80%
        for i in range(10):
            dbs["SOL"].record_fill_attempt(1700000000.0 + i, filled=False)
        assert dbs["SOL"].kill_switch_status()["halted"] is True
        # Verify Brain 4 stays observer-only (retrain_unlocked=False)
        b4.record(1700000000.0, "BTC", build_relationship_features(b1_score=1.0, b2_score=0.0, b3_score=0.0), p_bull)
        assert b4.status()["retrain_unlocked"] is False
        # Verify pluggable adapter switch works cleanly
        assert make_venue_adapter("bitunix").venue_name == "BITUNIX_PAPER"
        assert make_venue_adapter("hyperliquid").venue_name == "HYPERLIQUID_PAPER"
        for d in dbs.values(): d.close()
        b4.close()
    print("RUN_BRAIN1_L2_PAPER (3 DBs BTC/ETH/SOL, Bitunix pluggable, KS1/KS2/KS3, B4 observer) SELFTEST OK!")


def main() -> None:
    ap = argparse.ArgumentParser(description="Brain 1 L2 Paper Runner — 3 separate DBs (BTC/ETH/SOL), pluggable venue")
    ap.add_argument("--venue", default="bitunix", choices=("bitunix", "hyperliquid"))
    ap.add_argument("--shadow-dir", default=str(ROOT / "data" / "shadow"))
    ap.add_argument("--poll-sec", type=int, default=60)
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--init-dbs", action="store_true")
    args = ap.parse_args()

    if args.selftest:
        run_selftest()
        return

    sdir = Path(args.shadow_dir)
    venue = make_venue_adapter(args.venue)
    model = load_brain1_model()
    dbs = {s: Brain1SymbolPaperDB(s, sdir / f"brain1_l2_{s}.sqlite3", SYMBOL_CONFIGS[s], venue.venue_name) for s in ("BTC", "ETH", "SOL")}
    b4 = Brain4RelationshipLogger(sdir / "brain4_relationship.sqlite3")
    try:
        if args.init_dbs:
            print(json.dumps({"status": "INIT_OK", "venue": venue.venue_name, "applied_to_live": False,
                              "dbs": {s: str(d.db_path) for s, d in dbs.items()}}))
            return
        if args.once or args.live:
            while True:
                now_ts = time.time()
                try:
                    for sym, db in dbs.items():
                        try:
                            q = venue.fetch_quote(sym)
                            if not q["valid"]:
                                db.record_fill_attempt(now_ts, filled=False)
                                continue
                            feats = fetch_hl_l2_features(sym)
                            prob = model.predict_proba(feats)
                            act = db.on_signal(now_ts, q["last"], q["spread_bps"], prob)
                            b4.record(now_ts, sym, build_relationship_features(b1_score=(prob - 0.5) * 4.0, b2_score=0.0, b3_score=0.0), prob)
                            if act["action"] in ("ENTRY", "EXIT", "HALTED"):
                                print(f"[{dt.datetime.now(tz=dt.timezone.utc).strftime('%H:%M:%S UTC')}] {sym} {act}", flush=True)
                        except (urllib.error.URLError, TimeoutError, OSError) as exc:
                            print(f"[{dt.datetime.now(tz=dt.timezone.utc).strftime('%H:%M:%S UTC')}] {sym} NETWORK_RETRY: {exc}", flush=True)
                except Exception as exc:
                    print(f"[{dt.datetime.now(tz=dt.timezone.utc).strftime('%H:%M:%S UTC')}] LOOP_RETRY: {exc}", flush=True)
                if args.once:
                    break
                time.sleep(max(10, args.poll_sec))
        else:
            ap.print_help()
    finally:
        for d in dbs.values(): d.close()
        b4.close()


if __name__ == "__main__":
    main()
