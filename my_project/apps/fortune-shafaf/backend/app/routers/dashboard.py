"""داشبورد کاربر: تاریخچهٔ گزارش‌ها، جزئیات، علاقه‌مندی، حذف و آمار.

کاربر اینجا همهٔ گزارش‌هایش را می‌بیند و می‌تواند:
- گزارش را باز کند (همان متنی که ساخته شد)
- دوباره بسازد (نسخهٔ متنی تازه با همان ورودی)
- ستاره‌دار کند یا پنهان کند
- حذف کند
- خروجی JSON بگیرد
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import defer

from app.core.auth import require_account
from app.core.db import Account, ModuleDefinition, Report, get_session_factory
from app.core.guardrails import DISCLAIMER_FA
from app.core.modules import generate_report
from app.engines.jalali import gregorian_to_jalali, jalali_to_gregorian

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


def _report_brief(r: Report) -> dict:
    return {
        "id": r.id,
        "module_key": r.module_key,
        "title": r.title,
        "variant": r.variant_id,
        "excerpt": (r.text or "")[:180],
        "is_favorite": bool(r.is_favorite),
        "is_hidden": bool(r.is_hidden),
        "created_at": r.created_at,
    }


@router.get("/reports", summary="تاریخچهٔ گزارش‌های من")
async def my_reports(
    account: Account = Depends(require_account),
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    module_key: str | None = None,
    favorites_only: bool = False,
    include_hidden: bool = False,
    q: str | None = Query(default=None, max_length=80),
) -> dict:
    factory = get_session_factory()
    with factory() as db:
        query = db.query(Report).options(defer(Report.result_json)).filter(Report.account_id == account.id)
        if module_key:
            query = query.filter(Report.module_key == module_key)
        if favorites_only:
            query = query.filter(Report.is_favorite == 1)
        if not include_hidden:
            query = query.filter(Report.is_hidden == 0)
        if q:
            query = query.filter(Report.text.contains(q) | Report.title.contains(q))

        total = query.count()
        rows = query.order_by(Report.created_at.desc()).offset(offset).limit(limit).all()
        return {
            "total": total,
            "items": [_report_brief(r) for r in rows],
            "limit": limit,
            "offset": offset,
        }


@router.get("/reports/{report_id}", summary="جزئیات یک گزارش")
async def report_detail(report_id: int, account: Account = Depends(require_account)) -> dict:
    factory = get_session_factory()
    with factory() as db:
        r = db.get(Report, report_id)
        if not r or r.account_id != account.id:
            raise HTTPException(404, "گزارش پیدا نشد.")
        module = db.scalar(select(ModuleDefinition).where(ModuleDefinition.key == r.module_key))
        return {
            "id": r.id,
            "module_key": r.module_key,
            "module_title": module.title if module else r.module_key,
            "title": r.title,
            "text": r.text,
            "variant": r.variant_id,
            "facts": (r.result_json or {}).get("facts", []),
            "data": (r.result_json or {}).get("data", {}),
            "fragments": (r.result_json or {}).get("fragments", {}),
            "inputs_preview": r.input_preview,
            "is_favorite": bool(r.is_favorite),
            "is_hidden": bool(r.is_hidden),
            "created_at": r.created_at,
            "disclaimer": DISCLAIMER_FA,
        }


@router.patch("/reports/{report_id}", summary="ستاره‌دار یا پنهان کردن گزارش")
async def update_report(
    report_id: int,
    payload: dict,
    account: Account = Depends(require_account),
) -> dict:
    factory = get_session_factory()
    with factory() as db:
        r = db.get(Report, report_id)
        if not r or r.account_id != account.id:
            raise HTTPException(404, "گزارش پیدا نشد.")
        if "is_favorite" in payload:
            r.is_favorite = 1 if payload["is_favorite"] else 0
        if "is_hidden" in payload:
            r.is_hidden = 1 if payload["is_hidden"] else 0
        db.commit()
        return {"id": r.id, "is_favorite": bool(r.is_favorite), "is_hidden": bool(r.is_hidden)}


@router.delete("/reports/{report_id}", summary="حذف گزارش")
async def delete_report(report_id: int, account: Account = Depends(require_account)) -> dict:
    factory = get_session_factory()
    with factory() as db:
        r = db.get(Report, report_id)
        if not r or r.account_id != account.id:
            raise HTTPException(404, "گزارش پیدا نشد.")
        db.delete(r)
        db.commit()
    return {"deleted": report_id}


@router.post("/reports/{report_id}/regenerate", summary="ساخت نسخهٔ متنی تازه از همان ورودی")
async def regenerate(report_id: int, account: Account = Depends(require_account)) -> dict:
    """متن تازه با همان ورودی — برای این‌که گزارش‌ها یکنواخت نباشند."""
    factory = get_session_factory()
    with factory() as db:
        r = db.get(Report, report_id)
        if not r or r.account_id != account.id:
            raise HTTPException(404, "گزارش پیدا نشد.")
        module = db.scalar(select(ModuleDefinition).where(ModuleDefinition.key == r.module_key))
        if not module:
            raise HTTPException(404, "ماژول این گزارش دیگر موجود نیست.")

        # ورودی‌ها را از preview بازسازی می‌کنیم (فیلدهای حساس قابل بازسازی نیستند)
        inputs = {}
        for field in module.fields_json or []:
            value = (r.input_preview or {}).get(field["key"])
            if isinstance(value, dict) and value.get("jalali_digits"):
                jy, jm, jd = value["jalali_digits"]
                inputs[field["key"]] = jalali_to_gregorian(jy, jm, jd)
            elif isinstance(value, dict) and value.get("hidden"):
                continue
            elif value is not None:
                inputs[field["key"]] = value

        try:
            new_report = generate_report(
                module=module, inputs=inputs, account=account,
                salt=int(datetime.now(UTC).timestamp()) % 9973,
            )
        except ValueError as exc:
            raise HTTPException(400, f"ساخت نسخهٔ تازه ممکن نشد: {exc}") from exc

        new_report.title = f"{new_report.title} (نسخهٔ تازه)"
        db.add(new_report)
        db.commit()
        db.refresh(new_report)
        return {"id": new_report.id, "text": new_report.text, "variant": new_report.variant_id}


@router.get("/reports/{report_id}/export", summary="خروجی JSON گزارش")
async def export_report(report_id: int, account: Account = Depends(require_account)) -> Response:
    factory = get_session_factory()
    with factory() as db:
        r = db.get(Report, report_id)
        if not r or r.account_id != account.id:
            raise HTTPException(404, "گزارش پیدا نشد.")
        payload = {
            "id": r.id, "module": r.module_key, "title": r.title, "text": r.text,
            "variant": r.variant_id, "facts": (r.result_json or {}).get("facts", []),
            "data": (r.result_json or {}).get("data", {}),
            "inputs_preview": r.input_preview,
            "created_at": r.created_at.isoformat(),
            "disclaimer": DISCLAIMER_FA,
        }
    return Response(
        content=json.dumps(payload, ensure_ascii=False, indent=2, default=str),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="shafaf-report-{report_id}.json"'},
    )


@router.get("/summary", summary="خلاصهٔ داشبورد: آمار، فعالیت، ماژول‌های محبوب")
async def summary(account: Account = Depends(require_account)) -> dict:
    factory = get_session_factory()
    with factory() as db:
        base = db.query(Report).filter(Report.account_id == account.id)
        total = base.count()
        favorites = base.filter(Report.is_favorite == 1).count()
        week_ago = datetime.now(UTC) - timedelta(days=7)
        this_week = base.filter(Report.created_at >= week_ago).count()

        rows = db.query(Report.module_key).filter(Report.account_id == account.id).all()
        counts: dict[str, int] = {}
        for (key,) in rows:
            counts[key] = counts.get(key, 0) + 1
        top = sorted(counts.items(), key=lambda x: -x[1])[:5]

        modules = {m.key: m.title for m in db.query(ModuleDefinition).all()}
        last = base.order_by(Report.created_at.desc()).first()

        # نمودار ۷ روز اخیر
        activity = []
        for i in range(6, -1, -1):
            day = (datetime.now(UTC) - timedelta(days=i)).date()
            start = datetime(day.year, day.month, day.day, tzinfo=UTC)
            end = start + timedelta(days=1)
            n = base.filter(Report.created_at >= start, Report.created_at < end).count()
            jy, jm, jd = gregorian_to_jalali(day)
            activity.append({"date": day.isoformat(), "jalali": f"{jd} {jm}", "count": n})

        style_counts: dict[str, int] = {}
        for (variant,) in db.query(Report.variant_id).filter(Report.account_id == account.id).all():
            if variant:
                style_counts[variant] = style_counts.get(variant, 0) + 1

        return {
            "total_reports": total,
            "favorites": favorites,
            "this_week": this_week,
            "modules_used": len(counts),
            "top_modules": [{"key": k, "title": modules.get(k, k), "count": v} for k, v in top],
            "activity": activity,
            "styles": style_counts,
            "last_report_at": last.created_at if last else None,
            "member_since": account.created_at,
            "profile": {
                "name": f"{account.first_name} {account.last_name}",
                "birth_jalali": account.birth_jalali,
                "username": account.username,
            },
        }


@router.get("/timeline", summary="خط زمان همهٔ فعالیت‌ها")
async def timeline(account: Account = Depends(require_account), limit: int = Query(default=50, ge=1, le=200)) -> dict:
    factory = get_session_factory()
    with factory() as db:
        rows = db.query(Report).filter(Report.account_id == account.id) \
            .order_by(Report.created_at.desc()).limit(limit).all()
        modules = {m.key: (m.title, m.icon) for m in db.query(ModuleDefinition).all()}
        events = []
        for r in rows:
            title, icon = modules.get(r.module_key, (r.module_key, "✨"))
            jy, jm, jd = gregorian_to_jalali(r.created_at.date())
            events.append({
                "id": r.id, "module": r.module_key, "module_title": title, "icon": icon,
                "excerpt": (r.text or "")[:100], "created_at": r.created_at,
                "jalali": f"{jy:04d}/{jm:02d}/{jd:02d}",
            })
        return {"events": events, "count": len(events)}
