"""Seed — پر کردن دیتابیس با محتوای اولیه.

اجرا:
    python scripts/seed.py                # کارت‌ها + مقاله‌ها + یک گزارش نمونه
    python scripts/seed.py --reset        # پاک کردن جداول قبل از seed
    python scripts/seed.py --demo-user    # ساخت یک کاربر ناشناس نمونه
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.db import (  # noqa: E402
    AnonReport,
    EducationPost,
    TarotCard,
    User,
    get_session_factory,
    init_db,
)
from app.core.modules import seed_default_modules  # noqa: E402
from app.data.education import EDUCATION_POSTS  # noqa: E402
from app.engines.tarot import load_deck  # noqa: E402


def seed_tarot(db) -> int:
    existing = {c.id for c in db.query(TarotCard.id).all()}
    added = 0
    for c in load_deck():
        if c["id"] in existing:
            continue
        db.add(TarotCard(
            id=c["id"], name=c["name"], number=c["number"], arcana=c["arcana"],
            suit=c["suit"], rank=c["rank"], keywords=c["keywords"],
            upright=c["upright"], reversed=c["reversed"], yes_no=c["yes_no"],
            element=c["element"], astrology=c["astrology"], image_url=c["image"],
        ))
        added += 1
    db.commit()
    return added


def seed_education(db) -> int:
    added = 0
    for i, p in enumerate(EDUCATION_POSTS):
        if db.query(EducationPost).filter_by(slug=p["slug"]).first():
            continue
        db.add(EducationPost(
            slug=p["slug"], title=p["title"], summary=p["summary"], body=p["body"],
            category=p["category"],
            published_at=datetime(2026, 1, 1 + i, tzinfo=UTC),
        ))
        added += 1
    db.commit()
    return added


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed دیتابیس فال شفاف")
    parser.add_argument("--reset", action="store_true", help="پاک کردن داده‌های موجود")
    parser.add_argument("--demo-user", action="store_true", help="ساخت کاربر ناشناس نمونه")
    parser.add_argument("--demo-report", action="store_true", help="ساخت گزارش نمونه")
    args = parser.parse_args()

    init_db(create_all=True)
    factory = get_session_factory()

    with factory() as db:
        if args.reset:
            for model in (TarotCard, EducationPost, AnonReport, User):
                db.query(model).delete()
            db.commit()
            print("🧹 جداول پاک شدند.")

        cards = seed_tarot(db)
        posts = seed_education(db)
        modules = seed_default_modules(db)
        print(f"🧩 {modules} ماژول پیش‌فرض اضافه شد.")
        print(f"🃏 {cards} کارت تاروت اضافه شد (مجموع: {db.query(TarotCard).count()}).")
        print(f"📚 {posts} مقاله اضافه شد (مجموع: {db.query(EducationPost).count()}).")

        if args.demo_report:
            db.add(AnonReport(
                category="fear_selling",
                description="نمونه: کسی گفت «طلسم شده‌ای، تا امشب باید پول واریز کنی». هیچ شناسه‌ای ذخیره نشد.",
            ))
            db.commit()
            print("🕊️ یک گزارش نمونه اضافه شد.")

        if args.demo_user:
            db.add(User(anon_id="demo-anon-0001"))
            db.commit()
            print("👤 کاربر ناشناس نمونه ساخته شد.")

    print("✅ Seed کامل شد.")


if __name__ == "__main__":
    main()
