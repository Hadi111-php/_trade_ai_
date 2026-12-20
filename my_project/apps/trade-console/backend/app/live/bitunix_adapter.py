"""آداپتر Bitunix: ساخت و امضای درخواست. ارسال فقط پشت gate انجام می‌شود (در orders.py).

مستندات تأییدشده:
- POST /api/v1/futures/trade/place_order  (symbol, qty, price, side, tradeSide, orderType, effect, tpPrice, slPrice, ...)
- امضا: digest = SHA256(nonce + timestamp + api-key + queryParams + body)،  sign = SHA256(digest + secretKey)
  body باید دقیقاً همان رشته‌ی ارسالی باشد (بدون فاصله).
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import time

BASE = "https://fapi.bitunix.com"
PLACE_PATH = "/api/v1/futures/trade/place_order"


def sha256_hex(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def build_place_order(o: dict) -> dict:
    """بدنهٔ place_order. tradeSide=OPEN چون این کنسول فعلاً فقط ورود می‌سازد."""
    body = {
        "symbol": o["symbol"], "side": o["side"], "tradeSide": "OPEN",
        "orderType": o["order_type"], "qty": str(o["qty"]),
        "tpPrice": str(o["tp"]), "tpStopType": "MARK_PRICE", "tpOrderType": "MARKET",
        "slPrice": str(o["sl"]), "slStopType": "MARK_PRICE", "slOrderType": "MARKET",
        "reduceOnly": False,
    }
    if o["order_type"] == "LIMIT":
        body["price"] = str(o["price"])
        body["effect"] = o.get("effect", "GTC")
    return body


def sign_request(body_str: str, query: str = "", api_key: str = "", secret: str = "",
                 nonce: str | None = None, timestamp_ms: int | None = None) -> dict:
    nonce = nonce or secrets.token_hex(8)  # ۶۴ بیت
    ts = str(timestamp_ms if timestamp_ms is not None else int(time.time() * 1000))
    digest = sha256_hex(nonce + ts + api_key + query + body_str)
    sign = sha256_hex(digest + secret)
    return {"api-key": api_key, "nonce": nonce, "timestamp": ts, "sign": sign,
            "language": "en-US", "Content-Type": "application/json"}


def prepare(o: dict) -> dict:
    """درخواست امضاشده بدون ارسال. کلیدها فقط از محیط خوانده می‌شوند و در خروجی/لاگ نمی‌آیند."""
    key = os.environ.get("BITUNIX_API_KEY", "")
    secret = os.environ.get("BITUNIX_API_SECRET", "")
    body_str = json.dumps(build_place_order(o), separators=(",", ":"), ensure_ascii=False)
    headers = sign_request(body_str, "", key, secret)
    headers.pop("api-key", None)  # کلید در لاگ/خروجی نمی‌آید
    headers.pop("sign", None)
    return {"url": BASE + PLACE_PATH, "body": body_str, "headers_keys": sorted(headers)}
