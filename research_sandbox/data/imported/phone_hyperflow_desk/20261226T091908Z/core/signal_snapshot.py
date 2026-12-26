"""Signal-time market snapshot — «قیمت‌ها در لحظه کشف سیگنال».

WHY (دلیل): برای اینکه سیستم بعداً یاد بگیرد سیگنال‌های بُرنده در لحظه کشف
«چه ویژگی‌هایی» داشتند (و برعکس)، هنگام صدور هر سیگنال یک snapshot کامل از
وضعیت بازار گرفته می‌شود: قیمت‌ها، اسپرد، عمق دفتر، حجم، فاندینگ، OI،
ریسک‌فلگ‌ها، وضعیت تأیید مغز سوم و امتیاز کالیبره‌شده‌اش.

همه مقادیر «واقعی» از همان تیک بازار ثبت می‌شوند؛ اگر مقداری در دسترس نباشد
NULL می‌ماند (هرگز تخمین/ساختگی ثبت نمی‌کنیم) و برچسب quality همان را می‌گوید.
"""

from __future__ import annotations

import math
from typing import Any


def _num(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _depth_sum(levels: Any) -> float | None:
    """مجموع اندازه چند سطح اول دفتر (لیست [price, size] یا dict)."""
    if not isinstance(levels, (list, tuple)) or not levels:
        return None
    total = 0.0
    seen = False
    for level in levels[:5]:
        if isinstance(level, (list, tuple)) and len(level) >= 2:
            size = _num(level[1])
        elif isinstance(level, dict):
            size = _num(level.get("size"))
        else:
            size = None
        if size is not None:
            total += abs(size)
            seen = True
    return total if seen else None


def build_signal_snapshot(
    snapshot: dict[str, Any],
    prediction: dict[str, Any],
    brain_id: str,
    *,
    brain_c_latest: dict[str, Any] | None = None,
    calibrated_conf: float | None = None,
) -> dict[str, Any]:
    """ساخت snapshot ذخیره‌شدنی برای لحظه کشف سیگنال.

    ورودی: تیک بازار فعلی، پیش‌بینی مغز، شناسه مغز، و (اختیاری) آخرین خروجی
    مغز سوم و امتیاز کالیبره‌شده. خروجی دیکشنری JSON-پذیر با فیلد quality.
    """
    price = _num(snapshot.get("mark_price") or snapshot.get("mid"))
    bid = _num(snapshot.get("best_bid"))
    ask = _num(snapshot.get("best_ask"))
    spread_pct = None
    if bid is not None and ask is not None and bid > 0 and ask > 0 and ask >= bid:
        spread_pct = (ask - bid) / bid * 100.0

    bc = brain_c_latest if isinstance(brain_c_latest, dict) else {}
    bc_conf = bc.get("confirmation") or {}
    bc_ob = bc.get("orderbook") or {}
    bc_x = bc.get("cross_exchange") or {}

    features = prediction.get("features") if isinstance(prediction.get("features"), dict) else {}
    quality = "REALTIME" if price is not None else "INCOMPLETE"
    if bc.get("data_quality") in ("STALE", "INVALID"):
        quality = "BRAIN_C_" + str(bc.get("data_quality"))

    return {
        "ts": _num(snapshot.get("ts")),
        "symbol": str(snapshot.get("symbol", "")).upper(),
        "brain_id": str(brain_id),
        "quality": quality,
        "source": str(snapshot.get("source", "")),
        # ---- قیمت‌ها در لحظه کشف ----
        "price": price,
        "mark_price": _num(snapshot.get("mark_price")),
        "mid": _num(snapshot.get("mid")),
        "last": _num(snapshot.get("last_price") or snapshot.get("last")),
        "best_bid": bid,
        "best_ask": ask,
        "spread_pct": spread_pct,
        "price_change_1m_pct": _num(snapshot.get("price_change_1m_pct")),
        # ---- دفتر سفارش / حجم ----
        "bid_depth_top5": _depth_sum(snapshot.get("bids") or snapshot.get("bid_levels")),
        "ask_depth_top5": _depth_sum(snapshot.get("asks") or snapshot.get("ask_levels")),
        "buy_volume": _num(snapshot.get("buy_volume")),
        "sell_volume": _num(snapshot.get("sell_volume")),
        "volume_24h": _num(snapshot.get("volume_24h") or snapshot.get("volume")),
        # ---- مشتقات بازار ----
        "open_interest": _num(snapshot.get("open_interest")),
        "oi_change_1m": _num(snapshot.get("oi_change_1m")),
        "oi_change_5m": _num(snapshot.get("oi_change_5m")),
        "funding_rate": _num(snapshot.get("funding_rate") or snapshot.get("funding")),
        # ---- وضعیت لحظه‌ای سیستم ----
        "risk_flags": list(snapshot.get("risk_flags") or []),
        "pattern_key": str(prediction.get("pattern_key", "")),
        "side": str(prediction.get("side", "")),
        "prob_up": _num(prediction.get("prob_up")),
        "entry_blocked": bool(prediction.get("entry_blocked")),
        "block_reason": prediction.get("block_reason"),
        "features": features,
        # ---- مغز سوم: تأیید/رد + کالیبراسیون آموخته‌شده ----
        "brain_c": {
            "status": bc_conf.get("status"),
            "score": _num(bc_conf.get("score") or bc.get("confidence")),
            "spoof_like_score": _num(bc_ob.get("spoof_like_score")),
            "basis_pct": _num(bc_x.get("basis_pct")),
            "market_regime": bc.get("market_regime"),
            "data_quality": bc.get("data_quality"),
            "calibrated_conf": _num(calibrated_conf),
        },
    }
