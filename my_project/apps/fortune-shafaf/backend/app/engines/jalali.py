"""Jalali (شمسی) ↔ Gregorian — تبدیل دقیق بدون وابستگی خارجی.

پیاده‌سازی الگوریتم رسمی تقویم جلالی (پرتُ «jalaali-js» از Khashayar Pourhashemi،
بر مبنای کار Borkowski و Birashk). این الگوریتم همان چیزی است که در
`jdate`/`persian-date` و اکثر کتابخانه‌های ایرانی استفاده می‌شود.

نکات:
- سال ۱۳۷۰ تا ۱۵۰۰ (و عملاً ۱۲۰۰ تا ۱۶۰۰) پشتیبانی می‌شود.
- ۶ ماه اول ۳۱ روز، ۵ ماه دوم ۳۰ روز، ماه دوازدهم ۲۹ یا ۳۰ روز (سال کبیسه).
- کبیسه‌های معروف: ۱۳۹۹، ۱۴۰۳، ۱۴۰۸.
"""

from __future__ import annotations

import re
from datetime import date

BREAKS = [-61, 9, 38, 199, 426, 686, 756, 818, 1111, 1181, 1210,
          1635, 2060, 2097, 2192, 2262, 2324, 2394, 2456, 3178]

MONTH_NAMES = ["فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
               "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند"]

WEEKDAYS = ["شنبه", "یکشنبه", "دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه"]

MIN_YEAR, MAX_YEAR = 1200, 1599


def _div(a: int, b: int) -> int:
    """تقسیم صحیح با کوتاه‌سازی به سمت صفر — دقیقاً مثل `~~(a/b)` در جاوااسکریپت.

    نکته: `//` پایتون برای اعداد منفی به سمت منهای بی‌نهایت گرد می‌کند و
    الگوریتم جلالی را یک روز/یک سال جابه‌جا می‌کند. پس اینجا صریحاً trunc می‌کنیم.
    """
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b >= 0) else -q


def _mod(a: int, b: int) -> int:
    """باقیمانده با علامت مقسوم — مثل `%` در جاوااسکریپت."""
    return a - _div(a, b) * b


def jal_cal(jy: int) -> dict:
    """محاسبهٔ کبیسه‌بودن و روز شروع سال جلالی."""
    if jy < MIN_YEAR or jy > MAX_YEAR:
        raise ValueError(f"سال شمسی باید بین {MIN_YEAR} و {MAX_YEAR} باشد.")

    bl = len(BREAKS)
    gy = jy + 621
    leap_j = -14
    jp = BREAKS[0]
    jump = 0

    for i in range(1, bl):
        jm = BREAKS[i]
        jump = jm - jp
        if jy < jm:
            break
        leap_j += _div(jump, 33) * 8 + _div(_mod(jump, 33), 4)
        jp = jm

    n = jy - jp
    leap_j += _div(n, 33) * 8 + _div(_mod(n, 33) + 3, 4)
    if _mod(jump, 33) == 4 and jump - n == 4:
        leap_j += 1

    leap_g = _div(gy, 4) - _div((_div(gy, 100) + 1) * 3, 4) - 150
    march = 20 + leap_j - leap_g

    if jump - n < 6:
        n = n - jump + _div(jump + 4, 33) * 33
    leap = _mod(_mod(n + 1, 33) - 1, 4)
    if leap == -1:
        leap = 4

    return {"leap": leap, "gy": gy, "march": march}


def is_leap(jy: int) -> bool:
    """آیا سال شمسی کبیسه است؟ (اسفند ۳۰ روز)"""
    return jal_cal(jy)["leap"] == 0


def month_length(jy: int, jm: int) -> int:
    if not 1 <= jm <= 12:
        raise ValueError("ماه شمسی باید بین ۱ و ۱۲ باشد.")
    if jm <= 6:
        return 31
    if jm <= 11:
        return 30
    return 30 if is_leap(jy) else 29


def g2d(gy: int, gm: int, gd: int) -> int:
    """میلادی → شمارهٔ روز جولیَن."""
    d = _div((gy + _div(gm - 8, 6) + 100100) * 1461, 4) + _div(153 * _mod(gm + 9, 12) + 2, 5) + gd - 34840408
    return d - _div(_div(gy + 100100 + _div(gm - 8, 6), 100) * 3, 4) + 752


