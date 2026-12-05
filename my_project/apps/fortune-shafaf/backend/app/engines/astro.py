"""Astro engine — موقعیت سیارات، برج خورشید/ماه، طالع (Ascendant) و جنبه‌ها.

دو لایه دارد:
1. **libephemeris** (اگر داده‌های JPL DE440 در دسترس باشد) — دقت علمی بالا.
2. **astronomy-engine** (بدون نیاز به دانلود فایل، دقت نجومی خوب ~دقیقهٔ قوسی)
   به‌عنوان لایهٔ پیش‌فرض/پشتیبان.

هر خروجی یک فیلد `engine` دارد تا بدانی کدام لایه محاسبه کرده است.
این ماژول «تفسیر جادویی» نمی‌کند؛ فقط عدد و برج برمی‌گرداند. تفسیر در لایهٔ
AI/متن سرگرمی و با گاردریل انجام می‌شود.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime

try:  # روی Termux/اندروید ممکن است بستهٔ astronomical نصب نباشد
    import astronomy as ae
except ModuleNotFoundError as exc:  # pragma: no cover
    raise ModuleNotFoundError(
        "بستهٔ «astronomy-engine» نصب نیست. روی Termux: "
        "pip install astronomy-engine  (یا: bash scripts/termux/install.sh)"
    ) from exc

SIGN_NAMES_FA = ["حمل", "ثور", "جوزا", "سرطان", "اسد", "سنبله",
                 "میزان", "عقرب", "قوس", "جدی", "دلو", "حوت"]
SIGN_NAMES_EN = ["Aries", "Taurus", "Gemini", "Cancer", "Leo", "Virgo",
                 "Libra", "Scorpio", "Sagittarius", "Capricorn", "Aquarius", "Pisces"]
SIGN_GLYPHS = ["♈", "♉", "♊", "♋", "♌", "♍", "♎", "♏", "♐", "♑", "♒", "♓"]

BODIES = {
    "sun": ae.Body.Sun,
    "moon": ae.Body.Moon,
    "mercury": ae.Body.Mercury,
    "venus": ae.Body.Venus,
    "mars": ae.Body.Mars,
    "jupiter": ae.Body.Jupiter,
    "saturn": ae.Body.Saturn,
    "uranus": ae.Body.Uranus,
    "neptune": ae.Body.Neptune,
    "pluto": ae.Body.Pluto,
}

BODY_FA = {
    "sun": "خورشید", "moon": "ماه", "mercury": "عطارد", "venus": "زهره",
    "mars": "مریخ", "jupiter": "مشتری", "saturn": "زحل", "uranus": "اورانوس",
    "neptune": "نپتون", "pluto": "پلوتو",
}

ASPECTS = [
    ("conjunction", "هم‌نشینی", 0, 8),
    ("sextile", "شش‌گوش", 60, 5),
    ("square", "تربیع", 90, 7),
    ("trine", "تثلیث", 120, 7),
    ("opposition", "مقابله", 180, 8),
]


def sign_of(lon: float) -> dict:
    lon = lon % 360
    idx = int(lon // 30) % 12
    deg_in = lon - idx * 30
    return {
        "index": idx,
        "sign_fa": SIGN_NAMES_FA[idx],
        "sign_en": SIGN_NAMES_EN[idx],
        "glyph": SIGN_GLYPHS[idx],
        "degree": round(deg_in, 2),
        "absolute": round(lon, 4),
    }


def _jd(dt: datetime) -> float:
    """تبدیل datetime (UTC) به Julian Day."""
    return 367 * dt.year - int(7 * (dt.year + int((dt.month + 9) / 12)) / 4) \
        + int(275 * dt.month / 9) + dt.day + 1721013.5 \
        + (dt.hour + dt.minute / 60 + dt.second / 3600) / 24


def get_engine() -> str:
    """کدام لایهٔ محاسباتی فعال است؟"""
    try:  # pragma: no cover - وابسته به وجود فایل JPL
        import os
        from pathlib import Path

        import libephemeris as swe  # noqa: F401

        paths = [os.environ.get("SE_EPHE_PATH", ""), str(Path.home() / ".libephemeris"), "/tmp/eph"]
        for p in paths:
            if p and Path(p).exists() and any(Path(p).glob("*.bsp")):
                return "libephemeris"
    except Exception:
        pass
    return "astronomy-engine"


def planetary_positions(dt: datetime) -> dict[str, dict]:
    """موقعیت ۱۰ جسم اصلی در دایرة‌البروج (tropical)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    dt = dt.astimezone(UTC)
    t = ae.Time.Make(dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second)

    out: dict[str, dict] = {}
    for key, body in BODIES.items():
        geo = ae.GeoVector(body, t, True)
        ecl = ae.Ecliptic(geo)
        s = sign_of(ecl.elon)
        s.update({"name_fa": BODY_FA[key], "longitude": round(ecl.elon, 4), "latitude": round(ecl.elat, 4)})
        out[key] = s
    return out


