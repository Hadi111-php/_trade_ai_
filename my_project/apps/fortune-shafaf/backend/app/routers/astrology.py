"""مسیرهای نجومی: برج غربی، زودیاک چینی، چارت کامل."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, HTTPException

from app.core.guardrails import DISCLAIMER_FA
from app.core.texts import astrology_text, chinese_text, zodiac_text
from app.engines import astro
from app.engines import chinese as chinese_engine
from app.engines import zodiac as zodiac_engine
from app.schemas import ChartIn, ChartOut, ChineseIn, ZodiacIn, ZodiacOut

router = APIRouter(prefix="/astrology", tags=["astrology"])


@router.get("/zodiac", summary="فهرست ۱۲ برج با بازه‌ها")
async def zodiac_list() -> dict:
    return {"signs": zodiac_engine.all_signs(), "mode": "entertainment", "disclaimer": DISCLAIMER_FA}


@router.post("/zodiac", response_model=ZodiacOut, summary="برج فلکی از تاریخ تولد")
async def zodiac_of(payload: ZodiacIn) -> ZodiacOut:
    result = zodiac_engine.compute(payload.birth_date)
    return ZodiacOut(result=result, interpretation=zodiac_text(result))


@router.post("/chinese-zodiac", summary="زودیاک چینی از تاریخ تولد")
async def chinese_zodiac(payload: ChineseIn) -> dict:
    result = chinese_engine.compute(payload.birth_date)
    return {"result": result, "interpretation": chinese_text(result), "mode": "entertainment", "disclaimer": DISCLAIMER_FA}


@router.post("/chart", response_model=ChartOut, summary="چارت نجومی: سیارات، طالع، جنبه‌ها")
async def full_chart(payload: ChartIn) -> ChartOut:
    if payload.birth_date.year < 1900 or payload.birth_date > datetime.now(UTC).date():
        raise HTTPException(400, "تاریخ تولد باید بین ۱۹۰۰ و امروز باشد.")

    time_str = payload.birth_time or "12:00"
    hh, mm = (int(x) for x in time_str.split(":"))
    local = datetime(
        payload.birth_date.year, payload.birth_date.month, payload.birth_date.day, hh, mm, tzinfo=UTC
    )
    utc = local - timedelta(hours=payload.utc_offset)

    try:
        chart = astro.chart(utc, lat=payload.lat, lon=payload.lon, orb_scale=payload.orb_scale)
    except Exception as exc:  # pragma: no cover
        raise HTTPException(500, f"خطا در محاسبهٔ چارت: {exc}") from exc

    chart["assumed_time"] = payload.birth_time is None
    if payload.birth_time is None:
        chart["note"] += " ساعت تولد وارد نشده؛ ساعت ۱۲:۰۰ محلی فرض شده و طالع ممکن است دقیق نباشد."
    return ChartOut(chart=chart, interpretation=astrology_text(chart), disclaimer=DISCLAIMER_FA)


@router.get("/engine", summary="موتور محاسباتی فعال")
async def engine_info() -> dict:
    return {
        "active": astro.get_engine(),
        "fallback": "astronomy-engine (بدون نیاز به دانلود فایل)",
        "upgrade": "برای دقت بالاتر، فایل‌های JPL DE440 را در SE_EPHE_PATH قرار بده تا libephemeris فعال شود.",
    }
