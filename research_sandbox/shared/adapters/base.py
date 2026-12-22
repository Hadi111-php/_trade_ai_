"""رابط مشترک صرافی‌ها (فقط داده‌ی عمومی؛ بدون کلید، بدون سفارش).

هر متد که صرافی برای آن قابلیت تأییدشده ندارد، NotSupported می‌دهد.
هیچ‌وقت داده‌ی جایگزین یا ساختگی برنمی‌گرداند.
"""
from __future__ import annotations

from typing import List, Optional

from ..candles import Candle


class AdapterError(RuntimeError):
    """خطای صرافی یا پاسخ نامعتبر؛ همیشه صریح گزارش می‌شود."""


class NotSupported(AdapterError):
    """قابلیت برای این صرافی تأیید نشده است."""


class MarketDataAdapter:
    name: str = "base"

    def klines(self, symbol: str, interval: str, start_ms: int, end_ms: int) -> List[Candle]:
        raise NotSupported(f"{self.name}: klines پیاده‌سازی نشده")

    def funding_history(self, symbol: str, start_ms: int, end_ms: int) -> List[dict]:
        raise NotSupported(f"{self.name}: funding_history تأیید نشده")

    def open_interest_history(self, symbol: str, interval: str, start_ms: int,
                              end_ms: int) -> List[dict]:
        raise NotSupported(f"{self.name}: open_interest_history تأیید نشده")


def check_window(start_ms: int, end_ms: int) -> None:
    if start_ms >= end_ms:
        raise AdapterError("بازهٔ زمانی نامعتبر: start باید کوچک‌تر از end باشد")


def require_unique(values: List[int]) -> None:
    if len(values) != len(set(values)):
        raise AdapterError("ردیف‌های تکراری در پاسخ صرافی")


def optional_ms(value) -> Optional[int]:
    if value in (None, ""):
        return None
    return int(value)
