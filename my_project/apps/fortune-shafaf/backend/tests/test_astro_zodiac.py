from datetime import UTC, date, datetime

import pytest

from app.engines import astro, chinese, zodiac


@pytest.mark.parametrize(
    "d,expected",
    [
        (date(1990, 3, 21), "حمل"),
        (date(1990, 4, 19), "حمل"),
        (date(1990, 4, 21), "ثور"),
        (date(1990, 7, 23), "اسد"),
        (date(1990, 12, 21), "قوس"),
        (date(1990, 12, 22), "جدی"),
        (date(1990, 1, 19), "جدی"),
        (date(1990, 1, 20), "دلو"),
        (date(1990, 2, 19), "دلو"),
        (date(1990, 2, 20), "حوت"),
        (date(1990, 2, 10), "دلو"),
    ],
)
def test_zodiac_boundaries(d, expected):
    assert zodiac.compute(d)["sign_fa"] == expected


def test_all_signs_count_and_order():
    signs = zodiac.all_signs()
    assert len(signs) == 12
    assert signs[0]["sign_fa"] == "حمل"


def test_boundary_warning():
    assert zodiac.compute(date(1990, 3, 21))["boundary_warning"] is True
    assert zodiac.compute(date(1990, 3, 25))["boundary_warning"] is False


def test_every_sign_computable_over_a_year():
    found = set()
    d = date(1990, 1, 1)
    from datetime import timedelta

    for _ in range(365):
        found.add(zodiac.compute(d)["sign_fa"])
        d += timedelta(days=1)
    assert len(found) == 12


def test_chinese_zodiac_basic():
    assert chinese.compute(date(1990, 6, 1))["animal_fa"] == "اسب"
    assert chinese.compute(date(2000, 6, 1))["animal_fa"] == "اژدها"
    r = chinese.compute(date(1990, 6, 1))
    assert r["element_fa"] in {"چوب", "آتش", "خاک", "فلز", "آب"}
    assert r["ganzhi"]


def test_chinese_new_year_edge():
    """متولد ۱۵ ژانویه ۲۰۲۴ هنوز در سال خرگوش است، نه اژدها."""
    assert chinese.compute(date(2024, 1, 15))["animal_fa"] == "خرگوش"
    assert chinese.compute(date(2024, 6, 1))["animal_fa"] == "اژدها"


def test_sun_position_matches_known_ephemeris():
    """خورشید در ۱ ژانویه ۲۰۲۴ ساعت ۱۲ UTC حدود ۲۸۰.۵۵ درجه است (تقویم نجومی)."""
    pos = astro.planetary_positions(datetime(2024, 1, 1, 12, tzinfo=UTC))
    assert abs(pos["sun"]["longitude"] - 280.55) < 0.05
    assert pos["sun"]["sign_fa"] == "جدی"


def test_ascendant_is_in_range():
    asc = astro.ascendant(datetime(1990, 2, 10, 8, 30, tzinfo=UTC), 35.6892, 51.389)
    assert 0 <= asc["longitude"] < 360
    assert asc["sign_fa"] in zodiac.ORDER


def test_aspects_are_within_orb():
    chart = astro.chart(datetime(1990, 2, 10, 8, 30, tzinfo=UTC))
    for a in chart["aspects"]:
        assert a["orb"] <= a["orb_limit"] + 1e-9
    # با orb بزرگ‌تر تعداد جنبه‌ها نباید کمتر شود
    wide = astro.chart(datetime(1990, 2, 10, 8, 30, tzinfo=UTC), orb_scale=2.0)
    assert len(wide["aspects"]) >= len(chart["aspects"])


def test_sign_of_wraps_around():
    assert astro.sign_of(0)["sign_fa"] == "حمل"
    assert astro.sign_of(359.9)["sign_fa"] == "حوت"
    assert astro.sign_of(-1)["sign_fa"] == "حوت"
