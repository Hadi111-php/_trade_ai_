"""Pattern fingerprints — sub-pattern identity for drift-aware statistics.

WHY (دلیل): الگوهای ساختاری (مثل V2_BIDPULL_BREAK یا I5+_I200_W+N_F0_OI0) ممکن
است با تغییرات جزئی رفتار نهنگ‌ها (دیوار جعلی، سن دیوار، عدم‌تعادل) عملکرد
معکوس پیدا کنند. اگر همه زیرمجموعه‌ها زیر یک کلید آمار بگیرند، برد/باخت
«عصرهای» مختلف با هم قاطی می‌شود و گِیت‌ها گمراه می‌شوند.

هر سیگنال یک fingerprint می‌گیرد: کلید پایه + سطح‌بندی (bucket) ویژگی‌های
تعیین‌کننده. آمار هر fingerprint جدا محاسبه می‌شود؛ اگر زیرالگویی با n کافی
عملکرد «معکوس» والدش نشان دهد (DIVERGENT) نباید با والد ترکیب شود — در
داشبورد نظارتی پرچم می‌خورد و می‌توان آن را به الگوی مستقل تفکیک کرد.

این ماژول فقط ریاضی/رشته است (بدون دیتابیس و بدون وابستگی) تا تست‌پذیر بماند.
"""

from __future__ import annotations

import math
from typing import Any

# Bucket edges (unit-agnostic thresholds chosen to separate "normal" from
# "extreme" microstructure values without assuming one brain's exact scale).
_WALL_EDGES = (2.0, 5.0, 10.0)        # S | M | L | XL by wall-size ratio
_AGE_FAST_SEC = 10.0                  # spoof-like walls vanish fast
_AGE_MID_SEC = 60.0                   # fresh vs stale resting walls
_IMB_STRONG = 0.33                    # strong one-sided imbalance


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def bucket_wall(ratio: Any) -> str:
    """سطح اندازه دیوار: S/M/L/XL یا n (نامشخص)."""
    value = _finite(ratio)
    if value is None or value < 0:
        return "n"
    value = abs(value)
    if value < _WALL_EDGES[0]:
        return "S"
    if value < _WALL_EDGES[1]:
        return "M"
    if value < _WALL_EDGES[2]:
        return "L"
    return "XL"


def bucket_age(seconds: Any) -> str:
    """سن دیوار: f(سریع/جعلی‌مانند) m s یا n."""
    value = _finite(seconds)
    if value is None or value < 0:
        return "n"
    if value < _AGE_FAST_SEC:
        return "f"
    if value < _AGE_MID_SEC:
        return "m"
    return "s"


def bucket_imbalance(imbalance: Any) -> str:
    """عدم‌تعادل دفتر: p (فشار خرید) / z / m (فشار فروش) یا n."""
    value = _finite(imbalance)
    if value is None:
        return "n"
    if value >= _IMB_STRONG:
        return "p"
    if value <= -_IMB_STRONG:
        return "m"
    return "z"


def bucket_regime(regime: Any) -> str:
    """رژیم بازار (TREND/RANGE/FLASH/...) — کوتاه و امن برای کلید."""
    text = str(regime or "").strip().upper()
    if not text or text in {"NONE", "NULL", "NA"}:
        return "n"
    return "".join(ch for ch in text if ch.isalnum())[:6] or "n"


