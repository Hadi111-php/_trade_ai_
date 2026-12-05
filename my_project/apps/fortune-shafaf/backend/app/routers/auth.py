"""ثبت‌نام، ورود، خروج و پروفایل کاربر."""

from __future__ import annotations

import re
from datetime import UTC

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select

from app.core.auth import (
    assert_not_locked,
    clear_failures,
    clear_session_cookie,
    create_session,
    get_current_account,
    hash_password,
    register_failure,
    require_account,
    revoke_session,
    set_session_cookie,
    verify_password,
)
from app.core.config import settings
from app.core.db import Account, Report, get_session_factory
from app.engines import jalali as jalali_engine
from app.schemas import (
    AccountOut,
    LoginIn,
    PasswordChangeIn,
    ProfileUpdateIn,
    RegisterIn,
)

router = APIRouter(prefix="/auth", tags=["auth"])

USERNAME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_.]{2,31}$")


def account_out(account: Account) -> AccountOut:
    jy, jm, jd = jalali_engine.gregorian_to_jalali(account.birth_date.date())
    return AccountOut(
        id=account.id,
        username=account.username,
        first_name=account.first_name,
        last_name=account.last_name,
        mother_name=account.mother_name,
        birth_date=account.birth_date.date().isoformat(),
        birth_jalali=f"{jy:04d}/{jm:02d}/{jd:02d}",
        birth_jalali_text=jalali_engine.format_jalali(jy, jm, jd),
        weekday=jalali_engine.weekday_fa(account.birth_date.date()),
        age=jalali_engine.describe(account.birth_date.date())["age"],
        is_admin=bool(account.is_admin),
        style_pref=account.style_pref,
        created_at=account.created_at,
    )


@router.post("/register", response_model=AccountOut, summary="ثبت‌نام با نام، فامیل، نام مادر و تاریخ تولد شمسی")
async def register(payload: RegisterIn, request: Request, response: Response) -> AccountOut:
    username = payload.username.strip()
    if not USERNAME_RE.match(username):
        raise HTTPException(400, "نام کاربری باید با حرف شروع شود و ۳ تا ۳۲ کاراکتر باشد (حروف انگلیسی، عدد، _ یا .).")

    birth = payload.birth_date_gregorian()
    if birth.year < 1900:
        raise HTTPException(400, "سال تولد باید بعد از ۱۹۰۰ میلادی باشد.")

    try:
        pwd_hash = hash_password(payload.password)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    jy, jm, jd = jalali_engine.gregorian_to_jalali(birth)
    factory = get_session_factory()
    if factory is None:
        raise HTTPException(503, "دیتابیس فعال نیست.")

    with factory() as db:
        if db.scalar(select(Account).where(Account.username == username.lower())):
            raise HTTPException(409, "این نام کاربری قبلاً ثبت شده است.")
        account = Account(
            username=username.lower(),
            password_hash=pwd_hash,
            first_name=payload.first_name.strip()[:64],
            last_name=payload.last_name.strip()[:64],
            mother_name=payload.mother_name.strip()[:64],
            birth_date=__import__("datetime").datetime(birth.year, birth.month, birth.day),
            birth_jalali=f"{jy:04d}/{jm:02d}/{jd:02d}",
        )
        db.add(account)
        db.commit()
        db.refresh(account)
        token, expires = create_session(account.id, request.headers.get("user-agent", ""))
        set_session_cookie(response, token, expires, secure=settings.COOKIE_SECURE)
        data = account_out(account)

    return data


