"""Daily fortune engine — فال روزانه با seed قطعی (بدون AI و بدون هزینه).

اصل طراحی: خروجی برای یک (anon_id, date) در تمام روز یکسان است، ولی برای
افراد مختلف متفاوت. هیچ داده شخصی لازم نیست و هیچ‌چیز ذخیره نمی‌شود.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import date

DAY_THEMES = [
    ("شروع تازه", "امروز یک قدم کوچک تازه بردار؛ لازم نیست همه‌چیز را یک‌جا عوض کنی."),
    ("لبخند کوچک", "یک لبخند یا سلام ساده می‌تواند حال کل روزت را عوض کند."),
    ("آرامش", "چند دقیقه سکوت و نفس عمیق، بهترین هدیهٔ امروز به خودت است."),
    ("کنجکاوی", "چیزی تازه یاد بگیر؛ حتی کوچک‌ترین چیزها هم ذهن را روشن می‌کنند."),
    ("دوستی", "به یک دوست قدیمی پیام بده؛ ارتباط‌ها بیشتر از آنچه فکر می‌کنی ارزش دارند."),
    ("خلاقیت", "امروز یک کار کوچک خلق کن؛ نقاشی، نوشتن، پختن یا هر چیز دیگر."),
    ("نظم", "یک گوشهٔ کوچک از زندگی‌ات را مرتب کن؛ ذهنت هم سبک‌تر می‌شود."),
    ("مهربانی", "یک لطف کوچک بی‌مزد بکن؛ حال خوب به خودت برمی‌گردد."),
    ("شجاعت", "یک «نه» مهربان بگو یا یک «بله» جسورانه؛ هر دو شجاعت می‌خواهند."),
    ("سپاسگزاری", "سه چیز کوچک را که امروز خوب بود بنویس."),
    ("حرکت", "کمی بیشتر پیاده‌روی کن؛ بدن و ذهن همراهان خوبی هستند."),
    ("استراحت", "به خودت اجازه بده استراحت کنی؛ خستگی هم بخشی از روز است."),
]

COLORS = ["آبی آسمانی", "سبز نعنایی", "زرد آفتابی", "نارنجی گرم", "بنفش ملایم", "صورتی هلویی", "سفید شیری", "فیروزه‌ای"]
LUCKY_NUMBERS = [1, 2, 3, 5, 7, 8, 9, 11, 12, 21, 22, 33]
MOODS = ["سبک", "پرانرژی", "آرام", "کنجکاو", "مهربان", "خلاق", "متمرکز", "بازیگوش"]
ELEMENTS_FA = ["آتش", "خاک", "باد", "آب"]


def anon_seed(anon_id: str, day: date) -> int:
    raw = f"{anon_id}:{day.isoformat()}:shafaf-v1".encode()
    return int.from_bytes(hashlib.blake2b(raw, digest_size=8).digest(), "big")


def new_anon_id() -> str:
    return secrets.token_hex(8)


def _pick(items: list, seed: int, salt: int) -> object:
    h = hashlib.blake2b(f"{seed}:{salt}".encode(), digest_size=4).digest()
    return items[int.from_bytes(h, "big") % len(items)]


def _pick_pair(items: list, seed: int) -> list:
    """دو عضو متمایز از لیست با ترتیب قطعی (بدون حلقهٔ بی‌پایان)."""
    i = int.from_bytes(hashlib.blake2b(f"{seed}:2".encode(), digest_size=4).digest(), "big") % len(items)
    j = int.from_bytes(hashlib.blake2b(f"{seed}:3".encode(), digest_size=4).digest(), "big") % (len(items) - 1)
    if j >= i:
        j += 1
    return [items[i], items[j]]


def compute(anon_id: str, day: date | None = None) -> dict:
    day = day or date.today()
    seed = anon_seed(anon_id, day)
    theme, message = _pick(DAY_THEMES, seed, 1)

    nums = _pick_pair(LUCKY_NUMBERS, seed)

    return {
        "date": day.isoformat(),
        "anon_id": anon_id,
        "theme": theme,
        "message": message,
        "color": _pick(COLORS, seed, 4),
        "mood": _pick(MOODS, seed, 5),
        "element": _pick(ELEMENTS_FA, seed, 6),
        "lucky_numbers": sorted(set(nums)),
        "energy": 40 + (seed % 61),  # عدد «انرژی» ۴۰ تا ۱۰۰؛ فقط سرگرمی
        "affirmation": "همین که امروز دوباره شروع کردی، کافی است.",
        "mode": "entertainment",
        "disclaimer": "🎲 این فال فقط برای سرگرمی است؛ هیچ پیش‌بینی یا توصیه‌ای در آن نیست.",
        "note": "فال امروز برای همین شناسهٔ ناشناس ثابت است و فردا عوض می‌شود.",
    }
