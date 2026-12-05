"""تست‌های منطق ربات (بدون نیاز به توکن یا شبکه)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "bot"))

from bot import anon_id_for, format_daily, format_tarot, handle_text  # noqa: E402


def test_anon_id_is_stable_but_not_raw_chat_id():
    a1 = anon_id_for(123456)
    a2 = anon_id_for(123456)
    assert a1 == a2
    assert "123456" not in a1
    assert len(a1) == 16


def test_start_message_has_disclaimer_and_no_payment():
    msg = handle_text("/start", 1)
    assert "سرگرمی" in msg
    assert "پرداخت" in msg
    assert "تضمین" not in msg


def test_daily_message():
    msg = format_daily(42)
    assert "فال امروز" in msg
    assert "سرگرمی" in msg


def test_tarot_message_has_one_card():
    msg = format_tarot()
    assert "کارت امروز" in msg
    assert "سرگرمی" in msg


def test_crisis_gets_support_not_fortune():
    msg = handle_text("می‌خوام خودم رو بکشم", 7)
    assert "۱۲۳" in msg
    assert "فال" not in msg.split("۱۲۳")[0]


def test_scam_request_refused():
    msg = handle_text("یک طلسم برای من باطل کن", 7)
    assert "طلسم" in msg
    assert "سرگرمی" in msg


def test_unknown_message_has_menu():
    msg = handle_text("سلام خوبی؟", 7)
    assert "/daily" in msg
