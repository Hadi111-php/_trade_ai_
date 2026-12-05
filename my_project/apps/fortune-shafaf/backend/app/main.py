"""فال شفاف — FastAPI app.

اجرا: uvicorn app.main:app --reload
مستندات: /docs  و  /openapi.json
"""

from __future__ import annotations

import time
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.core.config import settings
from app.core.db import init_db
from app.core.guardrails import DISCLAIMER_FA
from app.data.education import EDUCATION_POSTS
from app.engines import astro, tarot
from app.routers import admin, astrology, auth, dashboard, education, fortune, modules
from app.schemas import HealthOut

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db(create_all=True)
    # ماژول‌های پیش‌فرض پارامتریک (ادمین می‌تواند ویرایش/غیرفعالشان کند)
    from app.core.db import get_session_factory
    from app.core.modules import seed_default_modules

    factory = get_session_factory()
    if factory is not None:
        try:
            with factory() as db:
                seed_default_modules(db)
        except Exception:  # pragma: no cover - seed نباید بالا آمدن اپ را بشکند
            pass
    yield


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.VERSION,
    description=(
        "API پلتفرم سرگرمی فال و طالع‌بینی شفاف.\n\n"
        "همهٔ پاسخ‌ها **فقط سرگرمی** هستند و هیچ‌کدام مشاورهٔ پزشکی، مالی یا حقوقی نیستند. "
        "هیچ مسیر پرداختی در این سرویس وجود ندارد."
    ),
    lifespan=lifespan,
    contact={"name": "Fortune Shafaf", "url": "https://github.com/Hadi111-php/_trade_ai_"},
    license_info={"name": "MIT (code) / CC BY 4.0 (tarot data)"},
)

# با کوکی نشست نمی‌توان از "*" استفاده کرد؛ در dev هر Origin بازتاب داده می‌شود
_cors = CORSMiddleware_kwargs = {
    "allow_origins": [] if "*" in settings.CORS_ORIGINS else settings.CORS_ORIGINS,
    "allow_origin_regex": ".*" if "*" in settings.CORS_ORIGINS else None,
}
app.add_middleware(
    CORSMiddleware,
    **_cors,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_guardrail_headers(request: Request, call_next):
    start = time.perf_counter()
    response = await call_next(request)
    response.headers["X-Entertainment-Only"] = "true"
    response.headers["X-Mode"] = "entertainment"
    response.headers["X-Disclaimer"] = "Entertainment only - not professional advice"
    response.headers["X-Process-Time-ms"] = f"{(time.perf_counter() - start) * 1000:.1f}"
    return response


app.include_router(fortune.router, prefix="/api")
app.include_router(astrology.router, prefix="/api")
app.include_router(education.router, prefix="/api")
app.include_router(auth.router, prefix="/api")
app.include_router(modules.router, prefix="/api")
app.include_router(dashboard.router, prefix="/api")
app.include_router(admin.router, prefix="/api")


@app.get("/api/health", response_model=HealthOut, tags=["meta"])
async def health() -> HealthOut:
    return HealthOut(
        status="ok",
        version=settings.VERSION,
        mode="entertainment",
        ai_enabled=settings.ai_enabled,
        astro_engine=astro.get_engine(),
        tarot_cards=len(tarot.load_deck()),
        education_posts=len(EDUCATION_POSTS),
        server_time=datetime.now().astimezone(),
    )


@app.get("/api/disclaimer", tags=["meta"])
async def disclaimer() -> dict:
    return {
        "fa": DISCLAIMER_FA,
        "en": "Entertainment only — not professional advice",
        "mode": "entertainment",
        "payments": "none",
        "ai_prompt_rules": [
            "بدون پیش‌بینی قطعی",
            "بدون ادعای درمان/مالی/حقوقی",
            "بدون ترس‌فروشی",
            "بدون اشاره به فرد یا کسب‌وکار خاص",
            "ارجاع به متخصص در تصمیم‌های جدی",
        ],
    }


@app.exception_handler(ValueError)
async def value_error_handler(request: Request, exc: ValueError):
    return JSONResponse(status_code=400, content={"detail": str(exc), "mode": "entertainment"})


# --- سرو کردن PWA استاتیک (اختیاری؛ در dev معمولاً Next.js جدا اجرا می‌شود) ---
if STATIC_DIR.exists():
    app.mount("/assets", StaticFiles(directory=STATIC_DIR), name="assets")

    @app.get("/", include_in_schema=False)
    async def index():
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/manifest.webmanifest", include_in_schema=False)
    async def manifest():
        return FileResponse(STATIC_DIR / "manifest.webmanifest", media_type="application/manifest+json")

    @app.get("/sw.js", include_in_schema=False)
    async def service_worker():
        # سرویس‌ورکر باید از ریشه سرو شود تا scope کل سایت را بگیرد
        return FileResponse(STATIC_DIR / "sw.js", media_type="application/javascript",
                            headers={"Service-Worker-Allowed": "/"})
