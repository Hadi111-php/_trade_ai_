"""ماژول‌ها: فهرست برای کاربر، اجرا، و پیش‌نمایش."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select

from app.core.auth import get_current_account, require_admin
from app.core.db import Account, ModuleDefinition, Report, get_session_factory
from app.core.guardrails import DISCLAIMER_FA
from app.core.modules import (
    FieldError,
    coerce_inputs,
    demo_inputs_for,
    engine_catalog,
    generate_report,
    validate_schema,
)
from app.schemas import ModuleOut, ModuleRunIn, ModuleRunOut

router = APIRouter(prefix="/modules", tags=["modules"])


def module_out(m: ModuleDefinition) -> ModuleOut:
    return ModuleOut(
        key=m.key, title=m.title, description=m.description or "", icon=m.icon or "✨",
        category=m.category or "general", engine=m.engine, fields=m.fields_json or [],
        config=m.config_json or {}, enabled=bool(m.enabled), guest_allowed=bool(m.guest_allowed),
        sort_order=m.sort_order, is_system=bool(m.is_system),
    )


def get_module(db, key: str) -> ModuleDefinition:
    m = db.scalar(select(ModuleDefinition).where(ModuleDefinition.key == key))
    if not m:
        raise HTTPException(404, "ماژول پیدا نشد.")
    return m


@router.get("", response_model=list[ModuleOut], summary="فهرست ماژول‌های فعال")
async def list_modules(account: Account | None = Depends(get_current_account)) -> list[ModuleOut]:
    factory = get_session_factory()
    if factory is None:
        return []
    with factory() as db:
        rows = db.query(ModuleDefinition).filter(ModuleDefinition.enabled == 1) \
            .order_by(ModuleDefinition.sort_order, ModuleDefinition.id).all()
        # ماژول‌های مهمان‌ممنوع فقط برای کاربر واردشده دیده می‌شوند
        visible = [m for m in rows if m.guest_allowed or account is not None]
        return [module_out(m) for m in visible]


@router.get("/engines", summary="فهرست موتورهای پارامتریک موجود (برای ادمین)")
async def engines(_: Account = Depends(require_admin)) -> dict:
    return {"engines": engine_catalog(), "note": "ادمین با انتخاب یکی از این موتورها ماژول تازه می‌سازد."}


@router.get("/{key}", response_model=ModuleOut, summary="جزئیات یک ماژول")
async def module_detail(key: str, account: Account | None = Depends(get_current_account)) -> ModuleOut:
    factory = get_session_factory()
    with factory() as db:
        m = get_module(db, key)
        if not m.enabled:
            raise HTTPException(404, "این ماژول غیرفعال است.")
        if not m.guest_allowed and account is None:
            raise HTTPException(401, "برای این ماژول باید وارد حساب شوی.")
        return module_out(m)


@router.post("/{key}/run", response_model=ModuleRunOut, summary="اجرای ماژول و دریافت گزارش")
async def run_module(
    key: str,
    payload: ModuleRunIn,
    account: Account | None = Depends(get_current_account),
) -> ModuleRunOut:
    factory = get_session_factory()
    if factory is None:
        raise HTTPException(503, "دیتابیس فعال نیست.")

    with factory() as db:
        m = get_module(db, key)
        if not m.enabled:
            raise HTTPException(404, "این ماژول غیرفعال است.")
        if not m.guest_allowed and account is None:
            raise HTTPException(401, "برای این ماژول باید وارد حساب شوی.")

        # پیش‌فرض‌های پروفایل: اگر فیلد خالی ماند، از پروفایل کاربر پر می‌شود
        raw = dict(payload.inputs or {})
        if account:
            for field in m.fields_json or []:
                if field["key"] in raw and raw[field["key"]] not in (None, ""):
                    continue
                if field["key"] in {"full_name", "name"} and not raw.get(field["key"]):
                    raw[field["key"]] = f"{account.first_name} {account.last_name}".strip()
                elif field["key"] == "birth_date" and account.birth_jalali:
                    raw[field["key"]] = account.birth_jalali

        try:
            inputs = coerce_inputs(m.fields_json or [], raw)
        except FieldError as exc:
            raise HTTPException(400, str(exc)) from exc

        # salt = شمارهٔ اجرای این ماژول برای این کاربر → هر بار متن تازه، ولی بدون تصادف کور
        if account:
            previous_runs = db.query(Report).filter(
                Report.account_id == account.id, Report.module_key == key
            ).count()
            salt = previous_runs + 1
        else:
            import secrets

            salt = secrets.randbelow(10_000)
        try:
            report = generate_report(
                module=m, inputs=inputs, account=account, style=payload.style, salt=salt,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

        report_id = None
        if payload.save and account:
            db.add(report)
            db.commit()
            db.refresh(report)
            report_id = report.id

    return ModuleRunOut(
        report_id=report_id,
        module_key=m.key,
        module_title=m.title,
        text=report.text,
        style=report.variant_id,
        style_label=report.result_json.get("style", "auto"),
        facts=report.result_json.get("facts", []),
        data=report.result_json.get("data", {}),
        inputs_preview=report.input_preview,
        created_at=report.created_at,
        disclaimer=DISCLAIMER_FA,
    )


@router.post("/{key}/preview", summary="(ادمین) پیش‌نمایش ماژول با ورودی نمونه")
async def preview_module(key: str, _: Account = Depends(require_admin)) -> dict:
    factory = get_session_factory()
    with factory() as db:
        m = get_module(db, key)
        demo = demo_inputs_for(m)
        try:
            report = generate_report(module=m, inputs=demo, account=None, salt=1)
        except ValueError as exc:
            raise HTTPException(400, f"اجرای نمونه با این تعریف ممکن نشد: {exc}") from exc
    return {
        "module": module_out(m).model_dump(),
        "sample_inputs": {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in demo.items()},
        "text": report.text,
        "data": report.result_json.get("data", {}),
        "facts": report.result_json.get("facts", []),
    }


@router.post("/validate-schema", summary="(ادمین) بررسی صحت تعریف فیلدها")
async def validate_schema_endpoint(payload: dict, _: Account = Depends(require_admin)) -> dict:
    try:
        cleaned = validate_schema(payload.get("fields", []))
    except FieldError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "fields": cleaned}
