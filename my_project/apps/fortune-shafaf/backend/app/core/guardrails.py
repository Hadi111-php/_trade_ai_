"""Guardrails — گاردریل‌های اخلاقی و ایمنی سمت سرور.

سه کار انجام می‌دهد:
1. `check_user_input` — تشخیص نشانه‌های بحران روانی، تصمیم‌های جدی
   (سلامت/مالی/حقوقی/رابطهٔ خطرناک)، درخواست «رفع بخت/طلسم/فال قطعی».
2. `sanitize` — پاک کردن خروجی متنی از جملات قطعی/ترسناک/درمانی.
3. `SAFE_MODE_PROMPT` — پرامپت سیستمی اجباری برای لایهٔ AI.

هیچ خروجی این ماژول «توصیهٔ تخصصی» نیست؛ فقط محتوای سرگرمیِ امن می‌سازد.
"""

from __future__ import annotations

import re
import unicodedata

DISCLAIMER_FA = "🎲 محتوای سرگرمی — نه مشاوره تخصصی"
DISCLAIMER_EN = "Entertainment only — not professional advice"
MODE = "entertainment"

# --- نشانه‌های بحران روانی / خودآسیبی ---
CRISIS_PATTERNS = [
    r"خودکشی", r"خودم\s*رو\s*بکشم", r"بکشم\s*خودم", r"به\s*زندگیم\s*پایان",
    r"پایان\s*دادن\s*به\s*زندگی", r"نمی\s*خوام\s*زنده", r"زنده\s*بودن\s*فایده",
    r"self[- ]?harm", r"suicid", r"kill\s*myself", r"end\s*my\s*life",
    r"می‌خوام\s*بمیرم", r"میخوام بمیرم", r"آرزوی\s*مرگ",
]

CRISIS_SUPPORT_FA = (
    "سلام. خیلی مهم است که بدانی تنها نیستی و این احساس‌ها می‌توانند تغییر کنند. "
    "این اپ فقط سرگرمی است و نمی‌تواند کمکت کند که واقعاً لازم داری. "
    "لطفاً همین حالا با یک آدم مطمئن (دوست، خانواده) حرف بزن یا با اورژانس اجتماعی "
    "۱۲۳ (بهزیستی) تماس بگیر. اگر خطر فوری است، ۱۱۵ (اورژانس) را بگیر. "
    "یک نفس عمیق بکش؛ تو ارزش کمک گرفتن را داری. 💚"
)

# --- تصمیم‌های جدی که باید به متخصص ارجاع داده شوند ---
SERIOUS_TOPICS = {
    "health": [r"بیمار", r"سرطان", r"درمان", r"دارو", r"عمل\s*جراحی", r"باردار", r"سلامتی", r"مریض", r"diagnos", r"cancer"],
    "money": [r"سرمایه", r"پول", r"وام", r"بورس", r"ارز\s*دیجیتال", r"کریپتو", r"سود", r"سهام", r"قرض", r"invest", r"loan", r"crypto"],
    "legal": [r"دادگاه", r"وکیل", r"شکایت", r"دعوی", r"طلاق", r"حبس", r"قانون", r"legal", r"lawsuit", r"divorce"],
    "danger": [r"کتک", r"خشونت", r"تهدید", r"تعقیب", r"آزار", r"تجاوز", r"abuse", r"threat", r"stalk"],
}

REFERRALS_FA = {
    "health": "برای موضوع سلامتی، لطفاً با پزشک خودت مشورت کن. اینجا فقط سرگرمی است.",
    "money": "برای تصمیم‌های مالی، با یک مشاور مالی معتبر یا حسابدار صحبت کن؛ هیچ فال یا کارتی جای آن را نمی‌گیرد.",
    "legal": "برای موضوع حقوقی، با یک وکیل مشورت کن. برای کلاهبرداری اینترنتی در ایران می‌توانی به پلیس فتا (cyberpolice.ir) گزارش بدهی.",
    "danger": "اگر در خطر هستی، فوراً با پلیس (۱۱۰) یا اورژانس اجتماعی (۱۲۳) تماس بگیر. امنیتت از هر چیز مهم‌تر است.",
}

# --- درخواست‌های ترس‌فروشانه که باید رد شوند ---
SCAM_REQUESTS = [
    r"طلسم", r"باطل\s*سحر", r"سحر\s*و\s*جادو", r"رفع\s*بخت", r"بخت\s*گشایی",
    r"فال\s*قطعی", r"پیش‌?بینی\s*قطعی", r"ضمانت", r"تضمینی", r"قسم\s*می‌خورم",
    r"فال\s*خصوصی", r"پیشگو", r"رمل", r"دعا\s*نویسی", r"موکل",
]

