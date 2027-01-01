"""Datasets and the causal view algorithms are allowed to read.

A Dataset holds price observations per (venue, symbol). Algorithms never get a
Dataset. They get a CausalView bound to one decision time t, which can only
return values whose available_ts is <= t. Asking for a later time raises
LookaheadError. The execution engine also re-runs algorithms on datasets that
were physically truncated, so any leak that slips past the view shows up as a
decision mismatch.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import math
from bisect import bisect_right
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .timeline import available_ts, first_index_after, last_index_at_or_before

LABELS = ("SYNTHETIC", "REAL")


class DatasetError(ValueError):
    pass


class LookaheadError(RuntimeError):
    """An algorithm asked for data that was not available at its decision time."""


@dataclass
class Series:
    venue: str
    symbol: str
    avail: list[int] = field(default_factory=list)
    exch: list[int] = field(default_factory=list)
    recv: list[int] = field(default_factory=list)
    price: list[float] = field(default_factory=list)


class Dataset:
    def __init__(self, label: str, name: str, observations: Iterable[dict[str, Any]],
                 meta: dict[str, Any] | None = None) -> None:
        if label not in LABELS:
            raise DatasetError(f"label must be one of {LABELS}")
        if not name or not isinstance(name, str):
            raise DatasetError("dataset name is required")
        self.label = label
        self.name = name
        self.meta = dict(meta or {})
        rows = []
        for i, o in enumerate(observations):
            try:
                venue = str(o["venue"])
                symbol = str(o["symbol"])
                ex = int(o["exchange_ts_ms"])
                rc = int(o["receive_ts_ms"])
                px = float(o["price"])
            except (KeyError, TypeError, ValueError) as exc:
                raise DatasetError(f"observation {i} is malformed: {exc}") from exc
            if not (math.isfinite(px) and px > 0):
                raise DatasetError(f"observation {i} has a non-positive or non-finite price")
            rows.append((venue, symbol, available_ts(ex, rc), ex, rc, px))
        rows.sort(key=lambda r: (r[0], r[1], r[2]))
        self._series: dict[tuple[str, str], Series] = {}
        for venue, symbol, av, ex, rc, px in rows:
            s = self._series.setdefault((venue, symbol), Series(venue, symbol))
            s.avail.append(av)
            s.exch.append(ex)
            s.recv.append(rc)
            s.price.append(px)
        self._fingerprint: str | None = None

    # -- structure -------------------------------------------------------
    def venues(self) -> list[str]:
        return sorted({v for v, _ in self._series})

    def symbols(self) -> list[str]:
        return sorted({s for _, s in self._series})

    def series(self, venue: str, symbol: str) -> Series | None:
        return self._series.get((venue, symbol))

    def n_obs(self) -> int:
        return sum(len(s.avail) for s in self._series.values())

    def time_range(self) -> tuple[int, int] | None:
        if not self._series:
            return None
        lo = min(s.avail[0] for s in self._series.values())
        hi = max(s.avail[-1] for s in self._series.values())
        return lo, hi

    def truncate(self, cut_ms: int) -> "Dataset":
        """Copy that contains only observations available at or before cut_ms."""
        rows = []
        for s in self._series.values():
            k = bisect_right(s.avail, cut_ms)
            for i in range(k):
                rows.append({"venue": s.venue, "symbol": s.symbol, "exchange_ts_ms": s.exch[i],
                             "receive_ts_ms": s.recv[i], "price": s.price[i]})
        return Dataset(self.label, f"{self.name}@<={cut_ms}", rows, self.meta)

    def fingerprint(self) -> str:
        if self._fingerprint is None:
            h = hashlib.sha256()
            for key in sorted(self._series):
                s = self._series[key]
                h.update(f"{key[0]}|{key[1]}|{len(s.avail)}\n".encode())
                for i in range(len(s.avail)):
                    h.update(f"{s.exch[i]},{s.recv[i]},{s.price[i]!r}\n".encode())
            self._fingerprint = h.hexdigest()
        return self._fingerprint

    # -- IO ---------------------------------------------------------------
    @classmethod
    def from_file(cls, path: str | Path) -> "Dataset":
        p = Path(path)
        opener = gzip.open if p.suffix == ".gz" else open
        with opener(p, "rt", encoding="utf-8") as f:
            doc = json.load(f)
        if not isinstance(doc, dict) or "observations" not in doc:
            raise DatasetError("dataset file must be an object with 'observations'")
        return cls(doc.get("label", ""), doc.get("name", p.stem), doc["observations"], doc.get("meta"))


class CausalView:
    """The only data handle an algorithm receives. Bound to one decision time t."""

    def __init__(self, dataset: Dataset, t_ms: int) -> None:
        self._ds = dataset
        self._t = int(t_ms)

    @property
    def t(self) -> int:
        return self._t

    def venues(self) -> list[str]:
        return self._ds.venues()

    def symbols(self) -> list[str]:
        return self._ds.symbols()

    def price_asof(self, venue: str, symbol: str, at_ms: int | None = None) -> float | None:
        """Last price available at or before at_ms (default: t). at_ms beyond t is refused."""
        at = self._t if at_ms is None else int(at_ms)
        if at > self._t:
            raise LookaheadError(f"requested time {at} is after decision time {self._t}")
        s = self._ds.series(venue, symbol)
        if s is None:
            return None
        i = last_index_at_or_before(s.avail, at)
        return s.price[i] if i >= 0 else None

    def grid(self, venue: str, symbol: str, n: int, step_ms: int) -> list[float | None]:
        """n as-of prices at t-(n-1)*step ... t, oldest first. Each is causal."""
        if n <= 0 or step_ms <= 0:
            raise ValueError("n and step_ms must be positive")
        return [self.price_asof(venue, symbol, self._t - (n - 1 - k) * step_ms) for k in range(n)]

    def last_available_age_ms(self, venue: str, symbol: str) -> int | None:
        s = self._ds.series(venue, symbol)
        if s is None:
            return None
        i = last_index_at_or_before(s.avail, self._t)
        return None if i < 0 else self._t - s.avail[i]


def decision_grid(dataset: Dataset, step_ms: int) -> list[int]:
    rng = dataset.time_range()
    if rng is None:
        return []
    lo, hi = rng
    return list(range(lo, hi + 1, step_ms))


def next_observation_index(dataset: Dataset, venue: str, symbol: str, t_ms: int) -> int | None:
    s = dataset.series(venue, symbol)
    if s is None:
        return None
    i = first_index_after(s.avail, t_ms)
    return i if i < len(s.avail) else None
