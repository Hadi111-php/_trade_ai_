"""E2E smoke test با Playwright — مسیرهای عمومی نسخهٔ ۰.۲ (بدون ورود).

اجرا:
    playwright install chromium
    BASE_URL=http://127.0.0.1:8000 pytest e2e -v

اگر مرورگر نصب نباشد، تست‌ها skip می‌شوند.

نکتهٔ مهم: در ۰.۲ مسیرهای قدیمی «/daily»، «/tarot»، «/numerology» و «/abjad»
حذف شده‌اند و همهٔ فال‌ها از طریق ماژول‌ها (`#/m/<key>`) اجرا می‌شوند.
"""

from __future__ import annotations

import os
import re

import pytest

pytest.importorskip("playwright.sync_api", reason="playwright نصب نیست")

BASE_URL = os.getenv("BASE_URL", "http://127.0.0.1:8000")

# ماژول‌های پیش‌فرض که seed می‌شوند
PUBLIC_MODULES = ["daily_personal", "abjad", "numerology", "tarot"]
ROUTES = ["/", "/#/modules", "/#/education", "/#/report", "/#/login", "/#/register"]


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


def test_entertainment_banner_on_every_page(page):
    for route in ROUTES:
        page.goto(BASE_URL + route, wait_until="domcontentloaded")
        banner = page.locator(".banner")
        assert banner.is_visible(), f"بنر سرگرمی در {route} دیده نشد"
        assert "سرگرمی" in banner.inner_text()


def test_no_404_route(page):
    """هیچ مسیر عمومی نباید «صفحه پیدا نشد» بدهد."""
    for route in ROUTES + [f"/#/m/{k}" for k in PUBLIC_MODULES]:
        page.goto(BASE_URL + route, wait_until="domcontentloaded")
        main = page.locator("main").inner_text()
        assert "صفحه پیدا نشد" not in main, f"مسیر {route} وجود ندارد"


def test_daily_module_renders_report(page):
    page.goto(BASE_URL + "/#/m/daily_personal", wait_until="networkidle")
    # این ماژول نام و تاریخ تولد شمسی را اجباری می‌خواهد
    page.fill("input[name=full_name]", "سارا محمدی")
    page.select_option("select[name=birth_date_jy]", "1370")
    page.select_option("select[name=birth_date_jm]", "5")
    page.select_option("select[name=birth_date_jd]", "12")
    page.click("#moduleForm button[type=submit]")
    page.wait_for_selector("#moduleOut .report-text", timeout=20000)

    text = page.locator("#moduleOut .report-text").inner_text()
    assert len(text) > 60
    banned = re.compile(r"(قطعاً موفق|تضمینی|مرگ نزدیک|طلسم شده)")
    assert not banned.search(text)
    # نشان «سرگرمی» در هر گزارش
    assert "سرگرمی" in page.locator("#moduleOut").inner_text()


def test_numerology_needs_name_and_validates(page):
    page.goto(BASE_URL + "/#/m/numerology", wait_until="networkidle")
    page.wait_for_selector("#moduleForm button[type=submit]")
    page.fill("input[name=full_name]", "سارا محمدی")
    page.click("#moduleForm button[type=submit]")
    page.wait_for_selector("#moduleOut .report-text", timeout=20000)
    assert "سرگرمی" in page.locator("#moduleOut").inner_text()


def test_tarot_draws_three_cards(page):
    page.goto(BASE_URL + "/#/m/tarot", wait_until="networkidle")
    page.wait_for_selector("#moduleForm button[type=submit]")
    # فیلدهای اجباری (نام/تاریخ) را پر می‌کنیم تا اعتبارسنجی مرورگر جلوی submit را نگیرد
    if page.locator("input[name=full_name]").count():
        page.fill("input[name=full_name]", "سارا محمدی")
    if page.locator("select[name=birth_date_jy]").count():
        page.select_option("select[name=birth_date_jy]", "1370")
        page.select_option("select[name=birth_date_jm]", "5")
        page.select_option("select[name=birth_date_jd]", "12")
    page.click("#moduleForm button[type=submit]")
    page.wait_for_selector("#moduleOut .tarot-card", timeout=20000)
    assert page.locator("#moduleOut .tarot-card").count() == 3


def test_education_article_opens(page):
    page.goto(BASE_URL + "/#/education", wait_until="networkidle")
    page.click("text=۷ علامت ترس‌فروشی در فال و طالع‌بینی")
    page.wait_for_selector(".article h1")
    assert "ترس" in page.locator(".article h1").inner_text()


def test_anonymous_report_form(page):
    page.goto(BASE_URL + "/#/report", wait_until="networkidle")
    page.select_option("select[name=category]", "fear_selling")
    page.fill("textarea[name=description]", "گفت طلسم شدی و باید پول بدهم. شماره‌ام 09121234567.")
    page.click("#reportForm button")
    page.wait_for_selector("#reportOut .note")
    text = page.locator("#reportOut").inner_text()
    assert "ثبت شد" in text
    assert "هیچ شناسه" in text


def test_pwa_manifest_and_service_worker(page):
    resp = page.goto(BASE_URL + "/manifest.webmanifest")
    assert resp.ok
