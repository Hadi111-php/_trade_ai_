"""رجیستری موتورها — قلب سیستم ماژولار.

هر ماژول یک `engine` انتخاب می‌کند و یک `fields_json` تعریف می‌کند. ادمین
می‌تواند بدون نوشتن کد، ماژول تازه بسازد؛ فقط از میان این موتورها انتخاب می‌کند
و می‌گوید چه فیلدهایی لازم است.

قرارداد هر موتور:
    compute(inputs: dict, config: dict) -> dict
        - inputs: مقادیر فیلدها بعد از اعتبارسنجی و تبدیل (تاریخ‌ها datetime.date)
        - config: پارامترهای ماژول (مثلاً {"system": "chaldean"})
    خروجی: {
        "facts": [str, ...],        # جمله‌های واقعیتِ محاسبه‌شده (عددی/نجومی)
        "numbers": [int, ...],      # اعداد برای هم‌خوانی لحن متن
        "sign": str | None,         # برج (برای هم‌خوانی لحن)
        "data": {...},              # جزئیات ساختاریافته برای نمایش/داشبورد
        "theme": str | None,        # مضمون دلخواه (اختیاری)
    }

برای افزودن موتور جدید کافی است یک تابع بنویسی و در `ENGINES` ثبت کنی.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date

from app.engines import abjad as abjad_engine
from app.engines import astro, chinese, numerology, tarot, zodiac
from app.engines.jalali import describe, format_jalali, gregorian_to_jalali, weekday_fa

EngineFn = Callable[[dict, dict], dict]


# ------------------------------- کمکی‌ها -------------------------------
def _name(inputs: dict) -> str:
    return (inputs.get("full_name") or inputs.get("name") or "دوست خوبم").strip()


def _birth(inputs: dict) -> date | None:
    for key in ("birth_date", "date"):
        value = inputs.get(key)
        if isinstance(value, date):
            return value
    return None


def _sign_of(d: date | None) -> str | None:
    return zodiac.compute(d)["sign_fa"] if d else None


# ------------------------------- موتورها -------------------------------
def engine_full_profile(inputs: dict, config: dict) -> dict:
    """پروندهٔ کامل: ابجد + عددشناسی + برج + چینی در یک گزارش."""
    name = _name(inputs)
    d = _birth(inputs)
    system = config.get("system", "pythagorean")

    ab = abjad_engine.compute(name)
    facts = [
        f"ابجد کبیر نامت {ab['kabir']['total']} است که به {ab['kabir']['reduced']} می‌رسد",
        f"ابجد صغیر {ab['saghir']['reduced']}",
    ]
    numbers = [ab["kabir"]["reduced"], ab["saghir"]["reduced"]]
    data = {"abjad": ab}
    sign = None

    if d:
        num = numerology.compute(d, name, system)
        z = zodiac.compute(d)
        ch = chinese.compute(d)
        sign = z["sign_fa"]
        numbers += [num["life_path"], num["expression"]]
        facts += [
            f"مسیر زندگی {num['life_path']}",
            f"عدد بیان {num['expression']}",
            f"خورشید هنگام تولدت در {z['sign_fa']} بود",
            f"در تقویم چینی سال {ch['animal_fa']} ({ch['element_fa']})",
        ]
        data |= {"numerology": num, "zodiac": z, "chinese": ch, "birth": describe(d)}

    return {"facts": facts, "numbers": numbers, "sign": sign, "data": data}


def engine_abjad(inputs: dict, config: dict) -> dict:
    name = _name(inputs)
    r = abjad_engine.compute(name)
    kab, sag = r["kabir"]["reduced"], r["saghir"]["reduced"]
    return {
        "facts": [
            f"ارزش ابجد کبیر «{name}» {r['kabir']['total']} و کاهش‌یافته‌اش {kab} است",
            f"ارزش صغیر {r['saghir']['total']} و کاهش‌یافته‌اش {sag} است",
        ],
        "numbers": [kab, sag],
        "data": r,
    }


def engine_numerology(inputs: dict, config: dict) -> dict:
    name = _name(inputs)
    d = _birth(inputs)
    if not d:
        raise ValueError("برای عددشناسی تاریخ تولد لازم است.")
    system = inputs.get("system") or config.get("system", "pythagorean")
    r = numerology.compute(d, name, system)
    return {
        "facts": [
            f"مسیر زندگی‌ات {r['life_path']} است",
            f"عدد بیان {r['expression']}",
            f"عدد روح {r['soul_urge']}",
            f"عدد شخصیت {r['personality']}",
        ],
        "numbers": [r["life_path"], r["expression"], r["soul_urge"]],
        "data": r | {"birth": describe(d)},
    }


def engine_tarot(inputs: dict, config: dict) -> dict:
    spread = inputs.get("spread") or config.get("spread", "three")
    draw = tarot.draw(spread)
    cards = draw["cards"]
    names = "، ".join(f"{c['name']} ({'رو‌به‌رو' if c['orientation'] == 'upright' else 'برگشته'})" for c in cards)
    return {
        "facts": [f"کارت‌های انتخابی: {names}"],
        "numbers": [c["number"] for c in cards if isinstance(c.get("number"), int)],
        "theme": None,
        "data": draw,
    }


def engine_astro(inputs: dict, config: dict) -> dict:
    d = _birth(inputs)
    if not d:
        raise ValueError("برای چارت نجومی تاریخ تولد لازم است.")
    from datetime import datetime, timedelta

    birth_time = inputs.get("birth_time") or config.get("default_time") or "12:00"
    if hasattr(birth_time, "strftime"):
        birth_time = birth_time.strftime("%H:%M")
    hh, mm = (int(x) for x in str(birth_time).split(":"))
    offset = float(inputs.get("utc_offset", config.get("utc_offset", 3.5)))
    lat = float(inputs.get("lat", config.get("lat", 35.6892)))
    lon = float(inputs.get("lon", config.get("lon", 51.389)))

    local = datetime(d.year, d.month, d.day, hh, mm, tzinfo=UTC)
    chart = astro.chart(local - timedelta(hours=offset), lat=lat, lon=lon)
    chart["local_time"] = f"{hh:02d}:{mm:02d}"
    chart["birth"] = describe(d)

    return {
        "facts": [
            f"خورشید در {chart['sun_sign']}",
            f"ماه در {chart['moon_sign']}",
            f"طالع در {chart['ascendant_sign']}",
            f"{len(chart['aspects'])} جنبهٔ اصلی بین سیارات دیده شد",
        ],
        "numbers": [zodiac.ORDER.index(chart["sun_sign"]) + 1, zodiac.ORDER.index(chart["moon_sign"]) + 1],
        "sign": chart["sun_sign"],
        "data": chart,
    }


def engine_zodiac_pair(inputs: dict, config: dict) -> dict:
    d = _birth(inputs)
    if not d:
        raise ValueError("برای این ماژول تاریخ تولد لازم است.")
    z = zodiac.compute(d)
    ch = chinese.compute(d)
    return {
        "facts": [
            f"برج غربی‌ات {z['sign_fa']} با عنصر {z['element']} و فرمانروای {z['ruler']}",
            f"در تقویم چینی سال {ch['animal_fa']} با عنصر {ch['element_fa']}",
        ],
        "numbers": [z["order"]],
        "sign": z["sign_fa"],
        "data": {"west": z, "chinese": ch, "birth": describe(d)},
    }


def engine_chinese(inputs: dict, config: dict) -> dict:
    d = _birth(inputs)
    if not d:
        raise ValueError("برای زودیاک چینی تاریخ تولد لازم است.")
    ch = chinese.compute(d)
    return {
        "facts": [f"حیوان سال تولدت {ch['animal_fa']} ({ch['animal_en']}) با عنصر {ch['element_fa']} است"],
        "numbers": [chinese.ANIMALS.index((ch["animal_fa"], ch["animal_en"], ch["emoji"])) + 1],
        "data": ch | {"birth": describe(d)},
    }


def engine_compatibility(inputs: dict, config: dict) -> dict:
    """سازگاری سرگرمی دو نام/دو تاریخ — بدون هیچ ادعای واقعی."""
    name1 = (inputs.get("name1") or inputs.get("full_name") or "").strip()
    name2 = (inputs.get("name2") or "").strip()
    if not name1 or not name2:
        raise ValueError("برای این ماژول دو نام لازم است.")

    a = abjad_engine.compute(name1)["kabir"]["reduced"]
    b = abjad_engine.compute(name2)["kabir"]["reduced"]
    diff = abs(a - b)
    score = 100 - (diff * 7) % 60
    score = max(35, min(96, score))  # هرگز ۰ یا ۱۰۰ مطلق — پیام اخلاقی

    d1, d2 = inputs.get("birth_date"), inputs.get("birth_date2")
    if isinstance(d1, date) and isinstance(d2, date):
        s1 = zodiac.ORDER.index(zodiac.compute(d1)["sign_fa"]) % 12
        s2 = zodiac.ORDER.index(zodiac.compute(d2)["sign_fa"]) % 12
        gap = min((s1 - s2) % 12, (s2 - s1) % 12)
        score = max(35, min(96, 100 - gap * 5))

    return {
        "facts": [
            f"ابجد کبیر «{name1}» به {a} و «{name2}» به {b} می‌رسد",
            f"هم‌خوانی سرگرمی این دو نام حدود {score}٪ برآورد شد (فقط برای خنده و گفتگو)",
        ],
        "numbers": [a, b, score],
        "data": {"name1": name1, "name2": name2, "abjad1": a, "abjad2": b, "score": score},
        "theme": "connect",
    }


def engine_daily_personal(inputs: dict, config: dict) -> dict:
    """فال روزانهٔ شخصی‌شده بر مبنای نام و تاریخ تولد (بدون ذخیرهٔ دادهٔ خام)."""
    from app.engines import daily as daily_engine
    from app.engines.narrative import person_seed

    name = _name(inputs)
    d = _birth(inputs)
    day = inputs.get("day") if isinstance(inputs.get("day"), date) else date.today()
    anon = str(person_seed(name, d.isoformat() if d else "", day.isoformat()))[:16]
    base = daily_engine.compute(anon, day)
    jy, jm, jd = gregorian_to_jalali(day)

    facts = [f"امروز {jd} {format_jalali(jy, jm, jd, True).split(' ', 1)[1]}، {weekday_fa(day)} است"]
    if d:
        z = zodiac.compute(d)
        facts.append(f"خورشیدت در {z['sign_fa']} است")
    return {
        "facts": facts,
        "numbers": base["lucky_numbers"] + [base["energy"]],
        "sign": zodiac.compute(d)["sign_fa"] if d else None,
        "data": base | {"jalali": describe(day)},
    }


ENGINES: dict[str, dict] = {
    "full_profile": {"fn": engine_full_profile, "label": "پروندهٔ کامل (ابجد + عدد + برج + چینی)",
                     "fields": ["full_name", "birth_date"], "theme": "full"},
    "abjad": {"fn": engine_abjad, "label": "ابجد صغیر و کبیر", "fields": ["full_name"], "theme": "abjad"},
    "numerology": {"fn": engine_numerology, "label": "عددشناسی (فیثاغورثی/کلدانی)",
                   "fields": ["full_name", "birth_date", "system"], "theme": "numerology"},
    "tarot": {"fn": engine_tarot, "label": "تاروت (۱ یا ۳ کارت)", "fields": ["spread", "question"], "theme": "tarot"},
    "astro": {"fn": engine_astro, "label": "چارت نجومی (سیارات، طالع، جنبه‌ها)",
              "fields": ["birth_date", "birth_time", "utc_offset"], "theme": "astro"},
    "zodiac_pair": {"fn": engine_zodiac_pair, "label": "زوج برجی (غربی + چینی)",
                    "fields": ["birth_date"], "theme": "zodiac"},
    "chinese": {"fn": engine_chinese, "label": "زودیاک چینی", "fields": ["birth_date"], "theme": "chinese"},
    "compatibility": {"fn": engine_compatibility, "label": "هم‌خوانی دو نام (سرگرمی)",
                      "fields": ["name1", "name2", "birth_date", "birth_date2"], "theme": "compat"},
    "daily_personal": {"fn": engine_daily_personal, "label": "فال روزانهٔ شخصی",
                       "fields": ["full_name", "birth_date"], "theme": "daily"},
}


def list_engines() -> list[dict]:
    return [
        {"key": key, "label": meta["label"], "fields": meta["fields"], "theme": meta["theme"]}
        for key, meta in ENGINES.items()
    ]


def run_engine(engine_key: str, inputs: dict, config: dict | None = None) -> dict:
    meta = ENGINES.get(engine_key)
    if not meta:
        raise ValueError(f"موتور ناشناخته: {engine_key}")
    result = meta["fn"](inputs, config or {})
    result.setdefault("theme", meta.get("theme"))
    result.setdefault("numbers", [])
    result.setdefault("facts", [])
    return result
