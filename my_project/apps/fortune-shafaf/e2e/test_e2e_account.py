"""E2E — ثبت‌نام با تاریخ شمسی، ماژول پارامتریک، داشبورد و پنل ادمین.

اجرا:
    playwright install chromium
    BASE_URL=http://127.0.0.1:8000 pytest e2e -v
"""

from __future__ import annotations

import os
import random
import re

import pytest

pytest.importorskip("playwright.sync_api", reason="playwright نصب نیست")

BASE_URL = os.getenv("BASE_URL", "http://127.0.0.1:8000")


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(args=["--no-sandbox"])
            yield browser
            browser.close()
    except Exception as exc:  # noqa: BLE001  # pragma: no cover
        pytest.skip(f"مرورگر Playwright در دسترس نیست: {exc}")


@pytest.fixture()
def page(browser):
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    page = ctx.new_page()
    yield page
    ctx.close()


def goto_hash(page, hash_path: str, *, expect: str | None = None) -> None:
    """رفتن به یک مسیر هش‌محور با بارگذاری تازه (deterministic).

    دو نکتهٔ واقعی که این تابع حل می‌کند:
    1. page.goto() به همان داکیومنت با هشِ متفاوت «same-document navigation» است؛
       boot() دوباره اجرا نمی‌شود و state.account قدیمی/ناقص می‌ماند.
    2. wait_until="networkidle" در ناوبری هم‌داکیومنت فوراً برمی‌گردد و ممکن است
       رندر async روتر هنوز تمام نشده باشد → کلیک روی فرمی که هنوز نیست.
    پس: goto + reload واقعی، سپس انتظار برای سلکتور هدف.
    """
    page.goto(BASE_URL + "/" + hash_path, wait_until="load")
    page.reload(wait_until="networkidle")
    page.wait_for_selector("main")
    if expect:
        try:
            page.wait_for_selector(expect, timeout=25000)
        except Exception:  # noqa: BLE001  # هر خطای انتظار را به پیام گویا تبدیل می‌کنیم
            body = page.locator("main").inner_text()
            raise AssertionError(f"«{expect}» در {hash_path} ظاهر نشد. محتوای صفحه: {body[:400]}") from None


def register(page) -> str:
    username = f"e2e{random.randint(10000, 99999)}"
    page.goto(BASE_URL + "/#/register", wait_until="networkidle")
    page.fill("input[name=first_name]", "علی")
    page.fill("input[name=last_name]", "رضایی")
    page.fill("input[name=mother_name]", "فاطمه")
    page.select_option("select[name=birth_date_jalali_jy]", "1368")
    page.select_option("select[name=birth_date_jalali_jm]", "11")
    page.select_option("select[name=birth_date_jalali_jd]", "21")
    page.fill("input[name=username]", username)
    page.fill("input[name=password]", "secret1234")
    page.check("input[name=confirm]")
    page.click("#registerForm button[type=submit]")
    page.wait_for_url("**/#/dashboard", timeout=20000)
    # اطمینان از اینکه روتر رندر را تمام کرده (wait_for_url به تنهایی کافی نیست)
    page.wait_for_selector("main h1", timeout=20000)
    return username


def test_jalali_preview_shows_gregorian_equivalent(page):
    page.goto(BASE_URL + "/#/register", wait_until="networkidle")
    page.select_option("select[name=birth_date_jalali_jy]", "1368")
    page.select_option("select[name=birth_date_jalali_jm]", "11")
    page.select_option("select[name=birth_date_jalali_jd]", "21")
    preview = page.locator(".jpreview").first.inner_text()
    assert "۱۳۶۸" in preview
    assert "1990-02-10" in preview or "۱۹۹۰-۰۲-۱۰" in preview


def test_register_lands_on_dashboard_with_profile(page):
    register(page)
    assert "داشبورد" in page.locator("h1").inner_text()
    body = page.locator("main").inner_text()
    assert "۲۱ بهمن ۱۳۶۸" in body


