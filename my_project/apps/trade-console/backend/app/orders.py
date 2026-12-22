"""سفارش‌ها: پیش‌نمایش ریسک، ثبت مجازی (PAPER) و مسیر live که فقط پشت gate است."""
from __future__ import annotations

import json
import os

from . import audit, config_store
from .live import bitunix_adapter, gate
from .live.risk import OrderIn, check

ORDERS_PATH = os.path.join(config_store.ROOT, "logs", "orders_paper.jsonl")
FIELDS = ("symbol", "side", "order_type", "qty", "price", "sl", "tp", "leverage", "margin_mode", "effect")


class LiveBlocked(PermissionError):
    pass


def _order(d: dict) -> OrderIn:
    f = lambda k: None if d.get(k) in (None, "") else float(d[k])  # noqa: E731
    return OrderIn(symbol=d["symbol"], side=d["side"], order_type=d["order_type"], qty=float(d["qty"]),
                   price=float(d["price"]), sl=f("sl"), tp=f("tp"), leverage=float(d["leverage"]),
                   margin_mode=d["margin_mode"], effect=d.get("effect") or "GTC")


def _wallet(d: dict) -> dict:
    cfg = config_store.load()["wallets"]
    brain = d.get("brain", "brain2_bitunix")
    if brain not in cfg:
        raise ValueError("کیف‌پول نامعتبر")
    if cfg[brain]["exchange"] != "bitunix":
        raise ValueError("سفارش دستی فقط روی Bitunix (هدف) است")
    return cfg[brain]


def preview(d: dict) -> dict:
    r = check(_order(d), _wallet(d))
    return {"ok": r.ok, "errors": r.errors, "notional": round(r.notional, 4), "margin": round(r.margin, 4),
            "risk_amount": round(r.risk_amount, 4), "risk_pct": round(r.risk_pct, 4),
            "max_risk_amount": round(r.max_risk_amount, 4), "mode": "PAPER"}


def record_paper(d: dict) -> dict:
    """سفارش مجازی: فقط ثبت و ممیزی. اجرا روی کیف‌پول مجازی در فاز بعد انجام می‌شود."""
    p = preview(d)
    if not p["ok"]:
        raise ValueError("؛ ".join(p["errors"]))
    rec = {"mode": "PAPER", "virtual": True, "status": "PAPER_RECORDED",
           "brain": d.get("brain", "brain2_bitunix"), **{k: d.get(k) for k in FIELDS},
           "risk_amount": p["risk_amount"], "notional": p["notional"]}
    ev = audit.append("PAPER_ORDER_RECORDED", rec)
    rec["id"] = ev["hash"][:16]
    rec["ts"] = ev["body"]["ts"]
    rec["audit_hash"] = ev["hash"]
    os.makedirs(os.path.dirname(ORDERS_PATH), exist_ok=True)
    with open(ORDERS_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")
    return rec


def list_paper() -> list[dict]:
    if not os.path.exists(ORDERS_PATH):
        return []
    with open(ORDERS_PATH, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def submit_live(d: dict) -> dict:
    """مسیر ترید واقعی. بدون همه‌ی شرط‌ها هیچ درخواستی ساخته یا ارسال نمی‌شود."""
    st = gate.status()
    if d.get("confirm") != gate.CONFIRM_TEXT:
        audit.append("LIVE_ORDER_REJECTED", {"reason": "confirm_missing"})
        raise LiveBlocked("تأیید صریح سفارش واقعی ارسال نشده است")
    if not st["allowed"]:
        audit.append("LIVE_ORDER_REJECTED", {"reasons": st["reasons"]})
        raise LiveBlocked("ترید واقعی غیرفعال است: " + "؛ ".join(st["reasons"]))
    p = preview(d)
    if not p["ok"]:
        audit.append("LIVE_ORDER_REJECTED", {"reasons": p["errors"]})
        raise LiveBlocked("؛ ".join(p["errors"]))
    prepared = bitunix_adapter.prepare(d)
    audit.append("LIVE_ORDER_PREPARED_NOT_SENT", {"url": prepared["url"], "symbol": d["symbol"]})
    raise LiveBlocked("ارسال واقعی هنوز فعال نشده است؛ فقط آماده‌سازی و ممیزی انجام شد")
