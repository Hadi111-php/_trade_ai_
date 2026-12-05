"""Zodiac (برج فلکی غربی) engine.

بازه‌ها بر اساس تقسیم‌بندی رایج نجومی در تقویم میلادی (منبع: Bentley University).
توجه: مرز دقیق برج‌ها به سال و ساعت تولد بستگی دارد؛ برای همین خروجی
`boundary_warning` هم برمی‌گردد و محاسبهٔ دقیق‌تر از مسیر /astrology/chart
(با libephemeris) در دسترس است.
"""

from __future__ import annotations

from datetime import date

# (ماه شروع، روز شروع، نام فارسی، نام لاتین، نماد، عنصر، فرمانروا)
SIGNS = [
    (3, 21, "حمل", "Aries", "♈", "آتش", "مریخ"),
    (4, 21, "ثور", "Taurus", "♉", "خاک", "زهره"),
    (5, 21, "جوزا", "Gemini", "♊", "باد", "عطارد"),
    (6, 21, "سرطان", "Cancer", "♋", "آب", "ماه"),
    (7, 23, "اسد", "Leo", "♌", "آتش", "خورشید"),
    (8, 23, "سنبله", "Virgo", "♍", "خاک", "عطارد"),
    (9, 23, "میزان", "Libra", "♎", "باد", "زهره"),
    (10, 23, "عقرب", "Scorpio", "♏", "آب", "پلوتو"),
    (11, 23, "قوس", "Sagittarius", "♐", "آتش", "مشتری"),
    (12, 22, "جدی", "Capricorn", "♑", "خاک", "زحل"),
    (1, 20, "دلو", "Aquarius", "♒", "باد", "اورانوس"),
    (2, 20, "حوت", "Pisces", "♓", "آب", "نپتون"),
]

# ترتیب نجومی برج‌ها برای برگرداندن بازه‌ها به ترتیب سال
ORDER = ["حمل", "ثور", "جوزا", "سرطان", "اسد", "سنبله", "میزان", "عقرب", "قوس", "جدی", "دلو", "حوت"]

DESCRIPTIONS = {
    "حمل": "انرژی شروع و جسارت؛ سرگرمی امروزش: یک قدم کوچک تازه برداشتن.",
    "ثور": "آرامش و پایداری؛ سرگرمی امروزش: ساختن یک عادت کوچک و دلپذیر.",
    "جوزا": "کنجکاوی و گفتگو؛ سرگرمی امروزش: پرسیدن یک سؤال تازه.",
    "سرطان": "مهربانی و خانه؛ سرگرمی امروزش: دلجویی از یک دوست قدیمی.",
    "اسد": "درخشیدن و خلاقیت؛ سرگرمی امروزش: نشان دادن یک استعداد کوچک.",
    "سنبله": "دقت و نظم؛ سرگرمی امروزش: مرتب کردن یک گوشهٔ کوچک.",
    "میزان": "توازن و زیبایی؛ سرگرمی امروزش: ساختن یک لحظهٔ زیبا.",
    "عقرب": "عمق و دقت؛ سرگرمی امروزش: نوشتن یک فکر گذرا.",
    "قوس": "ماجراجویی و خوش‌بینی؛ سرگرمی امروزش: کشف یک مسیر تازه.",
    "جدی": "هدف‌گذاری و صبر؛ سرگرمی امروزش: نوشتن یک هدف کوچک.",
    "دلو": "نوآوری و دوستی؛ سرگرمی امروزش: به اشتراک گذاشتن یک ایده.",
    "حوت": "خیال و همدلی؛ سرگرمی امروزش: چند دقیقه موسیقی بی‌کلام.",
}


def _sign_for(d: date) -> tuple:
    """برج بر اساس (ماه، روز) با پشتیبانی از چرخش سال (دلو/حوت)."""
    table = [(m, day, (m, day, fa, en, glyph, el, ru)) for m, day, fa, en, glyph, el, ru in SIGNS]
    table.sort(key=lambda x: (x[0], x[1]))

    current = table[-1][2]  # پیش‌فرض: آخرین برج سال (حوت) برای اوایل ژانویه هم بررسی می‌شود
    for month, day, sign in table:
        if (d.month, d.day) >= (month, day):
            current = sign
    if (d.month, d.day) < (1, 20):  # ۱ تا ۱۹ ژانویه → جدی
        current = next(s for s in SIGNS if s[2] == "جدی")
    return current


def _range_text(fa: str) -> dict:
    idx = ORDER.index(fa)
    start = SIGNS[[s[2] for s in SIGNS].index(fa)]
    next_start = SIGNS[([s[2] for s in SIGNS].index(fa) + 1) % 12]
    end_day = next_start[1] - 1
    end_month = next_start[0]
    return {
        "start": f"{start[1]} {start[0]}",
        "end": f"{end_day} {end_month}",
        "next": ORDER[(idx + 1) % 12],
    }


def is_boundary(d: date) -> bool:
    """آیا تاریخ در ۲ روز اول/آخر یک برج است؟ (احتمال خطا در مرزها)"""
    for month, day, *_ in SIGNS:
        for delta in (-1, 0, 1):
            from datetime import timedelta

            cand = date(d.year, month, day) + timedelta(days=delta)
            if cand == d:
                return True
    return False


def compute(d: date) -> dict:
    _, _, fa, en, glyph, element, ruler = _sign_for(d)
    idx = ORDER.index(fa)
    return {
        "date": d.isoformat(),
        "sign_fa": fa,
        "sign_en": en,
        "glyph": glyph,
        "element": element,
        "ruler": ruler,
        "order": idx + 1,
        "range": _range_text(fa),
        "fun_line": DESCRIPTIONS[fa],
        "boundary_warning": is_boundary(d),
        "note": "مرز دقیق برج‌ها به ساعت و سال تولد بستگی دارد؛ این یک تقسیم‌بندی تقویمی است.",
    }


def all_signs() -> list[dict]:
    return [
        {
            "sign_fa": fa,
            "sign_en": en,
            "glyph": glyph,
            "element": element,
            "ruler": ruler,
            "range": _range_text(fa),
            "fun_line": DESCRIPTIONS[fa],
        }
        for _, _, fa, en, glyph, element, ruler in SIGNS
    ]
