"""مسیرهای آموزش ضدکلاهبرداری و گزارش ناشناس."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Header, HTTPException, Query

from app.core.config import settings
from app.core.db import AnonReport, get_session_factory
from app.core.guardrails import DISCLAIMER_FA
from app.data.education import EDUCATION_POSTS, get_post
from app.schemas import EducationOut, ReportIn, ReportOut

router = APIRouter(tags=["education"])

# پاک‌سازی سبک ورودی گزارش: حذف ایمیل/شماره تلفن/لینک برای حفظ ناشناسی
_PII_PATTERNS = [
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"), "[ایمیل حذف شد]"),
    (re.compile(r"(?:\+98|0)?9\d{9}"), "[شماره حذف شد]"),
    (re.compile(r"\b(?:\d[ -]?){16}\b"), "[شماره کارت حذف شد]"),
    (re.compile(r"https?://\S+"), "[لینک حذف شد]"),
]


@router.get("/education/posts", response_model=list[EducationOut], summary="فهرست مقالات آموزشی")
async def list_posts(category: str | None = Query(default=None)) -> list[EducationOut]:
    posts = EDUCATION_POSTS
    if category:
        posts = [p for p in posts if p["category"] == category]
    return [EducationOut(**p) for p in posts]


@router.get("/education/posts/{slug}", response_model=EducationOut, summary="یک مقالهٔ آموزشی")
async def read_post(slug: str) -> EducationOut:
    post = get_post(slug)
    if not post:
        raise HTTPException(404, "مقاله پیدا نشد.")
    return EducationOut(**post)


@router.post("/report", response_model=ReportOut, summary="گزارش ناشناس (بدون هیچ شناسه)")
async def submit_report(payload: ReportIn) -> ReportOut:
    text = payload.description
    for pattern, repl in _PII_PATTERNS:
        text = pattern.sub(repl, text)

    factory = get_session_factory()
    if factory is None:
        raise HTTPException(503, "ذخیره‌سازی گزارش در این نسخه فعال نیست.")

    with factory() as db:
        report = AnonReport(category=payload.category, description=text)
        db.add(report)
        db.commit()
        db.refresh(report)
        report_id = report.id

    return ReportOut(
        id=report_id,
        stored_fields=["category", "description (پاک‌سازی‌شده)", "created_at"],
        message="گزارش ثبت شد. هیچ شناسه، IP یا اطلاعات کاربری ذخیره نشد. "
                "اگر موضوع در جریان و خطرناک است، لطفاً به پلیس فتا (cyberpolice.ir) یا اورژانس اجتماعی (۱۲۳) هم اطلاع بده.",
    )


def _require_admin(token: str | None) -> None:
    if not token or token != settings.ADMIN_TOKEN:
        raise HTTPException(401, "دسترسی ادمین لازم است.")


@router.get("/admin/reports", summary="(ادمین) فهرست گزارش‌های ناشناس")
async def admin_reports(
    x_admin_token: str | None = Header(default=None),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict:
    _require_admin(x_admin_token)
    factory = get_session_factory()
    if factory is None:
        return {"reports": [], "disclaimer": DISCLAIMER_FA}
    with factory() as db:
        rows = db.query(AnonReport).order_by(AnonReport.created_at.desc()).limit(limit).all()
        return {
            "reports": [
                {"id": r.id, "category": r.category, "description": r.description,
                 "created_at": r.created_at.isoformat()}
                for r in rows
            ],
            "note": "این گزارش‌ها هیچ شناسهٔ کاربری ندارند.",
        }


@router.delete("/admin/reports/{report_id}", summary="(ادمین) حذف گزارش")
async def delete_report(report_id: int, x_admin_token: str | None = Header(default=None)) -> dict:
    _require_admin(x_admin_token)
    factory = get_session_factory()
    if factory is None:
        raise HTTPException(503, "دیتابیس فعال نیست.")
    with factory() as db:
        row = db.get(AnonReport, report_id)
        if not row:
            raise HTTPException(404, "گزارش پیدا نشد.")
        db.delete(row)
        db.commit()
    return {"deleted": report_id}


@router.post("/admin/purge-old-reports", summary="(ادمین) پاک‌سازی گزارش‌های قدیمی")
async def purge_old_reports(x_admin_token: str | None = Header(default=None)) -> dict:
    _require_admin(x_admin_token)
    factory = get_session_factory()
    if factory is None:
        raise HTTPException(503, "دیتابیس فعال نیست.")
    cutoff = datetime.now(UTC) - timedelta(days=settings.REPORT_RETENTION_DAYS)
    with factory() as db:
        deleted = db.query(AnonReport).filter(AnonReport.created_at < cutoff).delete()
        db.commit()
    return {"deleted": deleted, "retention_days": settings.REPORT_RETENTION_DAYS}