def compute_fingerprint(
    pattern_key: str,
    features: dict[str, Any] | None = None,
    regime: Any = None,
) -> str:
    """ساخت fingerprint برای یک سیگنال.

    ورودی‌ها: کلید الگوی پایه، ویژگی‌های مغز (هر مغز مقیاس خودش را دارد —
    فقط وجودشان مهم است)، و رژیم بازار از مغز سوم اگر در دسترس باشد.

    خروجی نمونه: ``V2_BIDPULL_BREAK~sp1~wlXL~agf~imp~rgTREND``
    """
    base = str(pattern_key or "").strip() or "UNKNOWN"
    feats = features if isinstance(features, dict) else {}

    # spoof: اولین ویژگی موجود از چند نام رایج مغزها
    spoof_raw = None
    for name in ("spoof_flag", "spoof", "flow_spoof", "spoof_like", "is_spoof"):
        if name in feats:
            spoof_raw = _finite(feats[name])
            break
    if spoof_raw is None:
        spoof = "n"
    else:
        spoof = "1" if spoof_raw >= 0.5 else "0"

    # wall: بزرگ‌ترین نسبت دیوار موجود
    wall_raw = None
    for name in ("wall_size_ratio", "bid_wall_ratio", "ask_wall_ratio", "wall_ratio"):
        candidate = _finite(feats.get(name))
        if candidate is not None:
            wall_raw = candidate if wall_raw is None else max(wall_raw, abs(candidate))
    wall = bucket_wall(wall_raw)

    # age: سن دیوار
    age_raw = None
    for name in ("wall_age_sec", "age_sec", "wall_age", "age"):
        if name in feats:
            age_raw = _finite(feats[name])
            break
    age = bucket_age(age_raw)

    # imbalance
    imb_raw = None
    for name in ("imbalance", "book_imbalance", "imbalance_5", "flow_imbalance"):
        if name in feats:
            imb_raw = _finite(feats[name])
            break
    imb = bucket_imbalance(imb_raw)

    rg = bucket_regime(regime if regime is not None else feats.get("regime"))
    return f"{base}~sp{spoof}~wl{wall}~ag{age}~im{imb}~rg{rg}"


def split_fingerprint(fingerprint: str) -> tuple[str, dict[str, str]]:
    """تفکیک fingerprint به (کلید پایه، بخش‌ها) برای گزارش‌ها."""
    text = str(fingerprint or "")
    if "~" not in text:
        return text, {}
    base, _, tail = text.partition("~")
    parts: dict[str, str] = {}
    labels = {"sp": "spoof", "wl": "wall", "ag": "age", "im": "imbalance", "rg": "regime"}
    for chunk in tail.split("~"):
        if len(chunk) >= 3 and chunk[:2] in labels:
            parts[labels[chunk[:2]]] = chunk[2:]
    return base, parts


def matches_blocklist(blocklist: Any, fingerprint: str) -> bool:
    """بلک‌لیست fingerprint: تطابق دقیق یا خانواده با پسوند * (مثل pattern_blocklist)."""
    text = str(fingerprint or "")
    if isinstance(blocklist, str):
        entries = [item.strip() for item in blocklist.split(",")]
    elif isinstance(blocklist, (list, tuple, set)):
        entries = [str(item).strip() for item in blocklist]
    else:
        entries = []
    for entry in entries:
        if not entry:
            continue
        if entry.endswith("*"):
            if text.startswith(entry[:-1]):
                return True
        elif text == entry:
            return True
    return False


def detect_divergent(
    child: dict[str, Any],
    parent: dict[str, Any],
    min_samples: int = 8,
) -> bool:
    """آیا زیرالگو (child) از والد (parent) واگراست؟

    قاعده: هر دو حداقل min_samples نمونه داشته باشند و میانگین بازدهشان
    «علامت» متفاوت (یکی مثبت، یکی منفی) — یعنی همان تغییر جزئیِ با عملکرد
    معکوس که نباید با هم ترکیب شوند. خروجی فقط بولین قطعی است؛ «شاید» نداریم.
    """
    try:
        child_n = int(child.get("n") or 0)
        parent_n = int(parent.get("n") or 0)
        child_mean = _finite(child.get("mean"))
        parent_mean = _finite(parent.get("mean"))
    except (TypeError, ValueError, OverflowError):
        return False
    if child_n < max(2, int(min_samples)) or parent_n < max(2, int(min_samples)):
        return False
    if child_mean is None or parent_mean is None:
        return False
    if child_mean == 0.0 or parent_mean == 0.0:
        return False
    return (child_mean > 0) != (parent_mean > 0)
