"""Abjad (حساب جُمَّل) engine — ابجد صغیر و کبیر.

منبع جدول: پاسخ رسمی پایگاه حوزه به پرسش «جایگاه حروف گچپژ در چینش ابجد»:
https://www.hawzahnews.com/fa/news/3681522

قواعد پیاده‌شده:
- حروف عربی/فارسی هم‌شکل با یک ارزش شمرده می‌شوند (ا/أ/إ/آ → الف ...).
- «ی» فارسی و عربی یک ارزش دارند (ی/ي/ئ/ى).
- «ک» فارسی و «ك» عربی یک ارزش دارند.
- «ه» و «ة» و «ۀ» هم‌ارزش‌اند.
- چهار حرف فارسی «پ، چ، ژ، گ» در چینش ابجد جایگاه ندارند → ساقط (۰).
- «ء» (همزه) مستقل شمرده نمی‌شود.
"""

from __future__ import annotations

import re
import unicodedata

# --- جدول ابجد کبیر (ترتیب کلاسیک: ابجد هوز حطي كلمن سعفص قرشت ثخذ ضظغ) ---
KABIR: dict[str, int] = {
    "ا": 1, "ب": 2, "ج": 3, "د": 4, "ه": 5, "و": 6, "ز": 7, "ح": 8, "ط": 9,
    "ی": 10, "ک": 20, "ل": 30, "م": 40, "ن": 50, "س": 60, "ع": 70, "ف": 80,
    "ص": 90, "ق": 100, "ر": 200, "ش": 300, "ت": 400, "ث": 500, "خ": 600,
    "ذ": 700, "ض": 800, "ظ": 900, "غ": 1000,
}

# --- جدول ابجد صغیر (مبنا: باقی‌ماندهٔ ارزش کبیر بر ۹، ساقط‌ها صفر) ---
SAGHIR: dict[str, int] = {
    "ا": 1, "ب": 2, "ج": 3, "د": 4, "ه": 5, "و": 6, "ز": 7, "ح": 8, "ط": 9,
    "ی": 10, "ک": 8, "ل": 6, "م": 4, "ن": 2, "س": 0, "ع": 10, "ف": 8,
    "ص": 6, "ق": 4, "ر": 8, "ش": 0, "ت": 4, "ث": 8, "خ": 0, "ذ": 4,
    "ض": 8, "ظ": 0, "غ": 4,
}

# حروف فارسی که در ابجد ساقط‌اند (به‌صراحت، تا در «حروف ناشناخته» گم نشوند)
SAGHIT_LETTERS = {"پ", "چ", "ژ", "گ"}

# هم‌ارزش‌سازی نویسه‌های عربی/فارسی
_NORMALIZE_MAP = {
    "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ا": "ا",
    "ي": "ی", "ئ": "ی", "ى": "ی", "ے": "ی",
    "ك": "ک", "ة": "ه", "ۀ": "ه", "ھ": "ه",
    "ؤ": "و",
}

# اعراب و علائم
_DIACRITICS = re.compile(r"[\u064B-\u065F\u0670\u0640\u06D6-\u06ED\u200c\u200d]")

MASTER_NUMBERS = {11, 22, 33}


def normalize_name(name: str) -> str:
    """یکسان‌سازی نویسه‌ها: حذف اعراب/نیم‌فاصله، هم‌ارزش‌سازی ی/ک/ه/ا."""
    s = unicodedata.normalize("NFKC", name or "").strip()
    s = _DIACRITICS.sub("", s)
    out = []
    for ch in s:
        out.append(_NORMALIZE_MAP.get(ch, ch))
    return "".join(out)


def letters_of(name: str) -> list[str]:
    """حروف معنادار نام را برمی‌گرداند (بدون فاصله/نقطه/رقم)."""
    return [c for c in normalize_name(name) if c.isalpha() and c != "ء"]


def reduce_number(n: int, keep_master: bool = True) -> int:
    """کاهش عدد به یک رقم؛ اعداد اصلی ۱۱/۲۲/۳۳ حفظ می‌شوند."""
    if n <= 0:
        return 0
    while n > 9:
        if keep_master and n in MASTER_NUMBERS:
            return n
        n = sum(int(d) for d in str(n))
    return n


def compute(name: str, keep_master: bool = True) -> dict:
    """محاسبهٔ ابجد کبیر و صغیر برای یک نام.

    خروجی شامل مجموع خام، مقدار کاهش‌یافته و ریز محاسبهٔ هر حرف است.
    """
    letters = letters_of(name)
    if not letters:
        raise ValueError("برای محاسبهٔ ابجد حداقل یک حرف لازم است.")

    breakdown: list[dict] = []
    total_kabir = 0
    total_saghir = 0
    for ch in letters:
        if ch in SAGHIT_LETTERS:
            k = g = 0
        elif ch in KABIR:
            k = KABIR[ch]
            g = SAGHIR[ch]
        else:
            # حرف ناشناخته (مثلاً لاتین) — در محاسبه وارد نمی‌شود
            continue
        total_kabir += k
        total_saghir += g
        breakdown.append({"letter": ch, "kabir": k, "saghir": g})

    if not breakdown:
        raise ValueError("در نام واردشده هیچ حرف فارسی/عربی قابل محاسبه پیدا نشد.")

    return {
        "name": normalize_name(name),
        "letters": breakdown,
        "saghit_letters_found": sorted({b["letter"] for b in breakdown if b["letter"] in SAGHIT_LETTERS}),
        "kabir": {
            "total": total_kabir,
            "reduced": reduce_number(total_kabir, keep_master),
        },
        "saghir": {
            "total": total_saghir,
            "reduced": reduce_number(total_saghir, keep_master),
        },
        "note": "حروف پ، چ، ژ، گ در ابجد ساقط‌اند و ارزش صفر دارند.",
    }
