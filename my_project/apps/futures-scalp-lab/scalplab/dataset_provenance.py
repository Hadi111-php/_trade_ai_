"""اصالت و یکپارچگی داده‌های کندل (Phase 1).

قواعد:
- هر فایل داده باید از نظر منشأ یکی از وضعیت‌های زیر را داشته باشد:
  * VERIFIED   : sidecar manifest دارد، صرافی/بازار مجاز است، sha256 فایل با manifest یکی است.
  * UNVERIFIED : manifest ندارد. فقط با allow_unverified=True (و برچسب صریح) بارگذاری می‌شود.
  * QUARANTINED: manifest دارد ولی نامعتبر است (صرافی/بازار غیرمجاز، hash ناهمخوان، timeframe ناهمخوان).
    هرگز بارگذاری نمی‌شود.
- ردیف‌های نامعتبر (ساختار، OHLC ناسازگار، تکرار، زمان‌بندی نامنطبق) حذف بی‌صدا نمی‌شوند؛
  هرکدام با شماره ردیف و دلیل در گزارش ثبت می‌شود.
- گپ‌ها پر (interpolate) نمی‌شوند؛ فقط گزارش می‌شوند.
- زمان‌ها میلی‌ثانیهٔ epoch یا ISO 8601 (با Z یا offset) است.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import List, Optional, Tuple

from .data import Candle

STATUS_VERIFIED = "VERIFIED"
STATUS_UNVERIFIED = "UNVERIFIED"
STATUS_QUARANTINED = "QUARANTINED"
MANIFEST_SUFFIX = ".manifest.json"


class DatasetError(RuntimeError):
    """بارگذاری داده به دلیل منشأ یا یکپارچگی ممنوع است."""


@dataclass
class DatasetLoad:
    path: str
    status: str
    reason: str
    timeframe_ms: int
    candles: List[Candle] = field(default_factory=list)
    rows_total: int = 0
    rejected: List[Tuple[int, str]] = field(default_factory=list)  # (شماره ردیف، دلیل)
    out_of_order: int = 0
    gaps: List[Tuple[int, int, int]] = field(default_factory=list)  # (از ts، تا ts، تعداد کندل گمشده)
    sha256: str = ""
    manifest: Optional[dict] = None

    @property
    def label(self) -> str:
        """برچسب برای خروجی‌ها؛ هر گزارش باید این را داشته باشد."""
        return f"{self.status}:{os.path.basename(self.path)}"

    def summary(self) -> dict:
        return {
            "path": self.path, "status": self.status, "reason": self.reason,
            "rows_total": self.rows_total, "candles": len(self.candles),
            "rejected": len(self.rejected), "out_of_order": self.out_of_order,
            "gap_segments": len(self.gaps), "missing_bars": sum(g[2] for g in self.gaps),
            "sha256": self.sha256,
        }


# ---------- helpers ----------

def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def manifest_path(path: str) -> str:
    return path + MANIFEST_SUFFIX


def parse_ts_ms(cell: str) -> int:
    """زمان را به میلی‌ثانیه epoch تبدیل می‌کند. در خطا ValueError."""
    s = cell.strip()
    if not s:
        raise ValueError("زمان خالی")
    try:
        v = float(s)
    except ValueError:
        v = None
    if v is not None:
        if v != int(v) or v < 1e11:  # ثانیه یا اعشاری؛ نباید پذیرفته شود
            raise ValueError(f"زمان عددی باید میلی‌ثانیه باشد: {s}")
        return int(v)
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError as e:
        raise ValueError(f"زمان نامعتبر: {s}") from e
    if dt.tzinfo is None:
        raise ValueError(f"زمان بدون منطقهٔ زمانی: {s}")
    return int(dt.astimezone(timezone.utc).timestamp() * 1000)


def _is_header(row: List[str]) -> bool:
    try:
        parse_ts_ms(row[0])
        return False
    except (ValueError, IndexError):
        return True


def _read_manifest(path: str) -> Optional[dict]:
    mp = manifest_path(path)
    if not os.path.exists(mp):
        return None
    with open(mp, "r", encoding="utf-8") as f:
        return json.load(f)


def _check_manifest(m: dict, sha: str, timeframe: str,
                    allowed_exchanges, allowed_market_types) -> Optional[str]:
    """None یعنی معتبر؛ در غیر این صورت دلیل قرنطینه."""
    required = ("exchange", "market_type", "symbol", "timeframe", "endpoint", "fetched_at", "sha256")
    missing = [k for k in required if not m.get(k)]
    if missing:
        return f"manifest ناقص است: {missing}"
    if m["exchange"] not in allowed_exchanges:
        return f"صرافی {m['exchange']!r} مجاز نیست"
    if m["market_type"] not in allowed_market_types:
        return f"بازار {m['market_type']!r} مجاز نیست (فقط futures)"
    if m["timeframe"] != timeframe:
        return f"timeframe ناهمخوان: manifest={m['timeframe']} درخواست={timeframe}"
    if m["sha256"] != sha:
        return "sha256 فایل با manifest یکی نیست (فایل تغییر کرده یا خراب است)"
    return None


def load_dataset(path: str, timeframe: str, timeframe_ms: int,
                 allowed_exchanges=("bybit", "bitunix"),
                 allowed_market_types=("futures",),
                 allow_unverified: bool = False) -> DatasetLoad:
    """فایل CSV کندل را با بررسی منشأ و یکپارچگی بارگذاری می‌کند.

    خطا (DatasetError) اگر قرنطینه باشد، یا UNVERIFIED بدون allow_unverified.
    """
    if timeframe_ms <= 0:
        raise ValueError("timeframe_ms باید > 0 باشد")
    sha = sha256_file(path)
    manifest = _read_manifest(path)
    if manifest is None:
        status, reason = STATUS_UNVERIFIED, "manifest ندارد؛ منشأ Futures تأیید نشده است"
    else:
        bad = _check_manifest(manifest, sha, timeframe, allowed_exchanges, allowed_market_types)
        if bad:
            status, reason = STATUS_QUARANTINED, bad
        else:
            status, reason = STATUS_VERIFIED, "manifest و hash معتبرند"

    result = DatasetLoad(path=path, status=status, reason=reason,
                         timeframe_ms=timeframe_ms, sha256=sha, manifest=manifest)
    if status == STATUS_QUARANTINED:
        raise DatasetError(f"داده قرنطینه است: {path}: {reason}")
    if status == STATUS_UNVERIFIED and not allow_unverified:
        raise DatasetError(f"داده تأییدنشده است و allow_unverified=False: {path}: {reason}")

    _parse_rows(path, result)
    return result


def _parse_rows(path: str, res: DatasetLoad) -> None:
    rows: List[Candle] = []
    seen = set()
    with open(path, "r", encoding="utf-8", newline="") as f:
        reader = csv.reader(f)
        first = True
        for line_no, row in enumerate(reader, start=1):
            if not row or all(not c.strip() for c in row):
                continue
            if first:
                first = False
                if _is_header(row):
                    continue
            res.rows_total += 1
            if len(row) < 6:
                res.rejected.append((line_no, "ستون کمتر از ۶"))
                continue
            try:
                ts = parse_ts_ms(row[0])
                o, h, l, c, v = (float(x) for x in row[1:6])
            except ValueError as e:
                res.rejected.append((line_no, f"خطای تجزیه: {e}"))
                continue
            if ts % res.timeframe_ms != 0:
                res.rejected.append((line_no, "زمان با شبکهٔ timeframe هم‌راستا نیست"))
                continue
            if not (l > 0 and h >= l and h >= max(o, c) and l <= min(o, c)):
                res.rejected.append((line_no, "OHLC ناسازگار"))
                continue
            if v < 0:
                res.rejected.append((line_no, "حجم منفی"))
                continue
            if ts in seen:
                res.rejected.append((line_no, "زمان تکراری"))
                continue
            seen.add(ts)
            rows.append(Candle(ts=ts, o=o, h=h, l=l, c=c, v=v))

    # ترتیب زمانی: اگر ردیف‌ها نامرتب بودند، شمارش و مرتب می‌شوند (گزارش می‌شود).
    for a, b in zip(rows, rows[1:]):
        if b.ts < a.ts:
            res.out_of_order += 1
    rows.sort(key=lambda c: c.ts)
    res.candles = rows

    for a, b in zip(rows, rows[1:]):
        step = b.ts - a.ts
        if step > res.timeframe_ms:
            missing = step // res.timeframe_ms - 1
            res.gaps.append((a.ts, b.ts, missing))