def d2g(jdn: int) -> tuple[int, int, int]:
    """شمارهٔ روز جولیَن → میلادی."""
    j = 4 * jdn + 139361631
    j = j + _div(_div(4 * jdn + 183187720, 146097) * 3, 4) * 4 - 3908
    i = _div(_mod(j, 1461), 4) * 5 + 308
    gd = _div(_mod(i, 153), 5) + 1
    gm = _mod(_div(i, 153), 12) + 1
    gy = _div(j, 1461) - 100100 + _div(8 - gm, 6)
    return gy, gm, gd


def j2d(jy: int, jm: int, jd: int) -> int:
    r = jal_cal(jy)
    return g2d(r["gy"], 3, r["march"]) + (jm - 1) * 31 - _div(jm, 7) * (jm - 7) + jd - 1


def d2j(jdn: int) -> tuple[int, int, int]:
    gy, _, _ = d2g(jdn)
    jy = gy - 621
    r = jal_cal(jy)
    jdn1f = g2d(gy, 3, r["march"])
    k = jdn - jdn1f

    if k >= 0:
        if k <= 185:
            return jy, 1 + _div(k, 31), _mod(k, 31) + 1
        k -= 186
    else:
        jy -= 1
        k += 179
        if r["leap"] == 1:
            k += 1

    return jy, 7 + _div(k, 30), _mod(k, 30) + 1


# ----------------------------- API عمومی -----------------------------
def jalali_to_gregorian(jy: int, jm: int, jd: int) -> date:
    """تبدیل تاریخ شمسی به میلادی (با اعتبارسنجی کامل)."""
    if not MIN_YEAR <= jy <= MAX_YEAR:
        raise ValueError(f"سال شمسی باید بین {MIN_YEAR} و {MAX_YEAR} باشد.")
    if not 1 <= jm <= 12:
        raise ValueError("ماه شمسی باید بین ۱ تا ۱۲ باشد.")
    ml = month_length(jy, jm)
    if not 1 <= jd <= ml:
        raise ValueError(f"روز برای {MONTH_NAMES[jm - 1]} {jy} باید بین ۱ تا {ml} باشد.")

    gy, gm, gd = d2g(j2d(jy, jm, jd))
    return date(gy, gm, gd)


def gregorian_to_jalali(d: date) -> tuple[int, int, int]:
    """تبدیل تاریخ میلادی به شمسی."""
    return d2j(g2d(d.year, d.month, d.day))


def today_jalali(today: date | None = None) -> tuple[int, int, int]:
    return gregorian_to_jalali(today or date.today())


def format_jalali(jy: int, jm: int, jd: int, with_month_name: bool = True) -> str:
    if with_month_name:
        return f"{jd} {MONTH_NAMES[jm - 1]} {jy}"
    return f"{jy:04d}/{jm:02d}/{jd:02d}"


def weekday_fa(d: date) -> str:
    """روز هفتهٔ فارسی (شنبه = ۰)."""
    return WEEKDAYS[(d.weekday() + 2) % 7]


_FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def normalize_digits(text: str) -> str:
    return (text or "").translate(_FA_DIGITS).strip()


def parse_jalali(value: str) -> date:
    """پارس تاریخ شمسی از رشته — پشتیبانی از ۱۴۰۳/۰۵/۱۴ ، 1403-5-14 ، ۱۴۰۳.۰۵.۱۴"""
    s = normalize_digits(value)
    if not s:
        raise ValueError("تاریخ شمسی خالی است.")
    parts = re.split(r"[/\-.]", s)
    if len(parts) != 3:
        raise ValueError("قالب تاریخ شمسی باید به شکل ۱۴۰۳/۰۵/۱۴ باشد.")
    try:
        jy, jm, jd = (int(p) for p in parts)
    except ValueError as exc:
        raise ValueError("تاریخ شمسی باید فقط شامل عدد باشد.") from exc
    return jalali_to_gregorian(jy, jm, jd)


def describe(d: date) -> dict:
    """توصیف کامل یک تاریخ در هر دو تقویم (برای نمایش در UI)."""
    jy, jm, jd = gregorian_to_jalali(d)
    return {
        "gregorian": d.isoformat(),
        "gregorian_fa": f"{d.year}-{d.month:02d}-{d.day:02d}",
        "jalali": f"{jy:04d}/{jm:02d}/{jd:02d}",
        "jalali_digits": [jy, jm, jd],
        "jalali_text": format_jalali(jy, jm, jd),
        "month_name": MONTH_NAMES[jm - 1],
        "weekday": weekday_fa(d),
        "leap_year": is_leap(jy),
        "age": _age(d),
    }


def _age(d: date, today: date | None = None) -> int:
    today = today or date.today()
    years = today.year - d.year - ((today.month, today.day) < (d.month, d.day))
    return max(years, 0)
