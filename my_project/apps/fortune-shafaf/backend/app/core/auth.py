"""احراز هویت با کوکی نشست HttpOnly.

تصمیم‌های امنیتی:
- رمز عبور با **scrypt** (کتابخانهٔ استاندارد، حافظه‌سخت) هش می‌شود — نه md5/sha.
- توکن نشست ۳۲ بایتی تصادفی است؛ در دیتابیس فقط **هش** آن ذخیره می‌شود.
- کوکی `HttpOnly` + `SameSite=Lax` (+ `Secure` در prod) — در برابر XSS/CSRF مقاوم‌تر.
- قفل موقت ورود بعد از ۸ تلاش ناموفق در ۱۵ دقیقه.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from datetime import UTC, datetime, timedelta

from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy import select

from app.core.db import Account, AuthSession, get_session_factory

COOKIE_NAME = "shafaf_session"
SESSION_DAYS = 14
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 14, 8, 1

_failed: dict[str, list[datetime]] = {}


# ----------------------------- رمز عبور -----------------------------
def hash_password(password: str) -> str:
    if len(password) < 8:
        raise ValueError("رمز عبور باید حداقل ۸ کاراکتر باشد.")
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt_hex, digest_hex = stored.split("$")
        if algo != "scrypt":
            return False
        digest = hashlib.scrypt(
            password.encode(), salt=bytes.fromhex(salt_hex),
            n=int(n), r=int(r), p=int(p), dklen=len(bytes.fromhex(digest_hex)),
        )
        return hmac.compare_digest(digest.hex(), digest_hex)
    except Exception:
        return False


# ----------------------------- قفل ورود -----------------------------
def _recent_failures(key: str) -> int:
    now = datetime.now(UTC)
    entries = [t for t in _failed.get(key, []) if (now - t).total_seconds() < 900]
    _failed[key] = entries
    return len(entries)


def register_failure(key: str) -> None:
    _failed.setdefault(key, []).append(datetime.now(UTC))


def assert_not_locked(key: str) -> None:
    if _recent_failures(key) >= 8:
        raise HTTPException(429, "تعداد تلاش‌های ورود زیاد بود. ۱۵ دقیقه بعد دوباره تلاش کن.")


def clear_failures(key: str) -> None:
    _failed.pop(key, None)


# ----------------------------- نشست -----------------------------
def _hash_token(token: str) -> str:
    return hashlib.sha256(f"shafaf-session::{token}".encode()).hexdigest()


def create_session(account_id: int, user_agent: str = "") -> tuple[str, datetime]:
    factory = get_session_factory()
    if factory is None:
        raise HTTPException(503, "دیتابیس فعال نیست.")
    token = secrets.token_urlsafe(32)
    expires = datetime.now(UTC) + timedelta(days=SESSION_DAYS)
    with factory() as db:
        db.add(AuthSession(
            account_id=account_id,
            token_hash=_hash_token(token),
            expires_at=expires,
            user_agent=(user_agent or "")[:200],
        ))
        db.commit()
    return token, expires


def set_session_cookie(response: Response, token: str, expires: datetime, secure: bool = False) -> None:
    response.set_cookie(
        COOKIE_NAME, token,
        httponly=True, samesite="lax", secure=secure,
        max_age=SESSION_DAYS * 86400, path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE_NAME, path="/")


def get_current_account(request: Request) -> Account | None:
    """کاربر جاری یا None — هرگز خطا نمی‌دهد (برای صفحات عمومی)."""
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None
    factory = get_session_factory()
    if factory is None:
        return None
    with factory() as db:
        row = db.scalar(select(AuthSession).where(AuthSession.token_hash == _hash_token(token)))
        if not row:
            return None
        if row.expires_at.replace(tzinfo=UTC) < datetime.now(UTC):
            db.delete(row)
            db.commit()
            return None
        account = db.get(Account, row.account_id)
        if not account or not account.is_active:
            return None
        db.expunge(account)
        return account


def require_account(account: Account | None = Depends(get_current_account)) -> Account:
    if account is None:
        raise HTTPException(401, "برای این بخش باید وارد حساب شوی.")
    return account


def require_admin(account: Account | None = Depends(get_current_account)) -> Account:
    if account is None:
        raise HTTPException(401, "برای این بخش باید وارد حساب شوی.")
    if not account.is_admin:
        raise HTTPException(403, "این بخش فقط برای ادمین است.")
    return account


def revoke_session(request: Request, all_sessions: bool = False) -> None:
    token = request.cookies.get(COOKIE_NAME)
    account = get_current_account(request)
    factory = get_session_factory()
    if factory is None:
        return
    with factory() as db:
        if all_sessions and account:
            db.query(AuthSession).filter(AuthSession.account_id == account.id).delete()
        elif token:
            db.query(AuthSession).filter(AuthSession.token_hash == _hash_token(token)).delete()
        db.commit()


def purge_expired_sessions() -> int:
    factory = get_session_factory()
    if factory is None:
        return 0
    with factory() as db:
        n = db.query(AuthSession).filter(
            AuthSession.expires_at < datetime.now(UTC)
        ).delete()
        db.commit()
    return n
