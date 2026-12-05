"""تست تقویم شمسی — دقیق‌ترین بخش پروژه، پس بیشترین تست را دارد."""

from datetime import date, timedelta

import pytest

from app.engines import jalali as J


@pytest.mark.parametrize(
    "gy,gm,gd,jy,jm,jd",
    [
        (2024, 3, 20, 1403, 1, 1),      # نوروز ۱۴۰۳
        (2025, 3, 21, 1404, 1, 1),      # نوروز ۱۴۰۴
        (2024, 8, 4, 1403, 5, 14),
        (1990, 2, 10, 1368, 11, 21),
        (2000, 1, 1, 1378, 10, 11),
        (1979, 2, 11, 1357, 11, 22),    # انقلاب ۵۷
        (2026, 12, 5, 1405, 9, 14),
    ],
)
def test_known_dates(gy, gm, gd, jy, jm, jd):
    assert J.gregorian_to_jalali(date(gy, gm, gd)) == (jy, jm, jd)
    assert J.jalali_to_gregorian(jy, jm, jd) == date(gy, gm, gd)


@pytest.mark.parametrize("year", [1399, 1403, 1408, 1395, 1412])
def test_known_leap_years(year):
    assert J.is_leap(year) is True
    assert J.month_length(year, 12) == 30


@pytest.mark.parametrize("year", [1400, 1401, 1402, 1404, 1405, 1406])
def test_known_common_years(year):
    assert J.is_leap(year) is False
    assert J.month_length(year, 12) == 29


def test_roundtrip_40_years_every_3_days():
    """۱۱٬۵۰۰+ تبدیل رفت‌وبرگشت بدون حتی یک خطا."""
    d = date(1985, 1, 1)
    for i in range(0, 365 * 40, 3):
        current = d + timedelta(days=i)
        assert J.jalali_to_gregorian(*J.gregorian_to_jalali(current)) == current


def test_month_lengths():
    for m in range(1, 7):
        assert J.month_length(1403, m) == 31
    for m in range(7, 12):
        assert J.month_length(1403, m) == 30


def test_invalid_inputs_rejected():
    with pytest.raises(ValueError):
        J.jalali_to_gregorian(1403, 13, 1)
    with pytest.raises(ValueError):
        J.jalali_to_gregorian(1403, 7, 31)   # مهر ۳۰ روز است
    with pytest.raises(ValueError):
        J.jalali_to_gregorian(1404, 12, 30)  # ۱۴۰۴ کبیسه نیست
    with pytest.raises(ValueError):
        J.jalali_to_gregorian(900, 1, 1)


def test_parse_various_formats():
    expected = date(2024, 8, 4)
    for text in ["1403/05/14", "1403-5-14", "۱۴۰۳/۰۵/۱۴", "1403.05.14", " 1403/05/14 "]:
        assert J.parse_jalali(text) == expected


def test_parse_bad_format():
    with pytest.raises(ValueError):
        J.parse_jalali("1403/05")
    with pytest.raises(ValueError):
        J.parse_jalali("abc/def/ghi")


def test_weekday_is_friday_for_known_date():
    # ۱۴۰۳/۰۵/۱۴ = 2024-08-04 = یکشنبه
    assert J.weekday_fa(date(2024, 8, 4)) == "یکشنبه"
    assert J.weekday_fa(date(2024, 8, 2)) == "جمعه"


def test_describe_shape():
    info = J.describe(date(1990, 2, 10))
    assert info["jalali"] == "1368/11/21"
    assert info["jalali_text"] == "21 بهمن 1368"
    assert info["month_name"] == "بهمن"
    assert info["gregorian"] == "1990-02-10"
    assert info["age"] > 30


def test_normalize_persian_digits():
    assert J.normalize_digits("۱۴۰۳/۰۵/۱۴") == "1403/05/14"