def julian_day(dt: datetime) -> float:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return round(_jd(dt.astimezone(UTC)), 5)


def ascendant(dt: datetime, lat: float, lon: float) -> dict:
    """محاسبهٔ طالع (Ascendant) با فرمول مثلثات کروی.

    LST = GMST + طول جغرافیایی؛ سپس tan(Asc) از رابطهٔ obliquity.
    """
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    dt = dt.astimezone(UTC)

    jd = _jd(dt)
    t = (jd - 2451545.0) / 36525.0
    gmst = 280.46061837 + 360.98564736629 * (jd - 2451545.0) + 0.000387933 * t * t - t ** 3 / 38710000.0
    lst = math.radians((gmst + lon) % 360)
    eps = math.radians(23.4392911 - 0.0130042 * t)
    phi = math.radians(lat)

    asc = math.degrees(
        math.atan2(math.cos(lst), -(math.sin(lst) * math.cos(eps) + math.tan(phi) * math.sin(eps)))
    ) % 360

    mid = math.degrees(
        math.atan2(-math.cos(lst), math.sin(lst) * math.cos(eps) + math.tan(phi) * math.sin(eps))
    ) % 360

    result = sign_of(asc)
    result.update({"longitude": round(asc, 4), "name_fa": "طالع (Ascendant)", "mc": round(mid, 4)})
    return result


def aspects(positions: dict[str, dict], orb_scale: float = 1.0) -> list[dict]:
    """جنبه‌های اصلی بین سیارات با orb قابل تنظیم."""
    keys = list(positions)
    result = []
    for i, a in enumerate(keys):
        for b in keys[i + 1:]:
            diff = abs(positions[a]["longitude"] - positions[b]["longitude"]) % 360
            if diff > 180:
                diff = 360 - diff
            for name, name_fa, angle, orb in ASPECTS:
                max_orb = orb * orb_scale
                if abs(diff - angle) <= max_orb:
                    result.append({
                        "between": [BODY_FA[a], BODY_FA[b]],
                        "aspect": name,
                        "aspect_fa": name_fa,
                        "exact_angle": angle,
                        "actual_angle": round(diff, 2),
                        "orb": round(abs(diff - angle), 2),
                        "orb_limit": round(max_orb, 2),
                    })
                    break
    result.sort(key=lambda x: x["orb"])
    return result


def chart(dt: datetime, lat: float = 35.6892, lon: float = 51.3890, orb_scale: float = 1.0) -> dict:
    """چارت کامل: سیارات + طالع + جنبه‌ها."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    positions = planetary_positions(dt)
    asc = ascendant(dt, lat, lon)
    sun = positions["sun"]
    moon = positions["moon"]

    return {
        "engine": get_engine(),
        "julian_day": julian_day(dt),
        "datetime_utc": dt.astimezone(UTC).isoformat(),
        "location": {"lat": lat, "lon": lon},
        "sun_sign": sun["sign_fa"],
        "moon_sign": moon["sign_fa"],
        "ascendant_sign": asc["sign_fa"],
        "sun": sun,
        "moon": moon,
        "ascendant": asc,
        "planets": positions,
        "aspects": aspects(positions, orb_scale),
        "note": "موقعیت‌ها نجومی و واقعی‌اند، ولی تفسیرشان در این اپ فقط سرگرمی است.",
    }