@router.post("/login", response_model=AccountOut, summary="ورود")
async def login(payload: LoginIn, request: Request, response: Response) -> AccountOut:
    username = payload.username.strip().lower()
    key = f"{request.client.host if request.client else 'x'}:{username}"
    assert_not_locked(key)

    factory = get_session_factory()
    if factory is None:
        raise HTTPException(503, "دیتابیس فعال نیست.")

    with factory() as db:
        account = db.scalar(select(Account).where(Account.username == username))
        if not account or not verify_password(payload.password, account.password_hash):
            register_failure(key)
            raise HTTPException(401, "نام کاربری یا رمز عبور درست نیست.")
        if not account.is_active:
            raise HTTPException(403, "این حساب غیرفعال شده است.")

        from datetime import datetime

        account.last_login_at = datetime.now(UTC)
        db.commit()
        db.refresh(account)
        clear_failures(key)
        token, expires = create_session(account.id, request.headers.get("user-agent", ""))
        set_session_cookie(response, token, expires, secure=settings.COOKIE_SECURE)
        return account_out(account)


@router.post("/logout", summary="خروج")
async def logout(request: Request, response: Response) -> dict:
    revoke_session(request)
    clear_session_cookie(response)
    return {"ok": True, "message": "از حساب خارج شدی."}


@router.get("/me", response_model=AccountOut, summary="پروفایل من")
async def me(account: Account = Depends(require_account)) -> AccountOut:
    return account_out(account)


@router.patch("/me", response_model=AccountOut, summary="ویرایش پروفایل")
async def update_me(payload: ProfileUpdateIn, account: Account = Depends(require_account)) -> AccountOut:
    factory = get_session_factory()
    with factory() as db:
        row = db.get(Account, account.id)
        if payload.first_name is not None:
            row.first_name = payload.first_name.strip()[:64]
        if payload.last_name is not None:
            row.last_name = payload.last_name.strip()[:64]
        if payload.mother_name is not None:
            row.mother_name = payload.mother_name.strip()[:64]
        if payload.style_pref is not None:
            if payload.style_pref not in {"auto", "poetic", "warm", "playful", "concise", "story", "practical"}:
                raise HTTPException(400, "سبک متن نامعتبر است.")
            row.style_pref = payload.style_pref
        if payload.birth_date_jalali:
            try:
                birth = jalali_engine.parse_jalali(payload.birth_date_jalali)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            from datetime import datetime

            row.birth_date = datetime(birth.year, birth.month, birth.day)
            jy, jm, jd = jalali_engine.gregorian_to_jalali(birth)
            row.birth_jalali = f"{jy:04d}/{jm:02d}/{jd:02d}"
        db.commit()
        db.refresh(row)
        return account_out(row)


@router.post("/password", summary="تغییر رمز عبور")
async def change_password(
    payload: PasswordChangeIn,
    request: Request,
    response: Response,
    account: Account = Depends(require_account),
) -> dict:
    factory = get_session_factory()
    with factory() as db:
        row = db.get(Account, account.id)
        if not verify_password(payload.current_password, row.password_hash):
            raise HTTPException(400, "رمز فعلی درست نیست.")
        try:
            row.password_hash = hash_password(payload.new_password)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        db.commit()

    # همهٔ نشست‌های قبلی باطل می‌شوند و یک نشست تازه ساخته می‌شود
    revoke_session(request, all_sessions=True)
    token, expires = create_session(account.id, request.headers.get("user-agent", ""))
    set_session_cookie(response, token, expires, secure=settings.COOKIE_SECURE)
    return {"ok": True, "message": "رمز عبور عوض شد و نشست‌های قبلی بسته شدند."}


@router.delete("/me", summary="حذف کامل حساب و همهٔ گزارش‌ها")
async def delete_me(request: Request, response: Response, account: Account = Depends(require_account)) -> dict:
    factory = get_session_factory()
    with factory() as db:
        db.query(Report).filter(Report.account_id == account.id).delete()
        row = db.get(Account, account.id)
        if row:
            db.delete(row)
        db.commit()
    revoke_session(request, all_sessions=True)
    clear_session_cookie(response)
    return {"ok": True, "message": "حساب و تمام گزارش‌ها برای همیشه حذف شدند."}


@router.get("/session", summary="آیا وارد شده‌ام؟")
async def session_info(account: Account | None = Depends(get_current_account)) -> dict:
    if not account:
        return {"authenticated": False}
    return {"authenticated": True, "account": account_out(account).model_dump()}
