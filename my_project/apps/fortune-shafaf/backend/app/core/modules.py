"""سرویس ماژول‌ها: اعتبارسنجی فیلدها، seed ماژول‌های پیش‌فرض، تولید گزارش.

فلسفه: **همه‌چیز پارامتریک است.** ادمین یک ماژول می‌سازد (یا ویرایش می‌کند)،
فیلدهایش را با JSON تعریف می‌کند و یک موتور از `registry` انتخاب می‌کند.
کاربر فقط فیلدهایی را می‌بیند که ادمین برای همان ماژول تعریف کرده است.
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, date, datetime

from app.core.db import ModuleDefinition, Report
from app.core.guardrails import sanitize
from app.engines import jalali as jalali_engine
from app.engines.narrative import compose, person_seed
from app.engines.registry import ENGINES, run_engine

# ---------------------------- انواع فیلد ----------------------------
FIELD_TYPES = {
    "text": "متن کوتاه",
    "longtext": "متن بلند",
    "number": "عدد",
    "date_gregorian": "تاریخ میلادی",
    "date_jalali": "تاریخ شمسی",
    "time": "ساعت",
    "select": "انتخاب از گزینه‌ها",
    "multiselect": "چندانتخابی",
    "checkbox": "تیک",
    "range": "بازهٔ عددی",
}

MAX_FIELDS = 20
MAX_OPTIONS = 40
_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}$")


class FieldError(ValueError):
    """خطای اعتبارسنجی فیلد — به پیام فارسی برای کاربر تبدیل می‌شود."""


# ---------------------------- اعتبارسنجی تعریف فیلد ----------------------------
def validate_field_definition(field: dict, index: int) -> dict:
    if not isinstance(field, dict):
        raise FieldError(f"فیلد شمارهٔ {index + 1} باید یک آبجکت باشد.")

    key = str(field.get("key", "")).strip()
    if not _KEY_RE.match(key):
        raise FieldError(
            f"کلید فیلد «{key or index + 1}» نامعتبر است؛ فقط حروف کوچک انگلیسی، عدد و _ (۲ تا ۳۲ کاراکتر)."
        )

    ftype = field.get("type", "text")
    if ftype not in FIELD_TYPES:
        raise FieldError(f"نوع فیلد «{ftype}» پشتیبانی نمی‌شود. مجاز: {', '.join(FIELD_TYPES)}")

    out = {
        "key": key,
        "type": ftype,
        "label": str(field.get("label") or key)[:80],
        "placeholder": str(field.get("placeholder") or "")[:120],
        "help": str(field.get("help") or "")[:240],
        "required": bool(field.get("required", False)),
        "default": field.get("default"),
        "sensitive": bool(field.get("sensitive", False)),
        "system": str(field.get("system", ""))[:24],
    }

    if ftype in {"select", "multiselect"}:
        options = field.get("options") or []
        if not isinstance(options, list) or not options:
            raise FieldError(f"فیلد «{out['label']}» به لیست گزینه‌ها نیاز دارد.")
        if len(options) > MAX_OPTIONS:
            raise FieldError(f"فیلد «{out['label']}» حداکثر {MAX_OPTIONS} گزینه می‌تواند داشته باشد.")
        out["options"] = [
            {"value": str(o.get("value", ""))[:48], "label": str(o.get("label", o.get("value", "")))[:80]}
            if isinstance(o, dict) else {"value": str(o)[:48], "label": str(o)[:80]}
            for o in options
        ]
        values = {o["value"] for o in out["options"]}
        if out["default"] is not None and str(out["default"]) not in values:
            out["default"] = None

    if ftype == "range":
        out["min"] = float(field.get("min", 0))
        out["max"] = float(field.get("max", 100))
        out["step"] = float(field.get("step", 1))

    if ftype == "number":
        out["min"] = field.get("min")
        out["max"] = field.get("max")

    if out["default"] is not None:
        out["default"] = str(out["default"])[:120] if not isinstance(out["default"], (int, float, bool)) else out["default"]

    return out


def validate_schema(fields: list) -> list[dict]:
    if not isinstance(fields, list) or not fields:
        raise FieldError("ماژول باید حداقل یک فیلد داشته باشد.")
    if len(fields) > MAX_FIELDS:
        raise FieldError(f"هر ماژول حداکثر {MAX_FIELDS} فیلد می‌تواند داشته باشد.")
    cleaned = [validate_field_definition(f, i) for i, f in enumerate(fields)]
    keys = [f["key"] for f in cleaned]
    if len(set(keys)) != len(keys):
        raise FieldError("کلید فیلدها باید یکتا باشند.")
    return cleaned


# ---------------------------- اعتبارسنجی مقدار ورودی ----------------------------
def coerce_value(field: dict, raw) -> object:
    ftype = field["type"]
    label = field["label"]

    if ftype == "checkbox":
        return bool(raw) if raw is not None else bool(field.get("default", False))

    if raw is None or raw == "":
        return None

    if ftype == "text":
        value = str(raw).strip()
        if not value:
            return None
        if len(value) > 200:
            raise FieldError(f"«{label}» حداکثر ۲۰۰ کاراکتر است.")
        return value

    if ftype == "longtext":
        value = str(raw).strip()
        if len(value) > 3000:
            raise FieldError(f"«{label}» حداکثر ۳۰۰۰ کاراکتر است.")
        return value

    if ftype == "number":
        try:
            num = float(raw)
        except (TypeError, ValueError) as exc:
            raise FieldError(f"«{label}» باید عدد باشد.") from exc
        if field.get("min") is not None and num < float(field["min"]):
            raise FieldError(f"«{label}» نباید کمتر از {field['min']} باشد.")
        if field.get("max") is not None and num > float(field["max"]):
            raise FieldError(f"«{label}» نباید بیشتر از {field['max']} باشد.")
        return int(num) if num.is_integer() else num

    if ftype == "range":
        num = float(raw)
        if not field["min"] <= num <= field["max"]:
            raise FieldError(f"«{label}» باید بین {field['min']} و {field['max']} باشد.")
        return num

    if ftype == "date_jalali":
        try:
            parsed = jalali_engine.parse_jalali(str(raw))
        except ValueError as exc:
            raise FieldError(f"«{label}»: {exc}") from exc
        _assert_date_range(parsed, label)
        return parsed

    if ftype == "date_gregorian":
        text = jalali_engine.normalize_digits(str(raw))
        try:
            parsed = date.fromisoformat(text)
        except ValueError:
            parts = re.split(r"[/.\-]", text)
            if len(parts) != 3:
                raise FieldError(f"«{label}» باید به شکل ۱۹۹۰-۰۲-۱۰ باشد.") from None
            try:
                parsed = date(int(parts[0]), int(parts[1]), int(parts[2]))
            except ValueError as exc:
                raise FieldError(f"«{label}» تاریخ معتبری نیست.") from exc
        _assert_date_range(parsed, label)
        return parsed

    if ftype == "time":
        match = re.match(r"^([01]?\d|2[0-3]):([0-5]\d)$", str(raw).strip())
        if not match:
            raise FieldError(f"«{label}» باید به شکل ۰۸:۳۰ باشد.")
        return f"{int(match.group(1)):02d}:{match.group(2)}"

    if ftype == "select":
        value = str(raw)
        allowed = {o["value"] for o in field.get("options", [])}
        if value not in allowed:
            raise FieldError(f"مقدار «{label}» باید یکی از گزینه‌های مجاز باشد.")
        return value

    if ftype == "multiselect":
        values = raw if isinstance(raw, list) else [raw]
        allowed = {o["value"] for o in field.get("options", [])}
        out = [str(v) for v in values if str(v) in allowed]
        if len(out) != len(values):
            raise FieldError(f"در «{label}» مقدار غیرمجاز وجود دارد.")
        return out

    return raw


def _assert_date_range(d: date, label: str) -> None:
    if d.year < 1900:
        raise FieldError(f"«{label}» باید بعد از سال ۱۹۰۰ میلادی باشد.")
    if d > date.today():
        raise FieldError(f"«{label}» نمی‌تواند در آینده باشد.")


def coerce_inputs(fields: list[dict], raw: dict) -> dict:
    """اعتبارسنجی همهٔ ورودی‌ها؛ مقادیر پیش‌فرض و فیلدهای سیستمی اضافه می‌شوند."""
    raw = raw or {}
    out: dict = {}
    for field in fields:
        key = field["key"]
        raw_value = raw.get(key, field.get("default"))
        value = coerce_value(field, raw_value)
        if value is None and field.get("required"):
            raise FieldError(f"«{field['label']}» اجباری است.")
        if value is not None:
            out[key] = value
    return out


# ---------------------------- seed ماژول‌های پیش‌فرض ----------------------------
F_DATE_JALALI = {
    "key": "birth_date", "type": "date_jalali", "label": "تاریخ تولد (شمسی)", "required": True,
    "placeholder": "۱۴۰۳/۰۵/۱۴", "help": "تاریخ به‌صورت خودکار به میلادی تبدیل می‌شود.",
}
F_NAME = {"key": "full_name", "type": "text", "label": "نام و نام خانوادگی", "required": True,
          "placeholder": "مثلاً علی رضایی"}
F_TIME = {"key": "birth_time", "type": "time", "label": "ساعت تولد (اختیاری)",
          "help": "اگر وارد نشود، ۱۲:۰۰ فرض می‌شود و طالع تقریبی است."}

DEFAULT_MODULES = [
    {
        "key": "daily_personal", "title": "فال روزانهٔ من", "icon": "🌤️", "category": "daily",
        "engine": "daily_personal", "sort_order": 10,
        "description": "یک گزارش کوتاه و تازه برای امروز، مخصوص خودت.",
        "fields": [F_NAME, F_DATE_JALALI],
        "config": {"intro": "هر روز یک متن تازه برایت ساخته می‌شود، حتی با همان اطلاعات."},
    },
    {
        "key": "full_profile", "title": "پروندهٔ کامل من", "icon": "🔮", "category": "profile",
        "engine": "full_profile", "sort_order": 20,
        "description": "ابجد + عددشناسی + برج غربی + زودیاک چینی در یک گزارش.",
        "fields": [F_NAME, F_DATE_JALALI],
        "config": {"system": "pythagorean"},
    },
    {
        "key": "abjad", "title": "ابجد نام", "icon": "✒️", "category": "numerology",
        "engine": "abjad", "sort_order": 30,
        "description": "ارزش صغیر و کبیر نام، با پشتیبانی کامل حروف فارسی.",
        "fields": [F_NAME],
        "config": {},
    },
    {
        "key": "numerology", "title": "عددشناسی", "icon": "🔢", "category": "numerology",
        "engine": "numerology", "sort_order": 40,
        "description": "مسیر زندگی، بیان، روح، شخصیت، نگرش و بلوغ.",
        "fields": [
            F_NAME, F_DATE_JALALI,
            {"key": "system", "type": "select", "label": "سیستم عددشناسی", "default": "pythagorean",
             "options": [{"value": "pythagorean", "label": "فیثاغورثی"}, {"value": "chaldean", "label": "کلدانی"}]},
        ],
        "config": {},
    },
    {
        "key": "tarot", "title": "تاروت", "icon": "🃏", "category": "tarot",
        "engine": "tarot", "sort_order": 50,
        "description": "یک یا سه کارت از دست Rider-Waite-Smith.",
        "fields": [
            {"key": "spread", "type": "select", "label": "نوع پخش", "default": "three",
             "options": [{"value": "three", "label": "سه کارت — گذشته/حال/آینده"},
                         {"value": "single", "label": "یک کارت — پیام امروز"},
                         {"value": "yes_no", "label": "یک کارت — بله/خیر سرگرمی"}]},
            {"key": "question", "type": "text", "label": "موضوعی که در ذهنت است (اختیاری)", "placeholder": "مثلاً تمرکز روی چه باشد؟"},
        ],
        "config": {},
    },
    {
        "key": "astro", "title": "چارت نجومی", "icon": "🪐", "category": "astro",
        "engine": "astro", "sort_order": 60,
        "description": "موقعیت سیارات، طالع و جنبه‌ها بر اساس ساعت و مکان تولد.",
        "fields": [F_DATE_JALALI, F_TIME,
                   {"key": "utc_offset", "type": "number", "label": "اختلاف ساعت با UTC", "default": 3.5,
                    "min": -12, "max": 14}],
        "config": {"lat": 35.6892, "lon": 51.389},
    },
    {
        "key": "zodiac_pair", "title": "زوج برجی", "icon": "♈", "category": "astro",
        "engine": "zodiac_pair", "sort_order": 70,
        "description": "برج غربی و حیوان چینی در یک نگاه.",
        "fields": [F_DATE_JALALI],
        "config": {},
    },
    {
        "key": "compatibility", "title": "هم‌خوانی دو نام (سرگرمی)", "icon": "💫", "category": "fun",
        "engine": "compatibility", "sort_order": 80,
        "description": "یک عدد سرگرمی برای هم‌خوانی دو نام — بدون هیچ ادعای واقعی.",
        "fields": [
            {"key": "name1", "type": "text", "label": "نام اول", "required": True},
            {"key": "name2", "type": "text", "label": "نام دوم", "required": True},
        ],
        "config": {"warning": "این عدد فقط برای گفتگو و خنده است، نه مبنای تصمیم دربارهٔ یک رابطه."},
    },
]


def seed_default_modules(db) -> int:
    added = 0
    for spec in DEFAULT_MODULES:
        existing = db.query(ModuleDefinition).filter_by(key=spec["key"]).first()
        if existing:
            # فقط فیلدها را اگر خالی بودند پر می‌کنیم؛ تنظیمات ادمین را دست نمی‌زنیم
            if not existing.fields_json:
                existing.fields_json = validate_schema(spec["fields"])
            continue
        db.add(ModuleDefinition(
            key=spec["key"], title=spec["title"], description=spec["description"],
            icon=spec["icon"], category=spec["category"], engine=spec["engine"],
            fields_json=validate_schema(spec["fields"]), config_json=spec.get("config", {}),
            enabled=1, guest_allowed=1, sort_order=spec["sort_order"], is_system=1,
        ))
        added += 1
    db.commit()
    return added


# ---------------------------- تولید گزارش ----------------------------
def _preview(inputs: dict, fields: list[dict]) -> dict:
    """نسخهٔ قابل نمایش ورودی‌ها در داشبورد — فیلدهای حساس هش می‌شوند."""
    preview = {}
    for field in fields:
        key = field["key"]
        if key not in inputs:
            continue
        value = inputs[key]
        if field.get("sensitive"):
            preview[key] = {"hidden": True, "label": field["label"]}
        elif isinstance(value, date):
            preview[key] = jalali_engine.describe(value)
        else:
            preview[key] = value
    return preview


def generate_report(
    *,
    module: ModuleDefinition,
    inputs: dict,
    account=None,
    style: str | None = None,
    salt: int = 0,
    name_override: str | None = None,
) -> Report:
    """اجرای موتور + ساخت متن متنوع + ذخیره در تاریخچه."""
    config = module.config_json or {}
    result = run_engine(module.engine, inputs, config)

    person_name = (
        name_override
        or inputs.get("full_name")
        or inputs.get("name")
        or (f"{account.first_name} {account.last_name}" if account else None)
        or "دوست خوبم"
    )
    birth = None
    for key in ("birth_date", "date"):
        if isinstance(inputs.get(key), date):
            birth = inputs[key]
            break

    seed = person_seed(
        person_name,
        birth.isoformat() if birth else "",
        getattr(account, "mother_name", "") or "",
        module.key,
        # شناسهٔ حساب هم در seed می‌آید تا دو حساب با پروفایل یکسان متن یکسان نگیرند
        account.id if account else "guest",
    )
    narrative = compose(
        name=person_name,
        seed=seed,
        facts=result.get("facts", []),
        numbers=result.get("numbers", []),
        sign=result.get("sign"),
        style=style or (getattr(account, "style_pref", None) if account and account.style_pref != "auto" else None),
        salt=salt,
    )

    safe = sanitize(narrative["text"], max_sentences=12)
    title = f"{module.title}" + (f" — {person_name}" if person_name != "دوست خوبم" else "")
    text = safe["text"]
    if config.get("intro"):
        text = f"{config['intro']}\n\n{text}"

    inputs_repr = "|".join(f"{k}={v}" for k, v in sorted(inputs.items()) if k != "question")

    report = Report(
        account_id=account.id if account else None,
        module_key=module.key,
        title=title[:160],
        input_hash=hashlib.sha256(f"{module.key}::{inputs_repr}".encode()).hexdigest(),
        input_preview=_preview(inputs, module.fields_json or []),
        result_json={"data": result.get("data", {}), "facts": result.get("facts", []),
                     "numbers": result.get("numbers", []), "style": narrative["style"],
                     "fragments": narrative["fragments"]},
        text=text,
        variant_id=narrative["style"],
        created_at=datetime.now(UTC),
    )
    return report


def demo_inputs_for(module: ModuleDefinition) -> dict:
    """ورودی نمونه برای پیش‌نمایش ادمین — بدون نیاز به دادهٔ واقعی."""
    sample = {
        "birth_date": date(1990, 2, 10),
        "date": date(1990, 2, 10),
        "birth_date2": date(1992, 6, 15),
        "birth_time": "08:30",
        "utc_offset": 3.5,
        "full_name": "نمونه کاربر",
        "name": "نمونه کاربر",
        "name1": "علی",
        "name2": "سارا",
        "spread": "three",
        "system": "pythagorean",
        "question": "امروز روی چه چیزی تمرکز کنم؟",
    }
    out = {}
    for field in module.fields_json or []:
        key = field["key"]
        if field.get("default") is not None:
            out[key] = field["default"]
        elif key in sample:
            out[key] = sample[key]
        elif field["type"] == "date_jalali":
            out[key] = date(1990, 2, 10)
        elif field["type"] == "date_gregorian":
            out[key] = date(1990, 2, 10)
        elif field["type"] == "time":
            out[key] = "08:30"
        elif field["type"] == "number":
            out[key] = 3.5
        elif field["type"] == "range":
            out[key] = field.get("min", 0)
        elif field["type"] == "checkbox":
            out[key] = True
        elif field["type"] in {"select", "multiselect"}:
            opts = field.get("options") or [{"value": ""}]
            out[key] = opts[0]["value"]
        else:
            out[key] = "نمونه"
    return out


def engine_catalog() -> list[dict]:
    return [
        {"key": k, "label": v["label"], "suggested_fields": v["fields"]}
        for k, v in ENGINES.items()
    ]
