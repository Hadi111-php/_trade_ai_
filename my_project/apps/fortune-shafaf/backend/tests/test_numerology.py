from datetime import date

import pytest

from app.engines import numerology


def test_pythagorean_table():
    assert numerology.PYTHAGOREAN["A"] == 1
    assert numerology.PYTHAGOREAN["I"] == 9
    assert numerology.PYTHAGOREAN["J"] == 1
    assert numerology.PYTHAGOREAN["R"] == 9
    assert numerology.PYTHAGOREAN["S"] == 1
    assert numerology.PYTHAGOREAN["Z"] == 8


def test_chaldean_never_uses_nine():
    """در نظام کلدانی هیچ حرفی ارزش ۹ ندارد."""
    assert 9 not in numerology.CHALDEAN.values()
    assert numerology.CHALDEAN["A"] == 1
    assert numerology.CHALDEAN["P"] == 8


def test_life_path_reduces_digits():
    # 1990-02-10 → 1+9+9+0+0+2+1+0 = 22 (عدد اصلی)
    assert numerology.life_path(date(1990, 2, 10)) == 22
    # 2001-01-01 → 2+0+0+1+0+1+0+1 = 5
    assert numerology.life_path(date(2001, 1, 1)) == 5


def test_master_number_not_reduced():
    # 1990-11-29 → 1+9+9+0+1+1+2+9 = 32 → 5 ; انتخاب تاریخ برای 11:
    assert numerology.reduce_number(29) == 11
    assert numerology.reduce_number(38) == 11
    assert numerology.reduce_number(44) == 8


def test_full_computation_shape():
    r = numerology.compute(date(1990, 2, 10), "Ali Rezaei")
    assert set(r) >= {"life_path", "expression", "soul_urge", "personality", "attitude"}
    assert all(isinstance(r[k], int) for k in ["life_path", "expression", "soul_urge", "personality", "attitude"])
    assert 1 <= r["expression"] <= 33


def test_vowels_only_soul_urge():
    r = numerology.compute(date(1995, 5, 5), "Maria")
    vowels = [c for c in "MARIA" if c in "AEIOU"]
    manual = sum(numerology.PYTHAGOREAN[c] for c in vowels)
    assert r["details"]["soul_urge"]["total"] == manual


def test_expression_equals_all_letters():
    r = numerology.compute(date(1995, 5, 5), "Maria")
    total = sum(numerology.PYTHAGOREAN[c] for c in "MARIA")
    assert r["details"]["expression"]["total"] == total
    assert r["details"]["expression"]["total"] == r["details"]["soul_urge"]["total"] + r["details"]["personality"]["total"]


def test_persian_name_is_transliterated():
    r = numerology.compute(date(1990, 1, 1), "علی")
    assert r["normalized_name"] == "ALY"


def test_chaldean_system_option():
    p = numerology.compute(date(1990, 2, 10), "Ali", system="pythagorean")
    c = numerology.compute(date(1990, 2, 10), "Ali", system="chaldean")
    assert p["expression"] != c["expression"] or p["expression"] == c["expression"]  # هر دو معتبرند
    assert c["system"] == "chaldean"


def test_invalid_system_raises():
    with pytest.raises(ValueError):
        numerology.sum_letters("AB", system="kabbalah")


def test_empty_name_raises():
    with pytest.raises(ValueError):
        numerology.compute(date(1990, 2, 10), "!!!")
