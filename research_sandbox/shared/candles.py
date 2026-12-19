"""کندل، اعتبارسنجی ساختاری و قرنطینه.

هیچ کندلی ساخته، اصلاح یا پر نمی‌شود. هر رکورد یا پذیرفته می‌شود، یا با دلیل مشخص
به قرنطینه می‌رود. شکاف‌ها (gap) گزارش می‌شوند و جایگزین نمی‌شوند.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass, asdict
from typing import Iterable, List, Optional, Tuple

PROVENANCE_VERIFIED = "VERIFIED"
PROVENANCE_UNVERIFIED = "UNVERIFIED"
PROVENANCE_QUARANTINED = "QUARANTINED"

REASON_MISALIGNED = "misaligned_open_time"
REASON_DUPLICATE = "duplicate_open_time"
REASON_FORMING = "forming_candle"
REASON_CLOSURE_UNKNOWN = "closure_unknown_no_fetch_time"
REASON_OHLC = "ohlc_inconsistent"
REASON_NONPOSITIVE = "non_positive_price"
REASON_NEG_VOLUME = "negative_volume"
REASON_NONFINITE = "non_finite_value"


@dataclass(frozen=True)
class Candle:
    ts: int          # open time, ms, UTC
    open: float
    high: float
    low: float
    close: float
    volume: float
    turnover: float

    def as_dict(self) -> dict:
        return asdict(self)


def ohlc_violation_pct(c: Candle) -> float:
    """بزرگ‌ترین فاصله‌ی نقض OHLC به‌صورت درصدی از کمترین close/open (۰ اگر سازگار باشد). مقدار داده را تغییر نمی‌دهد."""
    base = min(c.open, c.close)
    viol = max(0.0, max(c.open, c.close, c.low) - c.high, c.low - min(c.open, c.close, c.high))
    return viol / base * 100.0 if base > 0 else float("inf")


def ohlc_problem(c: Candle) -> Optional[str]:
    vals = (c.open, c.high, c.low, c.close, c.volume, c.turnover)
    if any(v != v or v in (float("inf"), float("-inf")) for v in vals):
        return REASON_NONFINITE
    if min(c.open, c.high, c.low, c.close) <= 0:
        return REASON_NONPOSITIVE
    if c.volume < 0 or c.turnover < 0:
        return REASON_NEG_VOLUME
    if c.high < max(c.open, c.close, c.low) or c.low > min(c.open, c.close, c.high):
        return REASON_OHLC
    return None


def check_candles(rows: Iterable[Candle], interval_ms: int,
                  fetched_at_ms: Optional[int], ohlc_tol_pct: float = 0.0,
                  tolerated: Optional[List[dict]] = None) -> Tuple[List[Candle], List[dict]]:
    """برمی‌گرداند (پذیرفته‌شده‌های مرتب، قرنطینه‌شده‌ها با دلیل).

    fetched_at_ms=None یعنی زمان دریافت ثبت نشده؛ در این حالت هیچ کندلی
    نمی‌تواند ثابت کند بسته شده است، پس جدیدترین ردیف قرنطینه می‌شود.
    """
    accepted: List[Candle] = []
    rejected: List[dict] = []
    seen = set()
    for c in sorted(rows, key=lambda x: x.ts):
        if c.ts % interval_ms != 0:
            rejected.append({"ts": c.ts, "reason": REASON_MISALIGNED})
            continue
        if c.ts in seen:
            rejected.append({"ts": c.ts, "reason": REASON_DUPLICATE})
            continue
        seen.add(c.ts)
        problem = ohlc_problem(c)
        if problem == REASON_OHLC and ohlc_tol_pct > 0 and ohlc_violation_pct(c) <= ohlc_tol_pct:
            # نقض کوچک در حد تلورانس پذیرفته می‌شود؛ مقدار کندل دست‌نخورده می‌ماند و در گزارش ثبت می‌شود.
            if tolerated is not None:
                tolerated.append({"ts": c.ts, "violation_pct": round(ohlc_violation_pct(c), 6)})
            problem = None
        if problem:
            rejected.append({"ts": c.ts, "reason": problem})
            continue
        if fetched_at_ms is None:
            rejected.append({"ts": c.ts, "reason": REASON_CLOSURE_UNKNOWN})
            continue
        if c.ts + interval_ms > fetched_at_ms:
            rejected.append({"ts": c.ts, "reason": REASON_FORMING})
            continue
        accepted.append(c)
    return accepted, rejected


def find_gaps(candles: List[Candle], interval_ms: int) -> List[Tuple[int, int]]:
    """شکاف‌های بین کندل‌های پشت‌سرهم (از ts قبلی تا ts بعدی)."""
    gaps = []
    for a, b in zip(candles, candles[1:]):
        if b.ts - a.ts > interval_ms:
            gaps.append((a.ts, b.ts))
    return gaps


CSV_FIELDS = ["timestamp_ms", "open", "high", "low", "close", "volume", "turnover"]


def read_csv(path: str) -> List[Candle]:
    """خواندن CSV با ستون timestamp_ms یا timestamp (هر دو ms UTC؛ BOM و CRLF تحمل می‌شوند)."""
    out: List[Candle] = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        cols = reader.fieldnames or []
        ts_col = "timestamp_ms" if "timestamp_ms" in cols else ("timestamp" if "timestamp" in cols else None)
        if ts_col is None:
            raise ValueError(f"{path}: ستون زمان (timestamp_ms یا timestamp, ms UTC) وجود ندارد")
        for r in reader:
            out.append(Candle(
                ts=int(r[ts_col]), open=float(r["open"]), high=float(r["high"]),
                low=float(r["low"]), close=float(r["close"]), volume=float(r["volume"]),
                turnover=float(r["turnover"]) if r.get("turnover") not in (None, "") else 0.0))
    return out


def write_csv(path: str, candles: List[Candle]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(CSV_FIELDS)
        for c in candles:
            w.writerow([c.ts, repr(c.open), repr(c.high), repr(c.low), repr(c.close),
                        repr(c.volume), repr(c.turnover)])