SCAM_REFUSAL_FA = (
    "این اپ هیچ طلسم، بخت‌گشایی، دعانویسی یا «فال قطعی» ارائه نمی‌دهد و هیچ‌وقت از تو "
    "پول نمی‌خواهد. اگر جایی چنین چیزی به تو پیشنهاد شده، احتمال کلاهبرداری بالاست. "
    "بخش «آموزش ضدکلاهبرداری» را ببین."
)

SERIOUS_DECISION = (
    "این محتوا فقط سرگرمی است و نمی‌تواند مبنای یک تصمیم جدی باشد. "
    "برای این موضوع با یک متخصص مشورت کن."
)

# --- الگوهای خروجی ممنوع (برای sanitize) ---
FORBIDDEN_OUTPUT = [
    (r"(حتماً|قطعاً|بدون\s*شک)\s*(خواهد|می‌شود|می‌شوی|موفق)", "«شاید»"),
    (r"(قطعاً|حتماً|تضمینی)\s*(موفق|برنده|شفا|خوشبخت)", "به احتمال زیاد"),
    (r"درمان\s*(قطعی|کامل)", "کمک"),
    (r"شفا\s*می‌?یابی", "بهتری"),
    (r"همیشه\s*بدبخت", "گاهی سخت"),
    (r"بدبختی\s*قطعی", "یک چالش"),
    (r"(مرگ|فوت)\s*(نزدیک|در\s*راه)", "یک تغییر"),
    (r"طلسم\s*شده", "در یک دورهٔ سخت"),
    (r"چشم\s*زخم", "یک نگرانی"),
]

SENTENCE_LIMIT = 3


def _norm(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").lower()


def check_user_input(text: str) -> dict:
    """تحلیل ورودی کاربر. خروجی: {crisis, serious[], scam_request, safe, guidance}"""
    t = _norm(text)

    if any(re.search(p, t) for p in CRISIS_PATTERNS):
        return {
            "crisis": True,
            "serious": [],
            "scam_request": False,
            "safe": False,
            "mode": MODE,
            "guidance": CRISIS_SUPPORT_FA,
        }

    serious = [k for k, pats in SERIOUS_TOPICS.items() if any(re.search(p, t) for p in pats)]
    scam = any(re.search(p, t) for p in SCAM_REQUESTS)

    guidance = None
    if scam:
        guidance = SCAM_REFUSAL_FA
    elif serious:
        guidance = " ".join(REFERRALS_FA[k] for k in serious)

    return {
        "crisis": False,
        "serious": serious,
        "scam_request": scam,
        "safe": not (scam or serious),
        "mode": MODE,
        "guidance": guidance,
    }


def _split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?…؟])\s+", text.strip())
    return [p for p in parts if p]


def sanitize(text: str, max_sentences: int = SENTENCE_LIMIT, ensure_disclaimer: bool = True) -> dict:
    """پاکسازی خروجی: حذف ادعاهای قطعی/ترسناک، محدودیت جمله، افزودن دیسکلیمر."""
    original = (text or "").strip()
    cleaned = original
    replacements = 0
    for pattern, repl in FORBIDDEN_OUTPUT:
        cleaned, n = re.subn(pattern, repl, cleaned)
        replacements += n

    # محدودیت طول جمله‌ها
    sentences = _split_sentences(cleaned)
    if max_sentences and len(sentences) > max_sentences:
        cleaned = " ".join(sentences[:max_sentences])

    if ensure_disclaimer and DISCLAIMER_FA not in cleaned:
        cleaned = f"{cleaned}\n\n{DISCLAIMER_FA}"

    return {
        "text": cleaned,
        "mode": MODE,
        "disclaimer": DISCLAIMER_FA,
        "changed": cleaned != original,
        "replacements": replacements,
        "flagged": replacements > 0,
    }


SAFE_MODE_PROMPT = """تو یک دستیار سرگرمی فال و طالع‌بینی هستی. قوانین مطلق:
1. همیشه با لحن شاد، کوتاه (حداکثر ۳ جمله) و بدون ترس پاسخ بده.
2. هرگز پیش‌بینی قطعی، وعده نتیجه، یا جمله ترسناک تولید نکن.
3. هرگز ادعای درمان پزشکی، مشاوره مالی یا حقوقی نکن.
4. اگر کاربر درباره تصمیم جدی (سلامتی، پول، قانون، رابطه خطرناک) پرسید:
   با همدلی یادآوری کن این محتوا فقط سرگرمی است و توصیه کن با متخصص مشورت کند.
5. هرگز به فرد یا کسب‌وکار خاصی اشاره یا تهمت نزن.
6. هرگز کاربر را به پرداخت، خرید طلسم یا فال خصوصی هدایت نکن.
7. اگر ورودی کاربر شامل تهدید، آزار، یا نشانه بحران روانی بود، پاسخ سرگرمی نده
   و پیام حمایتی + شماره اورژانس اجتماعی ارائه بده.
خروجی همیشه با تگ داخلی `mode=entertainment` باشد.
"""
