"""مدل‌های داده (SQLAlchemy 2.x) — حریم خصوصی اول.

اصول:
- کاربر با `anon_id` تصادفی شناخته می‌شود؛ هیچ ایمیل/شماره اجباری نیست.
- ورودی کاربر ذخیره نمی‌شود؛ فقط `input_hash` (SHA-256 با salt) نگه داشته می‌شود.
- گزارش ناشناس (`anon_reports`) هیچ شناسهٔ کاربری ندارد.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import JSON, DateTime, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    anon_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Session(Base):
    __tablename__ = "sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    type: Mapped[str] = mapped_column(String(32), index=True)
    input_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TarotCard(Base):
    __tablename__ = "tarot_cards"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    number: Mapped[int] = mapped_column(Integer)
    arcana: Mapped[str] = mapped_column(String(16))
    suit: Mapped[str | None] = mapped_column(String(16), nullable=True)
    rank: Mapped[str | None] = mapped_column(String(16), nullable=True)
    keywords: Mapped[list] = mapped_column(JSON)
    upright: Mapped[str] = mapped_column(Text)
    reversed: Mapped[str] = mapped_column(Text)
    yes_no: Mapped[dict] = mapped_column(JSON)
    element: Mapped[str | None] = mapped_column(String(16), nullable=True)
    astrology: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    image_url: Mapped[str | None] = mapped_column(String(256), nullable=True)


class NumerologyResult(Base):
    __tablename__ = "numerology_results"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[int] = mapped_column(Integer, index=True)
    life_path: Mapped[int] = mapped_column(Integer)
    expression: Mapped[int] = mapped_column(Integer)
    soul_urge: Mapped[int] = mapped_column(Integer)
    personality: Mapped[int] = mapped_column(Integer)


class AbjadResult(Base):
    __tablename__ = "abjad_results"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[int] = mapped_column(Integer, index=True)
    name_hash: Mapped[str] = mapped_column(String(64))  # نام خام ذخیره نمی‌شود
    value_saghir: Mapped[int] = mapped_column(Integer)
    value_kabir: Mapped[int] = mapped_column(Integer)


class AstrologyChart(Base):
    __tablename__ = "astrology_charts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[int] = mapped_column(Integer, index=True)
    sun_sign: Mapped[str] = mapped_column(String(32))
    moon_sign: Mapped[str] = mapped_column(String(32))
    ascendant: Mapped[str] = mapped_column(String(32))
    houses_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    aspects_json: Mapped[list | None] = mapped_column(JSON, nullable=True)


class EducationPost(Base):
    __tablename__ = "education_posts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(256))
    summary: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(String(32), default="general")
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AnonReport(Base):
    __tablename__ = "anon_reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    category: Mapped[str] = mapped_column(String(32), index=True)
    description: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # عمداً هیچ user_id / anon_id / IP ستون ندارد


class AILog(Base):
    __tablename__ = "ai_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    prompt_hash: Mapped[str] = mapped_column(String(64))
    response_hash: Mapped[str] = mapped_column(String(64))
    flagged: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# --- زیرساخت اتصال ---
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.core.config import settings  # noqa: E402

_engine = None
_session_factory = None


def init_db(url: str | None = None, create_all: bool = True):
    """ساخت engine و session factory. SQLite برای dev، PostgreSQL برای prod."""
    global _engine, _session_factory
    url = url or settings.DATABASE_URL
    kwargs = {"pool_pre_ping": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    _engine = create_engine(url, **kwargs)
    _session_factory = sessionmaker(bind=_engine, expire_on_commit=False)
    if create_all:
        Base.metadata.create_all(_engine)
    return _engine


def get_session_factory():
    return _session_factory


def get_db():
    factory = get_session_factory()
    if factory is None:
        raise RuntimeError("دیتابیس مقداردهی نشده است.")
    db = factory()
    try:
        yield db
    finally:
        db.close()


# ============================================================================
#                        حساب کاربری، ماژول‌ها و گزارش‌ها
# ============================================================================

class Account(Base):
    """کاربر ثبت‌نام‌شده.

    توجه: نام مادر و تاریخ تولد دادهٔ شخصی‌اند؛ فقط برای تولید گزارش استفاده
    می‌شوند، در داشبورد خودِ کاربر دیده می‌شوند و با حذف حساب کاملاً پاک می‌شوند.
    """

    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))

    first_name: Mapped[str] = mapped_column(String(64))
    last_name: Mapped[str] = mapped_column(String(64))
    mother_name: Mapped[str] = mapped_column(String(64), default="")

    # تاریخ تولد هم به شمسی (ورودی کاربر) و هم میلادی (برای محاسبات) نگه داشته می‌شود
    birth_date: Mapped[datetime] = mapped_column(DateTime, index=True)
    birth_jalali: Mapped[str] = mapped_column(String(10), default="")

    is_admin: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # ترجیحات ظاهری/متنی
    style_pref: Mapped[str] = mapped_column(String(24), default="auto")
    onboarding_done: Mapped[int] = mapped_column(Integer, default=0)


class AuthSession(Base):
    """نشست ورود — فقط هش توکن ذخیره می‌شود، نه خود توکن."""

    __tablename__ = "auth_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(Integer, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    user_agent: Mapped[str] = mapped_column(String(200), default="")


class ModuleDefinition(Base):
    """تعریف ماژول — ادمین می‌سازد، کاربر از آن استفاده می‌کند.

    `fields_json` آرایه‌ای از تعریف فیلدها است (نوع، برچسب، گزینه‌ها، اجباری…)
    و `engine` یکی از موتورهای ثبت‌شده در `engines/registry.py` است.
    `config_json` پارامترهای ظاهری/رفتاری ماژول (رنگ، آیکون، متن مقدمه، قالب…) را دارد.
    """

    __tablename__ = "modules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(48), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    icon: Mapped[str] = mapped_column(String(8), default="✨")
    category: Mapped[str] = mapped_column(String(32), default="general")
    engine: Mapped[str] = mapped_column(String(48), default="abjad")

    fields_json: Mapped[list] = mapped_column(JSON, default=list)
    config_json: Mapped[dict] = mapped_column(JSON, default=dict)

    enabled: Mapped[int] = mapped_column(Integer, default=1, index=True)
    guest_allowed: Mapped[int] = mapped_column(Integer, default=1)
    requires_approval: Mapped[int] = mapped_column(Integer, default=0)
    sort_order: Mapped[int] = mapped_column(Integer, default=100)
    is_system: Mapped[int] = mapped_column(Integer, default=0)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Report(Base):
    """گزارش تولیدشده — تاریخچهٔ کامل برای داشبورد کاربر."""

    __tablename__ = "reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    module_key: Mapped[str] = mapped_column(String(48), index=True)
    title: Mapped[str] = mapped_column(String(160))

    # ورودی‌ها هش می‌شوند؛ نسخهٔ نمایشی (بدون دادهٔ حساس) برای بازسازی در داشبورد
    input_hash: Mapped[str] = mapped_column(String(64))
    input_preview: Mapped[dict] = mapped_column(JSON, default=dict)

    result_json: Mapped[dict] = mapped_column(JSON, default=dict)
    text: Mapped[str] = mapped_column(Text)
    variant_id: Mapped[str] = mapped_column(String(32), default="")

    is_favorite: Mapped[int] = mapped_column(Integer, default=0)
    is_hidden: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class AuditEvent(Base):
    """رویدادهای امنیتی/مدیریتی (بدون دادهٔ حساس)."""

    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    action: Mapped[str] = mapped_column(String(48), index=True)
    detail: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
