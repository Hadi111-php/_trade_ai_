"""فقط برای تست‌های خودکار (selftest). هرگز توسط مسیرهای تولید/داده‌ی واقعی import نمی‌شود.

دادهٔ ساختگی است و نباید به‌عنوان داده‌ی بازار واقعی گزارش شود.
"""
from __future__ import annotations

import math
import random
from typing import List

from .config import LabConfig
from .data import Candle


def synthetic_candles(cfg: LabConfig, seed: int) -> List[Candle]:
    """دادهٔ مصنوعی با رژیم‌های متغیر (روند / بازگشت به میانگین / رنج) + جهش.

    فقط برای اعتبارسنجی مکانیزم؛ به‌هیچ‌وجه نمایندهٔ بازار واقعی نیست.
    """
    rng = random.Random(seed)
    n = cfg.candles
    price = 30000.0 + rng.uniform(-2000, 2000)
    ts0 = 1_700_000_000_000
    step_ms = 60_000
    candles: List[Candle] = []

    regime = "chop"
    drift = 0.0
    mr = 0.0
    anchor = price
    remain = 0
    base_vol = 0.0006

    for i in range(n):
        if remain <= 0:
            regime = rng.choice(["trend", "trend", "meanrev", "chop", "chop"])
            remain = rng.randint(80, 300)
            anchor = price
            if regime == "trend":
                drift = rng.choice([-1, 1]) * rng.uniform(0.00004, 0.0002)
                mr = 0.0
            elif regime == "meanrev":
                drift = 0.0
                mr = rng.uniform(0.05, 0.15)
            else:
                drift = 0.0
                mr = 0.0
        remain -= 1

        vol = base_vol * rng.uniform(0.6, 1.8)
        shock = 0.0
        if rng.random() < 0.01:                      # جهش خبری
            shock = rng.gauss(0, 8 * vol)
        ret = drift + rng.gauss(0, vol) + shock
        if regime == "meanrev":                      # کشش به سمت لنگر
            ret -= mr * (price - anchor) / price

        o = price
        c = price * math.exp(ret)
        hi = max(o, c) * (1 + abs(rng.gauss(0, vol)) * 0.5)
        lo = min(o, c) * (1 - abs(rng.gauss(0, vol)) * 0.5)
        v = rng.uniform(50, 200) * (1 + 10 * abs(ret) / vol if vol else 1)
        candles.append(Candle(ts0 + i * step_ms, round(o, 2), round(hi, 2),
                              round(lo, 2), round(c, 2), round(v, 2)))
        price = c
    return candles
