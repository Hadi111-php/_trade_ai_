"""E2E smoke test با Playwright — مسیر «فال روزانه» + بنر سرگرمی.

اجرا:
    playwright install chromium
    BASE_URL=http://127.0.0.1:8000 pytest e2e -v

اگر مرورگر نصب نباشد، تست‌ها skip می‌شوند (تا CI بدون مرورگر هم سبز بماند).
"""

from __future__ import annotations

import os
import re

import pytest

playwright_api = pytest.importorskip("playwright.sync_api", reason="playwright نصب نیست")

BASE_URL = os.getenv("BASE_URL", "http://127.0.0.1:8000")


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(args=["--no-sandbox"])
            yield browser
            browser.close()
    except Exception as exc:  # pragma: no cover
        pytest.skip(f"مرورگر Playwright در دسترس نیست: {exc}")


@pytest.fixture()
def page(browser):
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    page = ctx.new_page()
    yield page
    ctx.close()


def test_entertainment_banner_on_every_page(page):
    for route in ["/", "/#/daily", "/#/tarot", "/#/numerology", "/#/abjad", "/#/astro", "/#/education", "/#/report"]:
        page.goto(BASE_URL + route, wait_until="domcontentloaded")
        banner = page.locator(".banner")
        assert banner.is_visible()
        assert "سرگرمی" in banner.inner_text()


def test_daily_flow_without_login(page):
    page.goto(BASE_URL + "/#/daily", wait_until="networkidle")
    page.wait_for_selector(".metric")

    labels = page.locator(".metric .label").all_inner_texts()
    assert "رنگ روز" in labels
    assert "عددهای روز" in labels

    message = page.locator(".result h2").inner_text()
    assert len(message) > 5

    # هیچ جمله قطعی/ترسناکی نباید باشد
    banned = re.compile(r"(قطعاً موفق|تضمینی|مرگ نزدیک|طلسم شده)")
    assert not banned.search(message)

    # شناسهٔ ناشناس ساخته می‌شود و فال ثابت می‌ماند
    first = message
    page.reload(wait_until="networkidle")
    page.wait_for_selector(".result h2")
    assert page.locator(".result h2").inner_text() == first


def test_tarot_draw(page):
    page.goto(BASE_URL + "/#/tarot", wait_until="networkidle")
    page.click("#tarotForm button")
    page.wait_for_selector("#tarotOut .tarot-card")
    assert page.locator("#tarotOut .tarot-card").count() == 3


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
    assert "فال شفاف" in resp.text()
    sw = page.goto(BASE_URL + "/sw.js")
    assert sw.ok
