"""Chinese zodiac engine (زودیاک چینی).

از `lunar_python` استفاده می‌شود (تقویم قمری/شمسی + چرخهٔ شصت‌گانه) که
سال چینی را بر مبنای سال قمری و «لی‌چون» محاسبه می‌کند — دقیق‌تر از
تقسیم سادهٔ «سال تولد منهای ۱۹۰۰».
"""

from __future__ import annotations

from datetime import date

try:  # روی Termux در صورت نبود بستهٔ lunar_python
    from lunar_python import Solar
except ModuleNotFoundError as exc:  # pragma: no cover
    raise ModuleNotFoundError(
        "بستهٔ «lunar_python» نصب نیست. روی Termux: "
        "pip install lunar_python  (یا: bash scripts/termux/install.sh)"
    ) from exc

ANIMALS = [
    ("موش", "Rat", "🐀"),
    ("گاو", "Ox", "🐂"),
    ("ببر", "Tiger", "🐅"),
    ("خرگوش", "Rabbit", "🐇"),
    ("اژدها", "Dragon", "🐉"),
    ("مار", "Snake", "🐍"),
    ("اسب", "Horse", "🐎"),
    ("بز", "Goat", "🐐"),
    ("میمون", "Monkey", "🐒"),
    ("خروس", "Rooster", "🐓"),
    ("سگ", "Dog", "🐕"),
    ("خوک", "Pig", "🐖"),
]

# عنصر بر اساس رقم آخر سال شمسی‌قمری (چرخهٔ ۱۰ ساله)
ELEMENTS = [
    ("چوب", "Wood"), ("چوب", "Wood"),
    ("آتش", "Fire"), ("آتش", "Fire"),
    ("خاک", "Earth"), ("خاک", "Earth"),
    ("فلز", "Metal"), ("فلز", "Metal"),
    ("آب", "Water"), ("آب", "Water"),
]

# شاخهٔ زمینی (Branch) → حیوان، برای استخراج از گان‌ژی (دقیق‌تر از API مستقیم)
BRANCH_TO_ANIMAL = {
    "子": "موش", "丑": "گاو", "寅": "ببر", "卯": "خرگوش", "辰": "اژدها", "巳": "مار",
    "午": "اسب", "未": "بز", "申": "میمون", "酉": "خروس", "戌": "سگ", "亥": "خوک",
}

FUN = {
    "موش": "زرنگ و کنجکاو — امروز یک نکتهٔ تازه یاد بگیر.",
    "گاو": "صبور و استوار — امروز کارها را یکی‌یکی جلو ببر.",
    "ببر": "پر انرژی و شجاع — امروز یک «نه» مهربان بگو.",
    "خرگوش": "آرام و خوش‌سلیقه — امروز به خودت استراحت بده.",
    "اژدها": "پرشور و بلندپرواز — امروز یک ایدهٔ جسورانه بنویس.",
    "مار": "باریک‌بین و اندیشمند — امروز یک تصمیم کوچک را بازبینی کن.",
    "اسب": "آزاد و پرتحرک — امروز کمی بیشتر پیاده‌روی کن.",
    "بز": "هنرمند و مهربان — امروز یک کار خلاقانهٔ کوچک بکن.",
    "میمون": "بازیگوش و حل‌مسئله‌گر — امروز یک مشکل کوچک را شوخی‌وار حل کن.",
    "خروس": "منظم و دقیق — امروز یک کار عقب‌افتاده را تمام کن.",
    "سگ": "وفادار و همراه — امروز به یک دوست سر بزن.",
    "خوک": "بخشنده و خوش‌رو — امروز یک لطف کوچک بی‌مزد بکن.",
}


def compute(d: date) -> dict:
    solar = Solar.fromYmd(d.year, d.month, d.day)
    lunar = solar.getLunar()

    ganzhi = lunar.getYearInGanZhiByLiChun() or lunar.getYearInGanZhi()
    # حیوان از شاخهٔ زمینی گان‌ژی استخراج می‌شود (مبنای لی‌چون = سال چینی واقعی)
    animal_fa = BRANCH_TO_ANIMAL.get(ganzhi[1], "") if len(ganzhi) >= 2 else ""
    if animal_fa not in FUN:  # fallback به API تقویم، سپس تقسیم ساده
        animal_fa = lunar.getYearShengXiaoByLiChun()
    if animal_fa not in FUN:
        animal_fa = ANIMALS[(d.year - 1900) % 12][0]

    idx = [a[0] for a in ANIMALS].index(animal_fa)
    _, animal_en, emoji = ANIMALS[idx]
    # عنصر از چرخهٔ ۱۰ سالهٔ گان‌ژی
    stems = "甲乙丙丁戊己庚辛壬癸"
    stem_idx = stems.find(ganzhi[0]) if ganzhi else (d.year - 4) % 10
    element_fa, element_en = ELEMENTS[stem_idx % 10]

    return {
        "date": d.isoformat(),
        "animal_fa": animal_fa,
        "animal_en": animal_en,
        "emoji": emoji,
        "element_fa": element_fa,
        "element_en": element_en,
        "ganzhi": ganzhi,
        "lunar_year": lunar.getYear(),
        "fun_line": FUN[animal_fa],
        "note": "سال چینی بر مبنای تقویم قمری و آغاز لی‌چون محاسبه شده است؛ برای متولدان ژانویه/فوریه ممکن است با تقسیم سادهٔ سال تفاوت داشته باشد.",
        "disclaimer": "فقط سرگرمی — نه پیش‌بینی و نه توصیه.",
    }
