"""تست‌های قرارداد API — شامل معیارهای پذیرش."""

import re


def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["mode"] == "entertainment"
    assert body["tarot_cards"] == 78
    assert body["education_posts"] == 7
    assert r.headers["X-Entertainment-Only"] == "true"


def test_daily_without_login(client):
    r = client.get("/api/fortune/daily")
    assert r.status_code == 200
    d = r.json()
    assert d["new_anon_id"] is True
    assert d["mode"] == "entertainment"
    assert "سرگرمی" in d["disclaimer"]
    assert 1 <= len(d["lucky_numbers"]) <= 2


def test_daily_is_stable_for_same_anon(client):
    a = client.get("/api/fortune/daily", params={"anon_id": "abc", "day": "2026-02-02"}).json()
    b = client.get("/api/fortune/daily", params={"anon_id": "abc", "day": "2026-02-02"}).json()
    assert a["theme"] == b["theme"]
    assert a["energy"] == b["energy"]


def test_daily_future_date_rejected(client):
    r = client.get("/api/fortune/daily", params={"day": "2999-01-01"})
    assert r.status_code == 400


def test_tarot_spread(client):
    r = client.post("/api/fortune/tarot", json={"spread": "three"})
    assert r.status_code == 200
    body = r.json()
    assert len(body["cards"]) == 3
    assert body["interpretation"]
    assert "سرگرمی" in body["disclaimer"]


def test_tarot_invalid_spread(client):
    assert client.post("/api/fortune/tarot", json={"spread": "seven"}).status_code == 422


def test_tarot_catalog(client):
    r = client.get("/api/fortune/tarot/cards")
    assert r.json()["total"] == 78
    one = client.get("/api/fortune/tarot/cards/the-fool")
    assert one.json()["name"] == "The Fool"
    assert client.get("/api/fortune/tarot/cards/nope").status_code == 404


def test_numerology(client):
    r = client.post("/api/fortune/numerology", json={"birth_date": "1990-02-10", "full_name": "Ali Rezaei"})
    assert r.status_code == 200
    res = r.json()["result"]
    assert res["life_path"] == 22
    assert r.json()["interpretation"]


def test_numerology_invalid_date(client):
    r = client.post("/api/fortune/numerology", json={"birth_date": "1800-01-01", "full_name": "Ali"})
    assert r.status_code == 422


def test_abjad(client):
    r = client.post("/api/fortune/abjad", json={"name": "علی"})
    assert r.status_code == 200
    res = r.json()["result"]
    assert res["kabir"]["total"] == 110  # ع70 + ل30 + ی10
    assert res["saghir"]["total"] == 26  # ع10 + ل6 + ی10


def test_zodiac(client):
    r = client.post("/api/astrology/zodiac", json={"birth_date": "1990-03-25"})
    assert r.json()["result"]["sign_fa"] == "حمل"
    assert len(client.get("/api/astrology/zodiac").json()["signs"]) == 12


def test_chinese(client):
    r = client.post("/api/astrology/chinese-zodiac", json={"birth_date": "1990-06-01"})
    assert r.json()["result"]["animal_fa"] == "اسب"


def test_full_chart(client):
    r = client.post("/api/astrology/chart", json={
        "birth_date": "1990-02-10", "birth_time": "12:00", "utc_offset": 3.5, "lat": 35.6892, "lon": 51.389,
    })
    assert r.status_code == 200
    chart = r.json()["chart"]
    assert chart["sun_sign"] == "دلو"
    assert chart["ascendant_sign"]
    assert len(chart["planets"]) == 10
    assert isinstance(chart["aspects"], list)


def test_education_posts(client):
    posts = client.get("/api/education/posts").json()
    assert len(posts) == 7
    slugs = {p["slug"] for p in posts}
    assert "signs-of-fear-selling" in slugs
    assert "how-to-report" in slugs
    one = client.get("/api/education/posts/signs-of-fear-selling")
    assert one.status_code == 200
    assert client.get("/api/education/posts/xx").status_code == 404


def test_anonymous_report_strips_pii(client):
    r = client.post("/api/report", json={
        "category": "fear_selling",
        "description": "فلانی گفت طلسم شدی و باید پول بدهم. شماره‌ام 09121234567 و ایمیل a@b.com است.",
    })
    assert r.status_code == 200
    body = r.json()
    assert "IP" in body["message"]
    assert "anon_id" not in body["stored_fields"]


def test_report_validation(client):
    assert client.post("/api/report", json={"category": "x", "description": "یک توضیح کافی" * 3}).status_code == 422
    assert client.post("/api/report", json={"category": "fraud", "description": "کوتاه"}).status_code == 422


def test_admin_requires_token(client):
    from app.core.config import settings

    assert client.get("/api/admin/reports").status_code == 401
    # توکن را از تنظیمات می‌خوانیم تا تست به مقدار ثابت وابسته نباشد (CI توکن دیگری می‌دهد)
    ok = client.get("/api/admin/reports", headers={"X-Admin-Token": settings.ADMIN_TOKEN})
    assert ok.status_code == 200


def test_disclaimer_endpoint(client):
    d = client.get("/api/disclaimer").json()
    assert d["payments"] == "none"
    assert d["mode"] == "entertainment"


def test_no_response_contains_certainty_phrases(client):
    """معیار پذیرش: هیچ خروجی شامل جملهٔ قطعی/ترسناک نباشد."""
    banned = re.compile(r"(قطعاً موفق|تضمینی|قطعاً شفا|مرگ نزدیک|طلسم شده‌ای)")
    responses = [
        client.get("/api/fortune/daily").json()["message"],
        client.post("/api/fortune/tarot", json={"spread": "three"}).json()["interpretation"],
        client.post("/api/fortune/abjad", json={"name": "رضا"}).json()["interpretation"],
        client.post("/api/fortune/numerology", json={"birth_date": "1995-05-05", "full_name": "Sara"}).json()["interpretation"],
    ]
    for text in responses:
        assert not banned.search(text), text


def test_openapi_schema_available(client):
    spec = client.get("/openapi.json").json()
    assert spec["info"]["title"].startswith("فال شفاف")
    assert "/api/fortune/daily" in spec["paths"]
