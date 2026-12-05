"""Numerology engine — Pythagorean و Chaldean.

منابع فرمول‌ها: مستندات پکیج `numerology` (pub.dev) و پیاده‌سازی‌های مرجع.
- Life Path = مجموع همهٔ ارقام تاریخ تولد
- Expression/Destiny = مجموع همهٔ حروف نام کامل
- Soul Urge = فقط حروف صدادار
- Personality = فقط حروف بی‌صدا
- Attitude = روز + ماه
اعداد اصلی ۱۱، ۲۲، ۳۳ کاهش نمی‌یابند.
"""

from __future__ import annotations

import unicodedata
from datetime import date

MASTER_NUMBERS = {11, 22, 33}
VOWELS = set("AEIOU")

PYTHAGOREAN: dict[str, int] = {}
for _i, _ch in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZ"):
    PYTHAGOREAN[_ch] = (_i % 9) + 1

# Chaldean: مقادیر ۱..۸ (عدد ۹ در این نظام به حروف نسبت داده نمی‌شود)
CHALDEAN: dict[str, int] = {
    "A": 1, "I": 1, "J": 1, "Q": 1, "Y": 1,
    "B": 2, "K": 2, "R": 2,
    "C": 3, "G": 3, "L": 3, "S": 3,
    "D": 4, "M": 4, "T": 4,
    "E": 5, "H": 5, "N": 5, "X": 5,
    "U": 6, "V": 6, "W": 6,
    "O": 7, "Z": 7,
    "F": 8, "P": 8,
}

# نگاشت تقریبی فارسی → لاتین برای ورودی‌های فارسی (فقط برای همین موتور سرگرمی)
FA_TO_EN = {
    "ا": "A", "آ": "A", "ب": "B", "پ": "P", "ت": "T", "ث": "S", "ج": "J",
    "چ": "C", "ح": "H", "خ": "K", "د": "D", "ذ": "Z", "ر": "R", "ز": "Z",
    "ژ": "J", "س": "S", "ش": "S", "ص": "S", "ض": "Z", "ط": "T", "ظ": "Z",
    "ع": "A", "غ": "G", "ف": "F", "ق": "Q", "ک": "K", "ك": "K", "گ": "G",
    "ل": "L", "م": "M", "ن": "N", "و": "V", "ه": "H", "ی": "Y", "ي": "Y",
    "ء": "", "ئ": "Y", "ؤ": "V", "أ": "A", "إ": "A", "ة": "H",
}

SYSTEMS = {"pythagorean": PYTHAGOREAN, "chaldean": CHALDEAN}


def reduce_number(n: int, keep_master: bool = True) -> int:
    if n <= 0:
        return 0
    while n > 9:
        if keep_master and n in MASTER_NUMBERS:
            return n
        n = sum(int(d) for d in str(n))
    return n


def normalize_name(name: str) -> str:
    """حروف لاتین/فارسی را به حروف بزرگ لاتین تبدیل می‌کند."""
    s = unicodedata.normalize("NFKC", name or "").strip()
    out = []
    for ch in s:
        if ch.isascii() and ch.isalpha():
            out.append(ch.upper())
        elif ch in FA_TO_EN:
            out.append(FA_TO_EN[ch])
    return "".join(out)


def sum_letters(letters: str, system: str = "pythagorean", keep_master: bool = True) -> dict:
    table = SYSTEMS.get(system)
    if table is None:
        raise ValueError(f"سیستم عددشناسی ناشناخته: {system}")
    total = 0
    breakdown = []
    for ch in letters:
        val = table.get(ch)
        if val is None:
            continue
        total += val
        breakdown.append({"letter": ch, "value": val})
    return {"total": total, "reduced": reduce_number(total, keep_master) if total else 0, "breakdown": breakdown}


def life_path(d: date, keep_master: bool = True) -> int:
    """Life Path: مجموع ارقام روز، ماه و سال تولد."""
    digits = f"{d.day:02d}{d.month:02d}{d.year:04d}"
    total = sum(int(x) for x in digits)
    return reduce_number(total, keep_master)


def date_components(d: date, keep_master: bool = True) -> dict:
    return {
        "day": reduce_number(d.day, keep_master),
        "month": reduce_number(d.month, keep_master),
        "year": reduce_number(d.year, keep_master),
    }


def compute(birth_date: date, full_name: str, system: str = "pythagorean", keep_master: bool = True) -> dict:
    """محاسبهٔ کامل اعداد اصلی عددشناسی."""
    letters = normalize_name(full_name)
    if not letters:
        raise ValueError("برای محاسبهٔ عددشناسی نام کامل (لاتین یا فارسی) لازم است.")

    vowels = "".join(c for c in letters if c in VOWELS)
    consonants = "".join(c for c in letters if c not in VOWELS)

    expression = sum_letters(letters, system, keep_master)
    soul = sum_letters(vowels, system, keep_master)
    personality = sum_letters(consonants, system, keep_master)

    return {
        "system": system,
        "normalized_name": letters,
        "life_path": life_path(birth_date, keep_master),
        "expression": expression["reduced"],
        "soul_urge": soul["reduced"],
        "personality": personality["reduced"],
        "attitude": reduce_number(birth_date.day + birth_date.month, keep_master),
        "birth_day_number": reduce_number(birth_date.day, keep_master),
        "maturity": reduce_number(life_path(birth_date, keep_master) + expression["reduced"], keep_master),
        "details": {
            "expression": expression,
            "soul_urge": soul,
            "personality": personality,
            "birth_date": {"day": birth_date.day, "month": birth_date.month, "year": birth_date.year},
        },
        "note": "اعداد ۱۱، ۲۲ و ۳۳ «اعداد اصلی» هستند و کاهش داده نمی‌شوند.",
    }
