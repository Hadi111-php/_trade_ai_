"""Pydantic schemas — قرارداد API."""

from __future__ import annotations

from datetime import date as Date
from datetime import datetime

from pydantic import BaseModel, Field, field_validator, model_validator


class DailyOut(BaseModel):
    date: str
    anon_id: str
    theme: str
    message: str
    color: str
    mood: str
    element: str
    lucky_numbers: list[int]
    energy: int
    affirmation: str
    mode: str
    disclaimer: str
    note: str
    new_anon_id: bool = False


class TarotIn(BaseModel):
    spread: str = Field(default="three", pattern="^(single|three|yes_no)$")
    question: str | None = Field(default=None, max_length=300)
    use_ai: bool = False


class TarotOut(BaseModel):
    spread: str
    cards: list[dict]
    disclaimer: str
    attribution: str | None = None
    interpretation: str | None = None


class NumerologyIn(BaseModel):
    birth_date: Date
    full_name: str = Field(min_length=1, max_length=120)
    system: str = Field(default="pythagorean", pattern="^(pythagorean|chaldean)$")
    use_ai: bool = False

    @field_validator("birth_date")
    @classmethod
    def _check_date(cls, v: Date) -> Date:
        if v.year < 1900 or v > Date.today():
            raise ValueError("تاریخ تولد باید بین ۱۹۰۰ و امروز باشد.")
        return v


class NumerologyOut(BaseModel):
    result: dict
    interpretation: str
    mode: str = "entertainment"
    disclaimer: str


class AbjadIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    use_ai: bool = False


class AbjadOut(BaseModel):
    result: dict
    interpretation: str
    mode: str = "entertainment"
    disclaimer: str


class ZodiacIn(BaseModel):
    birth_date: Date


class ZodiacOut(BaseModel):
    result: dict
    interpretation: str
    mode: str = "entertainment"


class ChineseIn(BaseModel):
    birth_date: Date


class ChartIn(BaseModel):
    birth_date: Date
    birth_time: str | None = Field(default=None, pattern="^([01]\\d|2[0-3]):[0-5]\\d$")
    utc_offset: float = Field(default=3.5, ge=-12, le=14, description="اختلاف ساعت با UTC (ایران = 3.5)")
    lat: float = Field(default=35.6892, ge=-90, le=90)
    lon: float = Field(default=51.389, ge=-180, le=180)
    orb_scale: float = Field(default=1.0, ge=0.3, le=2.0)


class ChartOut(BaseModel):
    chart: dict
    interpretation: str
    mode: str = "entertainment"
    disclaimer: str


class ReportIn(BaseModel):
    category: str = Field(pattern="^(fear_selling|fake_astrology|harassment|fraud|other)$")
    description: str = Field(min_length=10, max_length=3000)


class ReportOut(BaseModel):
    id: int
    stored_fields: list[str]
    message: str


class EducationOut(BaseModel):
    slug: str
    title: str
    summary: str
    category: str
    body: str


class HealthOut(BaseModel):
    status: str
    version: str
    mode: str
    ai_enabled: bool
    astro_engine: str
    tarot_cards: int
    education_posts: int
    server_time: datetime


# ============================================================================
#                     احراز هویت، ماژول‌ها و داشبورد
# ============================================================================

class RegisterIn(BaseModel):
    username: str = Field(min_length=3, max_length=32, pattern=r"^[\x20-\x7E]+$")
    password: str = Field(min_length=8, max_length=128)
    first_name: str = Field(min_length=1, max_length=64)
    last_name: str = Field(min_length=1, max_length=64)
    mother_name: str = Field(min_length=1, max_length=64)
    birth_date: str | None = Field(default=None, description="میلادی: 1990-02-10")
    birth_date_jalali: str | None = Field(default=None, description="شمسی: 1368/11/21")

    @field_validator("birth_date")
    @classmethod
    def _check_birth(cls, v):
        return v

    def birth_date_gregorian(self):
        from datetime import date as _date

        from app.engines import jalali

        if self.birth_date_jalali:
            return jalali.parse_jalali(self.birth_date_jalali)
        if self.birth_date:
            return _date.fromisoformat(self.birth_date)
        raise ValueError("تاریخ تولد (شمسی یا میلادی) لازم است.")

    @model_validator(mode="after")
    def _require_birth(self):
        if not self.birth_date and not self.birth_date_jalali:
            raise ValueError("تاریخ تولد (شمسی یا میلادی) لازم است.")
        if self.birth_date_jalali:
            from app.engines import jalali

            jalali.parse_jalali(self.birth_date_jalali)  # صحت‌سنجی زودهنگام
        return self


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=32)
    password: str = Field(min_length=1, max_length=128)


class ProfileUpdateIn(BaseModel):
    first_name: str | None = Field(default=None, max_length=64)
    last_name: str | None = Field(default=None, max_length=64)
    mother_name: str | None = Field(default=None, max_length=64)
    birth_date_jalali: str | None = None
    style_pref: str | None = None


class PasswordChangeIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class AccountOut(BaseModel):
    id: int
    username: str
    first_name: str
    last_name: str
    mother_name: str
    birth_date: str
    birth_jalali: str
    birth_jalali_text: str
    weekday: str
    age: int
    is_admin: bool
    style_pref: str
    created_at: datetime


# ----------------------------- ماژول‌ها -----------------------------
class ModuleOut(BaseModel):
    key: str
    title: str
    description: str
    icon: str
    category: str
    engine: str
    fields: list[dict]
    config: dict
    enabled: bool
    guest_allowed: bool
    sort_order: int
    is_system: bool = False


class ModuleIn(BaseModel):
    key: str = Field(pattern=r"^[a-z][a-z0-9_]{2,47}$")
    title: str = Field(min_length=2, max_length=120)
    description: str = Field(default="", max_length=600)
    icon: str = Field(default="✨", max_length=8)
    category: str = Field(default="general", max_length=32)
    engine: str = Field(default="abjad", max_length=48)
    fields: list[dict]
    config: dict = Field(default_factory=dict)
    enabled: bool = True
    guest_allowed: bool = True
    sort_order: int = 100


class ModuleUpdateIn(BaseModel):
    title: str | None = Field(default=None, min_length=2, max_length=120)
    description: str | None = Field(default=None, max_length=600)
    icon: str | None = Field(default=None, max_length=8)
    category: str | None = Field(default=None, max_length=32)
    engine: str | None = Field(default=None, max_length=48)
    fields: list[dict] | None = None
    config: dict | None = None
    enabled: bool | None = None
    guest_allowed: bool | None = None
    sort_order: int | None = None


class ModuleRunIn(BaseModel):
    inputs: dict = Field(default_factory=dict)
    style: str | None = None
    save: bool = True


class ModuleRunOut(BaseModel):
    report_id: int | None
    module_key: str
    module_title: str
    text: str
    style: str
    style_label: str
    facts: list[str]
    data: dict
    inputs_preview: dict
    created_at: datetime
    disclaimer: str = "🎲 محتوای سرگرمی — نه مشاوره تخصصی"
