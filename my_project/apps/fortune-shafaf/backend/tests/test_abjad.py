import pytest

from app.engines import abjad


def test_kabir_values_are_classic_table():
    """جدول ابجد کبیر باید همان مقادیر کلاسیک منبع (پایگاه حوزه) باشد."""
    assert abjad.KABIR["ا"] == 1
    assert abjad.KABIR["ی"] == 10
    assert abjad.KABIR["ک"] == 20
    assert abjad.KABIR["ق"] == 100
    assert abjad.KABIR["ر"] == 200
    assert abjad.KABIR["غ"] == 1000
    assert len(abjad.KABIR) == 28


def test_saghir_values():
    assert abjad.SAGHIR["ا"] == 1
    assert abjad.SAGHIR["ی"] == 10
    assert abjad.SAGHIR["ک"] == 8
    assert abjad.SAGHIR["ن"] == 2
    assert abjad.SAGHIR["س"] == 0   # ساقط
    assert abjad.SAGHIR["ش"] == 0   # ساقط
    assert abjad.SAGHIR["خ"] == 0   # ساقط
    assert abjad.SAGHIR["ظ"] == 0   # ساقط
    assert abjad.SAGHIR["غ"] == 4


def test_simple_name_sums():
    # "ب" + "د" = 2 + 4
    r = abjad.compute("بد")
    assert r["kabir"]["total"] == 6
    assert r["saghir"]["total"] == 6


def test_persian_special_letters_are_dropped():
    """پ، چ، ژ، گ در ابجد جایگاه ندارند و باید صفر شمرده شوند."""
    r = abjad.compute("پچژگ")
    assert r["kabir"]["total"] == 0
    assert r["saghir"]["total"] == 0
    assert set(r["saghit_letters_found"]) == {"پ", "چ", "ژ", "گ"}


def test_mixed_name_ignores_saghit():
    a = abjad.compute("پریسا")
    b = abjad.compute("ریسا")  # فقط «پ» حذف شده
    assert a["kabir"]["total"] == b["kabir"]["total"]
    assert a["saghir"]["total"] == b["saghir"]["total"]


def test_arabic_variants_normalized():
    """ي/ی و ك/ک باید یک ارزش داشته باشند."""
    assert abjad.compute("علي")["kabir"]["total"] == abjad.compute("علی")["kabir"]["total"]
    assert abjad.compute("كمال")["kabir"]["total"] == abjad.compute("کمال")["kabir"]["total"]


def test_reduction_keeps_master_numbers():
    assert abjad.reduce_number(11) == 11
    assert abjad.reduce_number(22) == 22
    assert abjad.reduce_number(33) == 33
    assert abjad.reduce_number(99) == 9
    assert abjad.reduce_number(1000 + 1) == 2


def test_empty_input_raises():
    with pytest.raises(ValueError):
        abjad.compute("   ")
    with pytest.raises(ValueError):
        abjad.compute("abc")
