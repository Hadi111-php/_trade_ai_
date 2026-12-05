"""تست سیستم ماژولار پارامتریک: اعتبارسنجی فیلد، اجرا، تنوع متن، CRUD ادمین."""

import uuid

import pytest

from app.core.modules import FieldError, coerce_inputs, validate_schema


def uniq(prefix="u"):
    return f"{prefix}{uuid.uuid4().hex[:8]}"


def make_user(client, admin=False, style=None):
    username = uniq()
    client.post("/api/auth/register", json={
        "username": username, "password": "secret1234", "first_name": "علی",
        "last_name": "رضایی", "mother_name": "فاطمه", "birth_date_jalali": "1368/11/21",
    })
    if style:
        client.patch("/api/auth/me", json={"style_pref": style})
    if admin:
        from app.core.db import Account, get_session_factory

        with get_session_factory()() as db:
            row = db.query(Account).filter(Account.username == username).first()
            row.is_admin = 1
            db.commit()
    return username


# ------------------------- اعتبارسنجی پارامتریک -------------------------
def test_validate_schema_ok():
    fields = validate_schema([
        {"key": "full_name", "type": "text", "label": "نام", "required": True},
        {"key": "birth_date", "type": "date_jalali", "label": "تولد"},
    ])
    assert len(fields) == 2
    assert fields[1]["type"] == "date_jalali"


@pytest.mark.parametrize("bad", [
    [],
    [{"key": "NAME", "type": "text"}],
    [{"key": "x", "type": "weird"}],
    [{"key": "ok", "type": "select"}],
    [{"key": "a", "type": "text"}, {"key": "a", "type": "text"}],
])
def test_validate_schema_rejects_bad(bad):
    with pytest.raises(FieldError):
        validate_schema(bad)


def test_coerce_jalali_input():
    fields = validate_schema([{"key": "birth_date", "type": "date_jalali", "label": "تولد", "required": True}])
    out = coerce_inputs(fields, {"birth_date": "1368/11/21"})
    assert out["birth_date"].isoformat() == "1990-02-10"


def test_coerce_rejects_future_and_old():
    fields = validate_schema([{"key": "birth_date", "type": "date_jalali", "label": "تولد"}])
    with pytest.raises(FieldError):
        coerce_inputs(fields, {"birth_date": "1500/01/01"})
    with pytest.raises(FieldError):
        coerce_inputs(fields, {"birth_date": "1200/01/01"})


def test_coerce_select_and_required():
    fields = validate_schema([
        {"key": "sys", "type": "select", "label": "سیستم", "options": [{"value": "a", "label": "A"}]},
        {"key": "must", "type": "text", "label": "اجباری", "required": True},
    ])
    with pytest.raises(FieldError):
        coerce_inputs(fields, {"sys": "z", "must": "x"})
    with pytest.raises(FieldError):
        coerce_inputs(fields, {"sys": "a"})


# ------------------------- اجرای ماژول -------------------------
def test_modules_listed_and_seeded(client):
    client.post("/api/auth/logout")
    mods = client.get("/api/modules").json()
    keys = {m["key"] for m in mods}
    assert {"daily_personal", "full_profile", "abjad", "numerology", "tarot", "astro"} <= keys
    assert all(m["enabled"] for m in mods)


def test_run_module_as_guest_saves_nothing(client):
    client.post("/api/auth/logout")
    r = client.post("/api/modules/abjad/run", json={"inputs": {"full_name": "علی"}})
    assert r.status_code == 200
    body = r.json()
    assert body["report_id"] is None
    assert body["text"]
    assert "سرگرمی" in body["disclaimer"]


def test_run_module_as_user_saves_report(client):
    make_user(client)
    r = client.post("/api/modules/full_profile/run", json={"inputs": {}})
    assert r.status_code == 200
    body = r.json()
    assert body["report_id"] is not None
    assert body["text"]
    assert body["facts"]


def test_profile_prefills_name_and_birth(client):
    make_user(client)
    # ورودی خالی → از پروفایل پر می‌شود
    r = client.post("/api/modules/numerology/run", json={"inputs": {}})
    assert r.status_code == 200
    body = r.json()
    assert body["facts"]
    assert any("مسیر زندگی" in f for f in body["facts"])


def test_texts_are_varied_for_same_user(client):
    make_user(client)
    texts = []
    for _ in range(6):
        r = client.post("/api/modules/abjad/run", json={"inputs": {"full_name": "علی رضایی"}})
        texts.append(r.json()["text"])
    assert len(set(texts)) == len(texts), "متن‌ها نباید تکراری باشند"