def test_module_run_and_history(page):
    register(page)
    goto_hash(page, "#/m/full_profile", expect="#moduleForm")
    # نام باید از پروفایل پیش‌پر شده باشد
    assert page.input_value("input[name=full_name]") == "علی رضایی"
    page.click("#moduleForm button[type=submit]")
    page.wait_for_selector("#moduleOut .report-text", timeout=15000)
    first = page.locator("#moduleOut .report-text").inner_text()
    assert len(first) > 80

    # نسخهٔ متنی تازه باید متفاوت باشد
    page.click("#againBtn")
    page.wait_for_timeout(2500)
    second = page.locator("#moduleOut .report-text").inner_text()
    assert second != first

    goto_hash(page, "#/dashboard", expect=".report-row")
    page.wait_for_function(
        "() => document.querySelectorAll('.report-row').length >= 2", timeout=20000
    )
    page.locator(".report-row [data-act=open]").first.click()
    page.wait_for_selector(".modal-card .report-text")
    assert "سرگرمی" in page.locator(".modal-card").inner_text()


def test_admin_can_create_module_and_user_sees_it(page):
    username = register(page)

    # ارتقا را از مسیر API انجام می‌دهیم، نه با کلیک روی دکمه + location.reload()
    # (کلیک روی #promoteBtn در مرورگر واقعی مسابقهٔ زمانی داشت و timeout می‌داد).
    token = os.getenv("ADMIN_TOKEN", "")
    promoted = page.request.post(
        f"{BASE_URL}/api/admin/promote-me?username={username}",
        headers={"X-Admin-Token": token},
    )
    if promoted.status == 400:
        pytest.skip(
            "از قبل ادمین دیگری وجود دارد (promote فقط برای اولین ادمین است)؛ "
            "ساخت/اجرای ماژول در تست‌های واحد پوشش داده شده."
        )
    assert promoted.ok, f"ارتقای ادمین ناموفق: {promoted.status} {promoted.text()}"

    # نکتهٔ مهم: goto به همان مسیر با هشِ متفاوت یک «same-document navigation» است
    # و صفحه دوباره boot نمی‌شود؛ پس نشست قدیمی (is_admin=false) در حافظه می‌ماند.
    # یک reload واقعی لازم است تا /api/auth/me دوباره خوانده شود.
    page.goto(BASE_URL + "/#/admin", wait_until="networkidle")
    page.reload(wait_until="networkidle")
    page.wait_for_selector("main")
    assert page.locator("#promoteBtn").count() == 0, "بعد از ارتقا نباید صفحهٔ ارتقا دیده شود"

    page.wait_for_selector("[data-tab=newmodule]", timeout=20000)
    page.click("[data-tab=newmodule]")
    key = f"e2emod{random.randint(1000, 9999)}"
    page.fill("#moduleEditor input[name=key]", key)
    page.fill("#moduleEditor input[name=title]", "ماژول تست E2E")
    page.select_option("#moduleEditor select[name=engine]", "abjad")
    page.click("[data-panel=newmodule] #addField")
    row = page.locator("[data-panel=newmodule] .field-row").first
    row.locator("[name=key]").fill("full_name")
    row.locator("[name=label]").fill("نام")
    page.click("#moduleEditor button[type=submit]")
    page.wait_for_selector("#editorOut .note", timeout=15000)
    assert "ذخیره شد" in page.locator("#editorOut").inner_text()

    goto_hash(page, f"#/m/{key}", expect="#moduleForm")
    page.fill("input[name=full_name]", "سارا")
    page.click("#moduleForm button[type=submit]")
    page.wait_for_selector("#moduleOut .report-text", timeout=15000)
    assert len(page.locator("#moduleOut .report-text").inner_text()) > 50


def test_entertainment_banner_and_no_payment_links(page):
    page.goto(BASE_URL + "/#/modules", wait_until="networkidle")
    assert "سرگرمی" in page.locator(".banner").inner_text()
    html = page.content()
    assert not re.search(r"(درگاه|پرداخت آنلاین|خرید طلسم)", html)
