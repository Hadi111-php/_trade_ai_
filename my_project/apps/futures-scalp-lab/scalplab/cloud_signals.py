"""سیگنال زنده برای سرور ابری — فقط از کندل‌های واقعی بسته‌شده.

اصول:
- هیچ قیمت یا اندیکاتور ساختگی تولید نمی‌شود. اگر دیتای واقعی نرسد، وضعیت
  `NO_DATA` است، قیمت `None` است و سیگنال `WAIT` است.
- کندل‌های تشکیل‌نشده (هنوز بسته نشده) حذف می‌شوند.
- کندل بسته‌شده‌ای که از ۲ برابر تایم‌فریم قدیمی‌تر باشد، `STALE` است و سیگنال نمی‌دهد.
- قوانین سیگنال هیوریستیک هستند و هنوز اعتبارسنجی out-of-sample نشده‌اند؛
  خروجی همیشه با `rules: heuristic-unvalidated` برچسب می‌خورد.

فقط کتابخانهٔ استاندارد + ماژول‌های داخلی؛ بدون Flask (قابل تست بدون سرور).
"""
from __future__ import annotations

import json
import time
import urllib.request
from typing import Callable, List, Optional, Tuple

from .data import Candle
from .indicators import atr, rsi

BAR = "1H"
BAR_MS = 3_600_000
TIMEFRAME_LABEL = "1h"
CANDLE_LIMIT = 100
MIN_CANDLES = 30
HTTP_TIMEOUT = 4.0
RULES_LABEL = "heuristic-unvalidated"
USER_AGENT = "Mozilla/5.0 (scalplab-cloud)"