def test_texts_differ_between_users(client):
    texts = []
    for _ in range(3):
        client.post("/api/auth/logout")
        make_user(client)
        r = client.post("/api/modules/full_profile/run", json={"inputs": {"full_name": "علی رضایی", "birth_date": "1368/11/21"}})
        texts.append(r.json()["text"])
    assert len(set(texts)) >= 2


def test_style_request_is_honored(client):
    make_user(client)
    r = client.post("/api/modules/abjad/run", json={"inputs": {"full_name": "سارا"}, "style": "playful"})
    assert r.json()["style"] == "playful"


def test_bad_input_returns_400(client):
    make_user(client)
    r = client.post("/api/modules/abjad/run", json={"inputs": {"full_name": "   "}})
    assert r.status_code in (400, 422)


def test_unknown_module_404(client):
    make_user(client)
    assert client.post("/api/modules/nope/run", json={"inputs": {}}).status_code == 404


def test_tarot_module_returns_cards(client):
    make_user(client)
    r = client.post("/api/modules/tarot/run", json={"inputs": {"spread": "three"}})
    body = r.json()
    assert len(body["data"]["cards"]) == 3


def test_astro_module_returns_planets(client):
    make_user(client)
    r = client.post("/api/modules/astro/run", json={"inputs": {"birth_date": "1368/11/21", "birth_time": "08:30"}})
    body = r.json()
    assert len(body["data"]["planets"]) == 10
    assert body["data"]["sun_sign"]


# ------------------------- ادمین: CRUD ماژول -------------------------
def admin_client(client):
    make_user(client, admin=True)
    return client


def test_admin_endpoints_require_admin(client):
    make_user(client)
    assert client.get("/api/admin/stats").status_code == 403
    client.post("/api/auth/logout")
    assert client.get("/api/admin/stats").status_code == 401


def test_admin_create_edit_delete_module(client):
    admin_client(client)
    key = uniq("mod")
    payload = {
        "key": key, "title": "ماژول تست", "description": "یک ماژول آزمایشی",
        "icon": "🧪", "category": "fun", "engine": "abjad",
        "fields": [{"key": "full_name", "type": "text", "label": "نام", "required": True}],
        "config": {"intro": "سلام!"},
    }
    created = client.post("/api/admin/modules", json=payload)
    assert created.status_code == 200, created.text
    assert created.json()["key"] == key

    # ماژول تازه باید در فهرست کاربران دیده شود
    assert key in {m["key"] for m in client.get("/api/modules").json()}

    # اجرا
    run = client.post(f"/api/modules/{key}/run", json={"inputs": {"full_name": "رضا"}})
    assert run.status_code == 200 and "سلام!" in run.json()["text"]

    # ویرایش
    upd = client.patch(f"/api/admin/modules/{key}", json={"title": "عنوان تازه", "enabled": False})
    assert upd.status_code == 200 and upd.json()["title"] == "عنوان تازه"
    assert client.get(f"/api/modules/{key}").status_code == 404  # خاموش شد
    client.patch(f"/api/admin/modules/{key}", json={"enabled": True})

    # حذف
    assert client.delete(f"/api/admin/modules/{key}").status_code == 200
    assert client.get(f"/api/modules/{key}").status_code == 404


def test_admin_cannot_delete_system_module(client):
    admin_client(client)
    assert client.delete("/api/admin/modules/abjad").status_code == 400


def test_admin_preview_and_validate(client):
    admin_client(client)
    client.post("/api/auth/logout")
    make_user(client, admin=True)
    prev = client.post("/api/modules/abjad/preview")
    assert prev.status_code == 200 and prev.json()["text"]

    ok = client.post("/api/modules/validate-schema", json={"fields": [{"key": "okfield", "type": "text"}]})
    assert ok.json()["ok"] is True

    bad = client.post("/api/modules/validate-schema", json={"fields": [{"key": "XBad", "type": "text"}]})
    assert bad.json()["ok"] is False


def test_admin_stats_and_users(client):
    admin_client(client)
    stats = client.get("/api/admin/stats").json()
    assert stats["accounts"] >= 1
    assert stats["engines_available"] >= 8
    users = client.get("/api/admin/users").json()
    assert users["total"] >= 1


def test_guest_allowed_false_blocks_guest(client):
    admin_client(client)
    key = uniq("locked")
    client.post("/api/admin/modules", json={
        "key": key, "title": "قفل", "engine": "abjad", "guest_allowed": False,
        "fields": [{"key": "full_name", "type": "text"}],
    })
    client.post("/api/auth/logout")
    mods = client.get("/api/modules").json()
    assert key not in {m["key"] for m in mods}
    assert client.post(f"/api/modules/{key}/run", json={"inputs": {"full_name": "x"}}).status_code == 401
