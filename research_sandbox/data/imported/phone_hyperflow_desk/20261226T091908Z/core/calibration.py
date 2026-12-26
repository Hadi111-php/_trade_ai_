"""Calibration learning — «مغز سوم یاد بگیرد حرفش کِی درست است».

WHY (دلیل): مغزها هنگام کشف سیگنال اطمینانی ابراز می‌کنند (probability یا
امتیاز تأیید مغز سوم). این ماژول از پیامد واقعی معاملات (سود/ضرر) یاد
می‌گیرد که هر سطح از اطمینان، در عمل چند درصد بُرده است — یعنی «اگر مغز سوم
با همان قیمت بیت‌یونیکس سیگنال می‌زد چه عملکردی داشت».

- مشاهده (observe): با هر معامله بسته‌شده، سطح اطمینانِ ثبت‌شده در لحظه کشف
  با برد/باخت واقعی جفت می‌شود (سطوح = باکت‌های ۱۰ درصدی 0..9).
- کالیبراسیون (calibrated): نرخ برد تجربی هر باکت با کوچک‌سازی به سمت
  امتیاز خام (prior_weight نمونه) — با داده کم محافظه‌کار، با داده زیاد آموخته.

این «یادگیری درباره خود مغزها»ست؛ هیچ وزن یا منطق مغزی تغییر نمی‌کند و داده
آموزشی مغزهای معامله‌گر فقط از Hyperliquid می‌آید (قاعده ثابت سیستم).
"""

from __future__ import annotations

import math
from typing import Any

BUCKET_COUNT = 10
# تعداد نمونه معادل امتیاز خام؛ تا قبل از آن، خروجی به raw نزدیک می‌ماند.
PRIOR_WEIGHT = 10.0


def bucket_of(score: Any) -> int | None:
    """سطحبندی اطمینان 0..1 → باکت 0..9. مقادیر نامعتبر = None (ثبت نمی‌شود)."""
    try:
        value = float(score)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(value):
        return None
    value = max(0.0, min(1.0, value))
    return min(BUCKET_COUNT - 1, int(value * BUCKET_COUNT))


def calibrated_rate(wins: float, samples: float, raw_score: float) -> float:
    """نرخ برد کالیبره‌شده = (بردها + prior×خام) / (n + prior)."""
    try:
        wins_f = float(wins)
        samples_f = float(samples)
        raw_f = float(raw_score)
    except (TypeError, ValueError, OverflowError):
        return 0.5
    if not all(math.isfinite(v) for v in (wins_f, samples_f, raw_f)):
        return 0.5
    samples_f = max(0.0, samples_f)
    wins_f = max(0.0, min(samples_f, wins_f))
    raw_f = max(0.0, min(1.0, raw_f))
    return (wins_f + PRIOR_WEIGHT * raw_f) / (samples_f + PRIOR_WEIGHT)


def calibrated_from_rows(
    rows: list[dict[str, Any]],
    brain: str,
    score: Any,
) -> float:
    """کالیبراسیون یک امتیاز با استفاده از ردیف‌های calibration_stats یک مغز."""
    bucket = bucket_of(score)
    if bucket is None:
        return 0.5
    try:
        raw = max(0.0, min(1.0, float(score)))
    except (TypeError, ValueError, OverflowError):
        return 0.5
    for row in rows:
        if str(row.get("brain", "")) == str(brain) and int(row.get("bucket", -1)) == bucket:
            return calibrated_rate(
                float(row.get("wins") or 0.0),
                float(row.get("samples") or 0.0),
                raw,
            )
    return calibrated_rate(0.0, 0.0, raw)


def curve_from_rows(rows: list[dict[str, Any]], brain: str) -> list[dict[str, Any]]:
    """منحنی کالیبراسیون: برای هر باکت، n، نرخ خام و نرخ کالیبره‌شده."""
    by_bucket = {
        int(row["bucket"]): row
        for row in rows
        if str(row.get("brain", "")) == str(brain) and row.get("bucket") is not None
    }
    curve: list[dict[str, Any]] = []
    for bucket in range(BUCKET_COUNT):
        row = by_bucket.get(bucket)
        samples = float((row or {}).get("samples") or 0.0)
        wins = float((row or {}).get("wins") or 0.0)
        mid = (bucket + 0.5) / BUCKET_COUNT
        curve.append({
            "bucket": bucket,
            "mid_score": mid,
            "samples": samples,
            "wins": wins,
            "raw_rate": (wins / samples) if samples > 0 else None,
            "calibrated_rate": calibrated_rate(wins, samples, mid),
        })
    return curve
