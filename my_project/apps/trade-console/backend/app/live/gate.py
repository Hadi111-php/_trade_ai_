"""دروازه‌ی ترید واقعی. همه‌ی شرط‌ها باید هم‌زمان برقرار باشند؛ یک فلگ تنها کافی نیست.

۱) settings.live.enabled = true   (از API قابل تغییر نیست)
۲) kill_switch = false
۳) تیکت مجوز: فایل logs/tickets/<ticket>.json با approver، scope=live_trading،
   انقضای آینده، و hash درست؛ و همان ticket در settings ثبت شده باشد
۴) کلیدهای API فقط از متغیر محیطی (هرگز در repo) و با سطح دسترسی حداقلی
۵) تأیید صریح روی هر سفارش: confirm = "SEND LIVE ORDER"
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone

from .. import config_store

TICKET_DIR = os.path.join(config_store.ROOT, "logs", "tickets")
CONFIRM_TEXT = "SEND LIVE ORDER"


def _ticket_ok(ticket_id: str | None) -> tuple[bool, str]:
    if not ticket_id:
        return False, "تیکت مجوز ثبت نشده است"
    path = os.path.join(TICKET_DIR, f"{os.path.basename(ticket_id)}.json")
    if not os.path.exists(path):
        return False, "فایل تیکت پیدا نشد"
    with open(path, encoding="utf-8") as f:
        t = json.load(f)
    if t.get("scope") != "live_trading":
        return False, "scope تیکت live_trading نیست"
    if not t.get("approver"):
        return False, "تأییدکننده در تیکت ثبت نشده"
    try:
        until = datetime.fromisoformat(t["valid_until"].replace("Z", "+00:00"))
    except (KeyError, ValueError):
        return False, "valid_until نامعتبر"
    if until <= datetime.now(timezone.utc):
        return False, "تیکت منقضی شده است"
    body = json.dumps({k: v for k, v in t.items() if k != "sha256"}, sort_keys=True, ensure_ascii=False)
    if hashlib.sha256(body.encode("utf-8")).hexdigest() != t.get("sha256"):
        return False, "hash تیکت با محتوا همخوان نیست"
    return True, "ok"


def status() -> dict:
    cfg = config_store.load()["live"]
    reasons = []
    if not cfg["enabled"]:
        reasons.append("live.enabled=false")
    if cfg["kill_switch"]:
        reasons.append("kill switch روشن است")
    t_ok, t_msg = _ticket_ok(cfg.get("authorization_ticket"))
    if not t_ok:
        reasons.append(t_msg)
    keys = bool(os.environ.get("BITUNIX_API_KEY") and os.environ.get("BITUNIX_API_SECRET"))
    if not keys:
        reasons.append("کلید API در محیط تنظیم نشده")
    return {"allowed": not reasons, "reasons": reasons, "ticket_valid": t_ok, "keys_present": keys}
