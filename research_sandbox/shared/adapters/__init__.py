"""آداپترهای صرافی (فقط Bybit و Bitunix، فقط فیوچرز، فقط داده‌ی عمومی)."""
from .base import AdapterError, MarketDataAdapter, NotSupported
from .bybit import BybitAdapter
from .bitunix import BitunixAdapter


def build(name: str, exchange_cfg: dict):
    """ساخت آداپتر از بخش exchanges در configs/research.json."""
    if name == "bybit":
        return BybitAdapter(base_url=exchange_cfg["base_url"], category=exchange_cfg["category"],
                            kline_limit=exchange_cfg["kline_limit"],
                            funding_limit=exchange_cfg.get("funding_limit", 200),
                            oi_limit=exchange_cfg.get("open_interest_limit", 200))
    if name == "bitunix":
        return BitunixAdapter(base_url=exchange_cfg["base_url"],
                              kline_limit=exchange_cfg["kline_limit"],
                              funding_limit=exchange_cfg.get("funding_limit", 200))
    raise AdapterError(f"صرافی ناشناخته یا غیرمجاز: {name}")


__all__ = ["AdapterError", "MarketDataAdapter", "NotSupported", "BybitAdapter",
           "BitunixAdapter", "build"]
