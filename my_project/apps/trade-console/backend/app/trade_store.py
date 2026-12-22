"""خواندن نتایج: معاملات مجازی، کیف‌پول‌ها، checkpoint ها (JSON، نه pkl)."""
from __future__ import annotations

import json
import os

from . import config_store
from .data_store import research_root

BRAINS = ("brain1_bybit", "brain2_bitunix")


def _load(rel: str) -> dict:
    p = os.path.join(research_root(), rel)
    if not os.path.exists(p):
        raise FileNotFoundError(rel)
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def paper_trades(brain: str) -> dict:
    if brain not in BRAINS:
        raise ValueError("مغز نامعتبر")
    d = _load(f"reports/paper_trades_{brain}_v1.json")
    d["trades"] = [{**t, "id": f"{brain}-{i}"} for i, t in enumerate(d["trades"])]
    return d


def wallets() -> dict:
    cfg = config_store.load()["wallets"]
    rep = _load("reports/brain_wallets_v1.json")
    out = {}
    for b in BRAINS:
        w = rep["brains"][b]
        out[b] = {"config": cfg[b], "result": {k: w.get(k) for k in (
            "final_equity", "net_pnl", "return_pct", "trades", "win_rate", "profit_factor",
            "fees_total", "gross_pnl_total", "max_drawdown_pct", "exit_reasons")}}
    out["_provenance"] = rep.get("provenance")
    out["_splits"] = rep.get("splits")
    return out


def checkpoints() -> list[dict]:
    out = []
    for b in BRAINS:
        ck = _load(f"checkpoints/{b}_v1.json")
        out.append({
            "brain": b, "exchange": ck["exchange"], "status": ck["status"],
            "live_trading": ck["live_trading"], "provenance": ck["provenance"],
            "threshold": ck["threshold"], "data_sha256": ck["data"]["sha256"],
            "bars": ck["data"]["bars"], "created_at": ck["created_at"],
            "oos": ck["oos_decision_metrics"], "wallet_sim": {k: ck["wallet_sim"].get(k) for k in (
                "trades", "net_pnl", "fees_total", "max_drawdown_pct")},
            "format": "json",
        })
    return out


def dashboard() -> dict:
    cfg = config_store.load()
    return {
        "mode": "PAPER",
        "paper_status": "PAPER ACTIVE",
        "live_status": "LIVE DISABLED" if not cfg["live"]["enabled"] else "LIVE ENABLED",
        "kill_switch": cfg["live"]["kill_switch"],
        "wallets": wallets(),
        "checkpoints": checkpoints(),
    }
