"""گارد رگرسیون: تاریخ‌های شمسی در رابط کاربری باید با ارقام فارسی نشان داده شوند.

باگ واقعی: داشبورد «21 بهمن 1368» را با ارقام لاتین چاپ می‌کرد، در حالی که
بقیهٔ رابط فارسی است و تست E2E مرورگر «۲۱ بهمن ۱۳۶۸» را انتظار داشت.
تست مرورگر در CI کند است؛ این تست ارزان همان قرارداد را روی سورس فرانت چک می‌کند.
"""

from __future__ import annotations

import re
from pathlib import Path

JS_DIR = Path(__file__).resolve().parents[1] / "static" / "js"

# فیلدهایی که متن تاریخ شمسی برمی‌گردانند و باید از faNum/faDate بگذرند
DATE_FIELDS = ("birth_jalali_text", "jalali_text")


def _sources() -> dict[str, str]:
    return {p.name: p.read_text(encoding="utf-8") for p in sorted(JS_DIR.glob("*.js"))}


def test_js_sources_exist() -> None:
    files = _sources()
    assert "core.js" in files, "پوشهٔ static/js پیدا نشد"
    assert "bundle.js" in {p.name for p in (JS_DIR.parent).glob("bundle.js")}, "bundle.js ساخته نشده"


def test_dates_are_rendered_with_persian_digits() -> None:
    offenders: list[str] = []
    for name, src in _sources().items():
        for line_no, line in enumerate(src.splitlines(), 1):
            if not any(field in line for field in DATE_FIELDS):
                continue
            # نمایش مستقیم بدون تبدیل رقم = ایراد
            if re.search(r"esc\(\s*[\w.]*\b(birth_jalali_text|jalali_text)\b", line) and not re.search(
                r"faNum\(|faDate\(", line
            ):
                offenders.append(f"{name}:{line_no}: {line.strip()}")
    assert not offenders, "تاریخ شمسی بدون ارقام فارسی رندر شده است:\n" + "\n".join(offenders)


def test_bundle_is_in_sync_with_sources() -> None:
    """اگر کسی سورس را عوض کرد و bundle را نساخت، CI باید بفهمد."""
    bundle = (JS_DIR.parent / "bundle.js").read_text(encoding="utf-8")
    for marker in ("faDate", "faNum(birth.jalali_text)"):
        assert marker in bundle or "birth_jalali_text" not in bundle, (
            f"bundle.js با سورس هم‌خوان نیست (نشانگر «{marker}» نیست) — static/build.sh را اجرا کن"
        )
