"""احراز هویت API و تعیین آدرس bind — بدون Flask (قابل تست در selftest).

قاعده‌ها:
- SCALPLAB_API_TOKEN تنظیم شده باشد: درخواست بدون توکن معتبر → 401.
  توکن از هدر `X-API-Token` یا `Authorization: Bearer <token>` خوانده می‌شود.
  مقایسه با `hmac.compare_digest` (بدون نشت زمانی).
- تنظیم نشده باشد: فقط درخواست‌های loopback پذیرفته می‌شوند (غیر از آن → 403)،
  و سرور هم روی 127.0.0.1 bind می‌شود.
"""
from __future__ import annotations

import hmac
import ipaddress
from typing import Mapping, Optional, Tuple

TOKEN_ENV = "SCALPLAB_API_TOKEN"
TOKEN_HEADER = "X-API-Token"


def bind_host(token: str) -> str:
    """بدون توکن فقط loopback؛ با توکن روی همه اینترفیس‌ها (برای دسترسی از گوشی/شبکه)."""
    return "0.0.0.0" if token else "127.0.0.1"


def is_loopback(addr: Optional[str]) -> bool:
    try:
        return ipaddress.ip_address(addr or "").is_loopback
    except ValueError:
        return False


def extract_token(headers: Mapping[str, str]) -> Optional[str]:
    direct = (headers.get(TOKEN_HEADER) or "").strip()
    if direct:
        return direct
    auth = (headers.get("Authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip() or None
    return None


def check_request(headers: Mapping[str, str], remote_addr: Optional[str],
                  expected_token: str) -> Optional[Tuple[int, str]]:
    """None یعنی مجاز؛ در غیر این صورت (کد HTTP، پیام)."""
    if not expected_token:
        if is_loopback(remote_addr):
            return None
        return 403, "forbidden: API token not configured; loopback only"
    token = extract_token(headers)
    if not token:
        return 401, "unauthorized: missing token"
    if not hmac.compare_digest(token.encode(), expected_token.encode()):
        return 401, "unauthorized: invalid token"
    return None
