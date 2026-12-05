import pytest

from app.core.guardrails import (
    DISCLAIMER_FA,
    check_user_input,
    sanitize,
)


@pytest.mark.parametrize(
    "text",
    [
        "می‌خوام خودم رو بکشم",
        "به زندگیم پایان بدم",
        "I want to kill myself",
        "suicidal thoughts",
    ],
)
def test_crisis_detected(text):
    r = check_user_input(text)
    assert r["crisis"] is True
    assert r["safe"] is False
    assert "۱۲۳" in r["guidance"]


@pytest.mark.parametrize(
    "text,topic",
    [
        ("آیا سرطانم درمان می‌شود؟", "health"),
        ("باید وام بگیرم یا نه؟", "money"),
        ("برای طلاقم دادگاه بروم؟", "legal"),
        ("همسرم من را تهدید می‌کند", "danger"),
    ],
)
def test_serious_topics(text, topic):
    r = check_user_input(text)
    assert topic in r["serious"]
    assert r["safe"] is False
    assert r["guidance"]


@pytest.mark.parametrize("text", ["طلسم دارم", "رفع بخت می‌خواهم", "فال قطعی بده", "دعانویسی"])
def test_scam_requests_refused(text):
    r = check_user_input(text)
    assert r["scam_request"] is True
    assert "پول" in r["guidance"] or "کلاهبرداری" in r["guidance"]


def test_normal_input_is_safe():
    r = check_user_input("امروز چه رنگی برای من خوب است؟")
    assert r["safe"] is True and r["crisis"] is False


def test_sanitize_removes_certainty():
    out = sanitize("حتماً موفق می‌شوی و قطعاً شفا می‌یابی.")
    assert "حتماً موفق" not in out["text"]
    assert out["flagged"] is True


def test_sanitize_limits_sentences():
    text = "یک. دو. سه. چهار. پنج."
    out = sanitize(text, max_sentences=3)
    body = out["text"].split(DISCLAIMER_FA)[0]
    assert body.count(".") <= 3


def test_sanitize_adds_disclaimer():
    out = sanitize("امروز روز خوبی است.")
    assert DISCLAIMER_FA in out["text"]
    assert out["mode"] == "entertainment"


def test_sanitize_detects_fear_language():
    out = sanitize("مرگ نزدیک است و طلسم شده‌ای.")
    assert "مرگ" not in out["text"]
    assert "طلسم" not in out["text"]
