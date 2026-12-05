"""پنل ادمین: مدیریت ماژول‌ها، کاربران، گزارش‌ها و آمار.

همهٔ مسیرها نیازمند حساب با `is_admin=1` هستند (یا توکن `X-Admin-Token` برای
ابزارهای خط فرمان).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy import select

from app.core.auth import require_admin
from app.core.config import settings
from app.core.db import Account, ModuleDefinition, Report, get_session_factory
from app.core.modules import (
    FieldError,
    engine_catalog,
    seed_default_modules,
    validate_schema,
)
from app.engines.registry import ENGINES
from app.schemas import ModuleIn, ModuleOut, ModuleUpdateIn

router = APIRouter(prefix="/admin", tags=["admin"])


def _module_out(m: ModuleDefinition) -> dict:
    return {
        "key": m.key, "title": m.title, "description": m.description, "icon": m.icon,
        "category": m.category, "engine": m.engine, "fields": m.fields_json or [],
        "config": m.config_json or {}, "enabled": bool(m.enabled),
        "guest_allowed": bool(m.guest_allowed), "requires_approval": bool(m.requires_approval),
        "sort_order": m.sort_order, "is_system": bool(m.is_system),
        "created_at": m.created_at, "updated_at": m.updated_at,
    }


# ------------------------------- آمار -------------------------------
@router.get("/stats", summary="(ادمین) آمار کلی")
async def stats(_: Account = Depends(require_admin)) -> dict:
    factory = get_session_factory()
    with factory() as db:
        now = datetime.now(UTC)
        day_ago = now - timedelta(days=1)
        week_ago = now - timedelta(days=7)
        return {
            "accounts": db.query(Account).count(),
            "new_accounts_24h": db.query(Account).filter(Account.created_at >= day_ago).count(),
            "reports": db.query(Report).count(),
            "reports_24h": db.query(Report).filter(Report.created_at >= day_ago).count(),
            "reports_7d": db.query(Report).filter(Report.created_at >= week_ago).count(),
            "modules_total": db.query(ModuleDefinition).count(),
            "modules_enabled": db.query(ModuleDefinition).filter(ModuleDefinition.enabled == 1).count(),
            "engines_available": len(ENGINES),
        }


# ------------------------------- ماژول‌ها -------------------------------
@router.get("/modules", response_model=list[ModuleOut], summary="(ادمین) فهرست همهٔ ماژول‌ها")
async def list_all_modules(_: Account = Depends(require_admin)) -> list[ModuleOut]:
    factory = get_session_factory()
    with factory() as db:
        rows = db.query(ModuleDefinition).order_by(ModuleDefinition.sort_order, ModuleDefinition.id).all()
        return [
            ModuleOut(
                key=m.key, title=m.title, description=m.description or "", icon=m.icon,
                category=m.category, engine=m.engine, fields=m.fields_json or [],
                config=m.config_json or {}, enabled=bool(m.enabled),
                guest_allowed=bool(m.guest_allowed), sort_order=m.sort_order,
                is_system=bool(m.is_system),
            )
            for m in rows
        ]


@router.post("/modules", summary="(ادمین) ساخت ماژول تازه")
async def create_module(payload: ModuleIn, _: Account = Depends(require_admin)) -> dict:
    if payload.engine not in ENGINES:
        raise HTTPException(400, f"موتور «{payload.engine}» وجود ندارد. مجاز: {', '.join(ENGINES)}")
    try:
        fields = validate_schema(payload.fields)
    except FieldError as exc:
        raise HTTPException(400, str(exc)) from exc

    factory = get_session_factory()
    with factory() as db:
        if db.scalar(select(ModuleDefinition).where(ModuleDefinition.key == payload.key)):
            raise HTTPException(409, "ماژولی با این کلید وجود دارد.")
        module = ModuleDefinition(
            key=payload.key, title=payload.title, description=payload.description,
            icon=payload.icon, category=payload.category, engine=payload.engine,
            fields_json=fields, config_json=payload.config or {},
            enabled=1 if payload.enabled else 0, guest_allowed=1 if payload.guest_allowed else 0,
            sort_order=payload.sort_order, is_system=0,
        )
        db.add(module)
        db.commit()
        db.refresh(module)
        return _module_out(module)


@router.patch("/modules/{key}", summary="(ادمین) ویرایش ماژول")
async def update_module(key: str, payload: ModuleUpdateIn, _: Account = Depends(require_admin)) -> dict:
    factory = get_session_factory()
    with factory() as db:
        module = db.scalar(select(ModuleDefinition).where(ModuleDefinition.key == key))
        if not module:
            raise HTTPException(404, "ماژول پیدا نشد.")

        if payload.engine is not None:
            if payload.engine not in ENGINES:
                raise HTTPException(400, f"موتور «{payload.engine}» وجود ندارد.")
            module.engine = payload.engine
        if payload.fields is not None:
            try:
                module.fields_json = validate_schema(payload.fields)
            except FieldError as exc:
                raise HTTPException(400, str(exc)) from exc
        for attr in ("title", "description", "icon", "category", "config"):
            value = getattr(payload, attr)
            if value is not None:
                setattr(module, "config_json" if attr == "config" else attr, value)
        for attr in ("enabled", "guest_allowed", "sort_order"):
            value = getattr(payload, attr)
            if value is not None:
                setattr(module, attr, int(value) if isinstance(value, bool) else value)

        module.version = (module.version or 1) + 1
        module.updated_at = datetime.now(UTC)
        db.commit()
        db.refresh(module)
        return _module_out(module)


@router.delete("/modules/{key}", summary="(ادمین) حذف ماژول")
async def delete_module(key: str, _: Account = Depends(require_admin)) -> dict:
    factory = get_session_factory()
    with factory() as db:
        module = db.scalar(select(ModuleDefinition).where(ModuleDefinition.key == key))
        if not module:
            raise HTTPException(404, "ماژول پیدا نشد.")
        if module.is_system:
            raise HTTPException(400, "ماژول‌های سیستمی حذف نمی‌شوند؛ فقط می‌توانی غیرفعالشان کنی.")
        db.delete(module)
        db.commit()
    return {"deleted": key}


@router.post("/modules/{key}/toggle", summary="(ادمین) روشن/خاموش کردن ماژول")
async def toggle_module(key: str, _: Account = Depends(require_admin)) -> dict:
    factory = get_session_factory()
    with factory() as db:
        module = db.scalar(select(ModuleDefinition).where(ModuleDefinition.key == key))
        if not module:
            raise HTTPException(404, "ماژول پیدا نشد.")
        module.enabled = 0 if module.enabled else 1
        db.commit()
        return {"key": key, "enabled": bool(module.enabled)}


@router.post("/modules/reseed", summary="(ادمین) بازگرداندن ماژول‌های پیش‌فرض")
async def reseed(_: Account = Depends(require_admin)) -> dict:
    factory = get_session_factory()
    with factory() as db:
        added = seed_default_modules(db)
    return {"added": added, "message": "ماژول‌های پیش‌فرض بازسازی شدند (موجودها دست نخوردند)."}


@router.get("/engines", summary="(ادمین) کاتالوگ موتورها")
async def engines(_: Account = Depends(require_admin)) -> dict:
    return {
        "engines": engine_catalog(),
        "field_types": {
            "text": "متن کوتاه", "longtext": "متن بلند", "number": "عدد",
            "date_jalali": "تاریخ شمسی", "date_gregorian": "تاریخ میلادی", "time": "ساعت",
            "select": "انتخاب", "multiselect": "چندانتخابی", "checkbox": "تیک", "range": "بازه",
        },
    }


# ------------------------------- کاربران -------------------------------
@router.get("/users", summary="(ادمین) فهرست کاربران")
async def users(
    _: Account = Depends(require_admin),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    q: str | None = None,
) -> dict:
    factory = get_session_factory()
    with factory() as db:
        query = db.query(Account)
        if q:
            like = f"%{q}%"
            query = query.filter(
                Account.username.like(like) | Account.first_name.like(like) | Account.last_name.like(like)
            )
        total = query.count()
        rows = query.order_by(Account.created_at.desc()).offset(offset).limit(limit).all()
        counts = {
            aid: n for aid, n in
            db.query(Report.account_id, __import__("sqlalchemy").func.count(Report.id))
            .group_by(Report.account_id).all()
        }
        return {
            "total": total,
            "items": [
                {
                    "id": a.id, "username": a.username, "name": f"{a.first_name} {a.last_name}",
                    "birth_jalali": a.birth_jalali, "is_admin": bool(a.is_admin),
                    "is_active": bool(a.is_active), "reports": counts.get(a.id, 0),
                    "created_at": a.created_at, "last_login_at": a.last_login_at,
                }
                for a in rows
            ],
        }


@router.patch("/users/{user_id}", summary="(ادمین) فعال/غیرفعال یا ادمین کردن کاربر")
async def update_user(user_id: int, payload: dict, admin: Account = Depends(require_admin)) -> dict:
    factory = get_session_factory()
    with factory() as db:
        user = db.get(Account, user_id)
        if not user:
            raise HTTPException(404, "کاربر پیدا نشد.")
        if user.id == admin.id and payload.get("is_admin") is False:
            raise HTTPException(400, "نمی‌توانی ادمین بودن خودت را برداری.")
        if "is_admin" in payload:
            user.is_admin = 1 if payload["is_admin"] else 0
        if "is_active" in payload:
            user.is_active = 1 if payload["is_active"] else 0
        db.commit()
        return {"id": user.id, "is_admin": bool(user.is_admin), "is_active": bool(user.is_active)}


@router.get("/reports", summary="(ادمین) آخرین گزارش‌های همهٔ کاربران")
async def all_reports(_: Account = Depends(require_admin), limit: int = Query(default=40, ge=1, le=200)) -> dict:
    factory = get_session_factory()
    with factory() as db:
        rows = db.query(Report).order_by(Report.created_at.desc()).limit(limit).all()
        names = {a.id: a.username for a in db.query(Account).all()}
        return {
            "items": [
                {
                    "id": r.id, "user": names.get(r.account_id, "مهمان"), "module": r.module_key,
                    "title": r.title, "excerpt": (r.text or "")[:120],
                    "variant": r.variant_id, "created_at": r.created_at,
                }
                for r in rows
            ]
        }


@router.get("/audit", summary="(ادمین) رویدادهای امنیتی")
async def audit(_: Account = Depends(require_admin), limit: int = Query(default=50, ge=1, le=200)) -> dict:
    from app.core.db import AuditEvent

    factory = get_session_factory()
    with factory() as db:
        rows = db.query(AuditEvent).order_by(AuditEvent.created_at.desc()).limit(limit).all()
        return {"items": [
            {"id": e.id, "account_id": e.account_id, "action": e.action,
             "detail": e.detail, "created_at": e.created_at}
            for e in rows
        ]}


@router.post("/promote-me", summary="(ادمین) تبدیل اولین کاربر به ادمین با توکن")
async def promote_first_admin(x_admin_token: str | None = Header(default=None), username: str = "") -> dict:
    """اگر هنوز ادمینی وجود ندارد، با توکن امن `ADMIN_TOKEN` یک کاربر را ادمین کن.

    این مسیر برای راه‌اندازی اولیه است و اگر از قبل ادمین وجود داشته باشد کار نمی‌کند.
    """
    if not x_admin_token or x_admin_token != settings.ADMIN_TOKEN:
        raise HTTPException(401, "توکن ادمین نامعتبر است.")
    factory = get_session_factory()
    with factory() as db:
        if db.query(Account).filter(Account.is_admin == 1).count() > 0:
            raise HTTPException(400, "از قبل ادمین وجود دارد؛ از پنل ادمین استفاده کن.")
        account = db.scalar(select(Account).where(Account.username == username.strip().lower()))
        if not account:
            raise HTTPException(404, "کاربر پیدا نشد.")
        account.is_admin = 1
        db.commit()
    return {"ok": True, "username": username, "message": "این کاربر ادمین شد."}