def _get_json(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
        return json.loads(resp.read().decode())


def _base_asset(symbol: str) -> str:
    return symbol[:-4] if symbol.endswith("USDT") else symbol


def fetch_okx_candles(symbol: str) -> List[Candle]:
    url = (f"https://www.okx.com/api/v5/market/candles"
           f"?instId={_base_asset(symbol)}-USDT&bar={BAR}&limit={CANDLE_LIMIT}")
    data = _get_json(url)
    if str(data.get("code")) != "0" or not data.get("data"):
        raise RuntimeError(f"OKX: {data.get('msg') or 'empty response'}")
    rows = sorted(data["data"], key=lambda r: int(r[0]))  # OKX returns newest first
    return [Candle(ts=int(r[0]), o=float(r[1]), h=float(r[2]), l=float(r[3]),
                   c=float(r[4]), v=float(r[5])) for r in rows]


def fetch_binance_candles(symbol: str) -> List[Candle]:
    url = (f"https://api.binance.com/api/v3/klines"
           f"?symbol={symbol}&interval={TIMEFRAME_LABEL}&limit={CANDLE_LIMIT}")
    rows = _get_json(url)
    if not isinstance(rows, list) or not rows:
        raise RuntimeError("Binance: empty response")
    return [Candle(ts=int(r[0]), o=float(r[1]), h=float(r[2]), l=float(r[3]),
                   c=float(r[4]), v=float(r[5])) for r in rows]


def fetch_candles(symbol: str) -> Tuple[List[Candle], str]:
    """OKX سپس Binance. اگر هر دو خطا بدهند، استثنا می‌دهد (هیچ fallback ساختگی نیست)."""
    errors = []
    for name, fn in (("OKX", fetch_okx_candles), ("BINANCE", fetch_binance_candles)):
        try:
            return fn(symbol), name
        except Exception as exc:  # network / parse / region block
            errors.append(f"{name}: {exc}")
    raise RuntimeError("; ".join(errors))


def drop_forming(candles: List[Candle], now_ms: float) -> List[Candle]:
    """کندلی که هنوز بسته نشده (ts + تایم‌فریم > now) حذف می‌شود."""
    return [c for c in candles if c.ts + BAR_MS <= now_ms]


def evaluate(rsi_v: float, move_pct: float, vol_x: float) -> Tuple[str, int, str]:
    """قوانین هیوریستیک (همان آستانه‌های قبلی سرور). side, score, why."""
    if rsi_v < 36 and move_pct > 0.15 and vol_x > 1.3:
        return "LONG", 92, f"کف RSI ({rsi_v:.0f}) + جهش حجم {vol_x:.1f}x صعودی"
    if rsi_v > 66 and move_pct < -0.15 and vol_x > 1.3:
        return "SHORT", 92, f"سقف اشباع خرید RSI ({rsi_v:.0f}) + شکست نزولی"
    if abs(move_pct) > 0.4:
        return ("LONG" if move_pct > 0 else "SHORT"), 80, f"مومنتوم حرکتی {move_pct:+.2f}%"
    return "WAIT", 50, "در انتظار شکست روند یا تله نقدینگی"


def _empty(symbol: str, status: str, error: Optional[str], now: float) -> dict:
    return {
        "symbol": symbol,
        "timeframe": TIMEFRAME_LABEL,
        "status": status,            # OK | STALE | NO_DATA | INSUFFICIENT
        "error": error,
        "side": "WAIT",
        "score": 0,
        "price": None,               # هرگز ساختگی نیست
        "why": {"NO_DATA": "دیتای واقعی دریافت نشد", "STALE": "کندل قدیمی است",
                "INSUFFICIENT": "کندل کافی نیست"}.get(status, status),
        "source": None,
        "rules": RULES_LABEL,
        "updatedAt": now,
    }


def build_signal(symbol: str, now_ms: Optional[float] = None,
                 fetcher: Callable[[str], Tuple[List[Candle], str]] = fetch_candles) -> dict:
    now_ms = float(now_ms) if now_ms is not None else time.time() * 1000
    now = now_ms / 1000
    try:
        candles, source = fetcher(symbol)
    except Exception as exc:
        return _empty(symbol, "NO_DATA", str(exc), now)

    closed = drop_forming(candles, now_ms)
    if len(closed) < MIN_CANDLES:
        return _empty(symbol, "INSUFFICIENT", f"{len(closed)} کندل بسته‌شده", now)

    last = closed[-1]
    age_ms = now_ms - last.ts
    if age_ms > 2 * BAR_MS:
        out = _empty(symbol, "STALE", f"آخرین کندل {round(age_ms / 60000)} دقیقه قبل است", now)
        out["source"] = source
        return out

    closes = [c.c for c in closed]
    rsi_v = rsi(closes)[-1]
    atr_v = atr(closed)[-1]
    if rsi_v is None or atr_v is None:
        return _empty(symbol, "INSUFFICIENT", "اندیکاتور قابل محاسبه نیست", now)

    move_pct = (last.c - closes[-4]) / closes[-4] * 100
    vols = [c.v for c in closed[-21:-1]]
    avg_vol = sum(vols) / len(vols) if vols else 0.0
    vol_x = last.v / avg_vol if avg_vol > 0 else 1.0

    side, score, why = evaluate(rsi_v, move_pct, vol_x)
    price = last.c
    stop = take = None
    if side != "WAIT":
        dist = atr_v * 2.2
        stop = price - dist if side == "LONG" else price + dist
        take = price + dist * 2.0 if side == "LONG" else price - dist * 2.0

    return {
        "symbol": symbol,
        "timeframe": TIMEFRAME_LABEL,
        "status": "OK",
        "error": None,
        "side": side,
        "score": score,
        "price": round(price, 8),
        "priceTs": last.ts,
        "candleAgeSec": round(age_ms / 1000),
        "rsi": round(rsi_v, 1),
        "movePct": round(move_pct, 2),
        "volX": round(vol_x, 2),
        "atr": round(atr_v, 8),
        "atrPct": round(atr_v / price * 100, 4),
        "stop": round(stop, 8) if stop is not None else None,
        "take": round(take, 8) if take is not None else None,
        "why": why,
        "source": source,
        "rules": RULES_LABEL,
        "updatedAt": now,
    }
