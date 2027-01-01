"""SYNTHETIC market generator for structural tests of the lab.

Every dataset produced here is labeled ``SYNTHETIC``. These series are NOT market
data and must never be reported as market results. The ``truth`` block records
the structure that was planted, so tests can check whether an algorithm finds
it. Algorithms never receive ``truth``.

Model (100 ms base grid, three venues VENUE_A, VENUE_B, VENUE_C):
  f_t       common latent log-price random walk
  planted:  B = f + s,  s = Ornstein-Uhlenbeck spread (half-life ~ 30 s)
            C = f lagged by 5 s + small noise  (A leads C)
            A = f + small noise
  null:     A, B, C = f + independent white noise (no persistent spread, no lead)
Each venue updates at random intervals of 0.8-2.5 s. Receipt delay is 20-400 ms.
"""
from __future__ import annotations

import gzip
import json
import math
import random
from pathlib import Path
from typing import Any

GENERATOR_ID = "pal.lab.synthetic.v1"
VENUES = ("VENUE_A", "VENUE_B", "VENUE_C")
BASE_MS = 100
START_MS = 1_785_542_400_000  # fixed anchor, synthetic only


def generate(seed: int, duration_s: int, mode: str, symbol: str = "SYN") -> dict[str, Any]:
    if mode not in ("planted", "null"):
        raise ValueError("mode must be 'planted' or 'null'")
    if duration_s < 60:
        raise ValueError("duration_s must be at least 60")
    rng = random.Random(f"{GENERATOR_ID}|{seed}|{mode}|{duration_s}")
    n = duration_s * 1000 // BASE_MS
    lag_steps = 50  # 5 s

    f = [0.0] * n
    for i in range(1, n):
        f[i] = f[i - 1] + rng.gauss(0.0, 0.0004)

    s = [0.0] * n  # OU spread used only in planted mode
    theta = BASE_MS / 30_000.0
    for i in range(1, n):
        s[i] = s[i - 1] - theta * s[i - 1] + rng.gauss(0.0, 0.0015) * math.sqrt(2 * theta)

    if mode == "planted":
        val_a = [f[i] + rng.gauss(0.0, 0.0001) for i in range(n)]
        val_b = [f[i] + s[i] for i in range(n)]
        val_c = [f[max(0, i - lag_steps)] + rng.gauss(0.0, 0.0002) for i in range(n)]
    else:
        val_a = [f[i] + rng.gauss(0.0, 0.0002) for i in range(n)]
        val_b = [f[i] + rng.gauss(0.0, 0.0002) for i in range(n)]
        val_c = [f[i] + rng.gauss(0.0, 0.0002) for i in range(n)]
    vals = {"VENUE_A": val_a, "VENUE_B": val_b, "VENUE_C": val_c}

    obs: list[dict[str, Any]] = []
    for venue in VENUES:
        t_ms = 0
        while True:
            t_ms += rng.randint(800, 2500)
            if t_ms >= duration_s * 1000:
                break
            idx = min(n - 1, t_ms // BASE_MS)
            price = round(100.0 * math.exp(vals[venue][idx]), 6)
            ex = START_MS + t_ms + rng.randint(-5, 5)
            rc = ex + rng.randint(20, 400)
            obs.append({"venue": venue, "symbol": symbol, "exchange_ts_ms": ex,
                        "receive_ts_ms": rc, "price": price})
    obs.sort(key=lambda o: (o["receive_ts_ms"], o["venue"]))

    name = f"synthetic_{mode}_s{seed}_{duration_s}s"
    truth = {
        "mode": mode,
        "planted": ({
            "ratio_mean_reversion": "log(A/B) spread OU, half-life ~30 s",
            "lead_lag": "A leads C by 5 s",
        } if mode == "planted" else {}),
    }
    return {"label": "SYNTHETIC", "name": name, "generator": GENERATOR_ID,
            "meta": {"seed": seed, "duration_s": duration_s, "mode": mode, "symbol": symbol,
                     "note": "SYNTHETIC structural fixture. Not market data."},
            "truth": truth, "observations": obs}


def write(doc: dict[str, Any], path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    opener = gzip.open if p.suffix == ".gz" else open
    with opener(p, "wt", encoding="utf-8") as f:
        json.dump(doc, f)
    return p
