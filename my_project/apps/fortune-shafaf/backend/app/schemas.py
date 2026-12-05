"""Pydantic schemas — قرارداد API."""

from __future__ import annotations

from datetime import date as Date
from datetime import datetime

from pydantic import BaseModel, Field, field_validator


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
