import re
from datetime import date

import pytest

from app.engines import daily, tarot


def test_deck_has_78_cards():
    deck = tarot.load_deck()
    assert len(deck) == 78
    majors = [c for c in deck if c["arcana"] == "major"]
    assert len(majors) == 22
    assert len({c["id"] for c in deck}) == 78


def test_every_card_has_required_fields():
    for c in tarot.load_deck():
        assert c["upright"] and c["reversed"]
        assert len(c["keywords"]) >= 4
        assert c["yes_no"]["summary"]
        assert c["image"].startswith("https://")


def test_three_card_spread_no_duplicates():
    d = tarot.draw("three")
    assert len(d["cards"]) == 3
    assert len({c["id"] for c in d["cards"]}) == 3
    assert [c["position"] for c in d["cards"]] == ["گذشته", "حال", "آینده"]
    for c in d["cards"]:
        assert c["orientation"] in {"upright", "reversed"}


def test_orientation_meaning_matches_data():
    for _ in range(30):
        d = tarot.draw("single")
        c = d["cards"][0]
        src = tarot.get_card(c["id"])
        expected = src["upright"] if c["orientation"] == "upright" else src["reversed"]
        assert c["meaning"] == expected


def test_both_orientations_occur():
    seen = set()
    for _ in range(200):
        seen.add(tarot.draw("single")["cards"][0]["orientation"])
    assert seen == {"upright", "reversed"}


def test_invalid_spread_raises():
    with pytest.raises(ValueError):
        tarot.draw("hundred")


def test_daily_is_deterministic_for_same_anon_and_day():
    a = daily.compute("anon-1", date(2026, 1, 1))
    b = daily.compute("anon-1", date(2026, 1, 1))
    assert a == b


def test_daily_differs_by_user_and_day():
    a = daily.compute("anon-1", date(2026, 1, 1))
    b = daily.compute("anon-2", date(2026, 1, 1))
    c = daily.compute("anon-1", date(2026, 1, 2))
    assert a["theme"] != b["theme"] or a["color"] != b["color"] or a["mood"] != b["mood"]
    assert a["theme"] != c["theme"] or a["color"] != c["color"] or a["mood"] != c["mood"]


def test_daily_has_no_fear_language():
    banned = re.compile(r"(قطعاً|حتماً|تضمینی|مرگ|بدبختی قطعی|طلسم|شفا)")
    for i in range(200):
        d = daily.compute(f"user-{i}", date(2026, 3, 1))
        text = f"{d['theme']} {d['message']} {d['affirmation']} {d['note']}"
        assert not banned.search(text), text


def test_daily_lucky_numbers_are_distinct():
    for i in range(50):
        d = daily.compute(f"u{i}", date(2026, 5, 5))
        assert len(set(d["lucky_numbers"])) == len(d["lucky_numbers"])
