"""مسیرهای فال: روزانه، تاروت، عددشناسی، ابجد."""

from __future__ import annotations

import hashlib
from datetime import date as Date

from fastapi import APIRouter, HTTPException, Query

from app.core import ai
from app.core.db import AbjadResult, NumerologyResult, Session, get_session_factory
from app.core.guardrails import DISCLAIMER_FA
from app.core.texts import abjad_text, numerology_text, tarot_text
from app.engines import abjad as abjad_engine
from app.engines import daily, numerology
from app.engines import tarot as tarot_engine
from app.schemas import AbjadIn, AbjadOut, DailyOut, NumerologyIn, NumerologyOut, TarotIn, TarotOut

router = APIRouter(prefix="/fortune", tags=["fortune"])


def _hash(text: str) -> str:
    return hashlib.sha256(f"shafaf::{text}".encode()).hexdigest()


def _log_session(db_type: str, raw_input: str, anon_id: str | None = None) -> None:
    """ثبت جلسه با هش ورودی (بدون ذخیرهٔ ورودی خام)."""
    factory = get_session_factory()
    if factory is None:
        return
    try:
        with factory() as db:
            db.add(Session(user_id=None, type=db_type, input_hash=_hash(f"{anon_id or ''}|{raw_input}")))
            db.commit()
    except Exception:  # pragma: no cover - لاگ نباید درخواست را بشکند
        pass


@router.get("/daily", response_model=DailyOut, summary="فال روزانهٔ ناشناس")
async def daily_fortune(
    anon_id: str | None = Query(default=None, max_length=64, description="شناسهٔ ناشناس؛ اگر نباشد ساخته می‌شود"),
    day: Date | None = Query(default=None, description="تاریخ (پیش‌فرض امروز) — فقط برای تست"),
) -> DailyOut:
    new_id = anon_id is None
    aid = daily.new_anon_id() if new_id else anon_id
    if day and day > Date.today():
        raise HTTPException(400, "تاریخ آینده مجاز نیست.")
    result = daily.compute(aid, day)
    result["new_anon_id"] = new_id
    _log_session("daily", aid[:8], aid)
    return DailyOut(**result)


@router.post("/tarot", response_model=TarotOut, summary="کشیدن کارت تاروت (۱ یا ۳ کارت)")
async def tarot_draw(payload: TarotIn) -> TarotOut:
    try:
        draw = tarot_engine.draw(payload.spread)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    base = tarot_text(draw)
    interpretation = base
    if payload.use_ai:
        prompt = (
            f"یک کاربر برای سرگرمی {len(draw['cards'])} کارت تاروت کشیده است. "
            + " | ".join(f"{c['position']}: {c['name']} ({c['orientation']}) یعنی {c['meaning']}" for c in draw["cards"])
            + (f" سؤال کاربر (فقط برای لحن): {payload.question}" if payload.question else "")
            + " یک تفسیر کوتاه، شاد و غیرقطعی بنویس."
        )
        out = await ai.generate(prompt, base)
        interpretation = out["text"]

    _log_session("tarot", ",".join(c["id"] for c in draw["cards"]))
    return TarotOut(**draw, interpretation=interpretation)


@router.post("/numerology", response_model=NumerologyOut, summary="عددشناسی فیثاغورثی یا کلدانی")
async def numerology_compute(payload: NumerologyIn) -> NumerologyOut:
    try:
        result = numerology.compute(payload.birth_date, payload.full_name, payload.system)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    base = numerology_text(result)
    interpretation = base
    if payload.use_ai:
        prompt = (
            f"برای سرگرمی، عددشناسی {payload.system} محاسبه شد: مسیر زندگی {result['life_path']}، "
            f"بیان {result['expression']}، روح {result['soul_urge']}، شخصیت {result['personality']}. "
            "یک تفسیر کوتاه و شاد بنویس."
        )
        interpretation = (await ai.generate(prompt, base))["text"]

    factory = get_session_factory()
    if factory is not None:
        try:
            with factory() as db:
                db.add(NumerologyResult(
                    session_id=0,
                    life_path=result["life_path"],
                    expression=result["expression"],
                    soul_urge=result["soul_urge"],
                    personality=result["personality"],
                ))
                db.commit()
        except Exception:  # pragma: no cover
            pass

    return NumerologyOut(result=result, interpretation=interpretation, disclaimer=DISCLAIMER_FA)


@router.post("/abjad", response_model=AbjadOut, summary="ابجد صغیر و کبیر")
async def abjad_compute(payload: AbjadIn) -> AbjadOut:
    try:
        result = abjad_engine.compute(payload.name)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    base = abjad_text(result, payload.name)
    interpretation = base
    if payload.use_ai:
        prompt = (
            f"برای سرگرمی، ابجد نامی محاسبه شد: کبیر {result['kabir']['total']} (کاهش {result['kabir']['reduced']})، "
            f"صغیر {result['saghir']['total']} (کاهش {result['saghir']['reduced']}). یک تفسیر کوتاه و شاد بنویس."
        )
        interpretation = (await ai.generate(prompt, base))["text"]

    factory = get_session_factory()
    if factory is not None:
        try:
            with factory() as db:
                db.add(AbjadResult(
                    session_id=0,
                    name_hash=_hash(payload.name),
                    value_saghir=result["saghir"]["total"],
                    value_kabir=result["kabir"]["total"],
                ))
                db.commit()
        except Exception:  # pragma: no cover
            pass

    return AbjadOut(result=result, interpretation=interpretation, disclaimer=DISCLAIMER_FA)


@router.get("/tarot/cards", summary="فهرست کامل ۷۸ کارت (برای کاتالوگ)")
async def list_cards(limit: int = Query(default=78, ge=1, le=78)) -> dict:
    deck = tarot_engine.load_deck()
    return {"total": len(deck), "attribution": tarot_engine.deck_meta().get("attribution"),
            "cards": list(deck)[:limit]}


@router.get("/tarot/cards/{card_id}", summary="یک کارت مشخص")
async def one_card(card_id: str) -> dict:
    card = tarot_engine.get_card(card_id)
    if not card:
        raise HTTPException(404, "کارت پیدا نشد.")
    return card
