"""تست احراز هویت: ثبت‌نام با تاریخ شمسی، ورود، رمز، حذف حساب."""

import uuid

import pytest

from app.core.auth import hash_password, verify_password


def uniq(prefix="u"):
    return f"{prefix}{uuid.uuid4().hex[:8]}"


def register(client, **over):
    payload = {
        "username": uniq(),
        "password": "secret1234",
        "first_name": "علی",
        "last_name": "رضایی",
        "mother_name": "فاطمه",
        "birth_date_jalali": "1368/11/21",
    }
    payload.update(over)
    return client.post("/api/auth/register", json=payload)


def test_password_hashing():
    h = hash_password("secret1234")
    assert h.startswith("scrypt$")
    assert "secret1234" not in h
    assert verify_password("secret1234", h) is True
    assert verify_password("wrong", h) is False
    with pytest.raises(ValueError):
        hash_password("short")


def test_register_converts_jalali_to_gregorian(client):
    r = register(client)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["birth_date"] == "1990-02-10"
    assert body["birth_jalali"] == "1368/11/21"
    assert body["birth_jalali_text"] == "21 بهمن 1368"
    assert body["weekday"] == "شنبه"
    assert body["mother_name"] == "فاطمه"


def test_register_rejects_duplicate_username(client):
    username = uniq()
    assert register(client, username=username).status_code == 200
    assert register(client, username=username).status_code == 409


def test_register_rejects_bad_jalali(client):
    assert register(client, birth_date_jalali="1368/13/45").status_code == 422


def test_register_requires_birth_date(client):
    r = client.post("/api/auth/register", json={
        "username": uniq(), "password": "secret1234", "first_name": "a",
        "last_name": "b", "mother_name": "c",
    })
    assert r.status_code == 422


def test_register_rejects_short_password(client):
    assert register(client, password="123").status_code == 422


def test_register_rejects_bad_username(client):
    assert register(client, username="1bad").status_code == 400
    assert register(client, username="ا").status_code in (400, 422)
    assert register(client, username="@bad@").status_code in (400, 422)


def test_login_logout_flow(client):
    username = uniq()
    register(client, username=username)
    client.post("/api/auth/logout")
    assert client.get("/api/auth/me").status_code == 401

    bad = client.post("/api/auth/login", json={"username": username, "password": "nope"})
    assert bad.status_code == 401

    ok = client.post("/api/auth/login", json={"username": username, "password": "secret1234"})
    assert ok.status_code == 200
    me = client.get("/api/auth/me")
    assert me.status_code == 200 and me.json()["username"] == username

    client.post("/api/auth/logout")
    assert client.get("/api/auth/me").status_code == 401


def test_session_endpoint(client):
    client.post("/api/auth/logout")
    assert client.get("/api/auth/session").json()["authenticated"] is False
    register(client)
    assert client.get("/api/auth/session").json()["authenticated"] is True


def test_update_profile_and_style(client):
    register(client)
    r = client.patch("/api/auth/me", json={
        "first_name": "سارا", "style_pref": "poetic", "birth_date_jalali": "1370/01/01",
    })
    assert r.status_code == 200
    body = r.json()
    assert body["first_name"] == "سارا"
    assert body["style_pref"] == "poetic"
    assert body["birth_jalali"] == "1370/01/01"


def test_update_profile_rejects_bad_style(client):
    register(client)
    assert client.patch("/api/auth/me", json={"style_pref": "weird"}).status_code == 400


def test_change_password(client):
    username = uniq()
    register(client, username=username, password="secret1234")
    r = client.post("/api/auth/password", json={"current_password": "secret1234", "new_password": "newsecret99"})
    assert r.status_code == 200
    # نشست تازه ساخته می‌شود، پس کاربر باید همچنان وارد باشد
    assert client.get("/api/auth/me").status_code == 200
    client.post("/api/auth/logout")
    assert client.post("/api/auth/login", json={"username": username, "password": "secret1234"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": username, "password": "newsecret99"}).status_code == 200


def test_change_password_wrong_current(client):
    register(client)
    r = client.post("/api/auth/password", json={"current_password": "wrong", "new_password": "newsecret99"})
    assert r.status_code == 400


def test_delete_account_removes_everything(client):
    username = uniq()
    register(client, username=username)
    client.post("/api/modules/abjad/run", json={"inputs": {"full_name": "علی"}})
    assert client.get("/api/dashboard/reports").json()["total"] >= 1

    assert client.delete("/api/auth/me").status_code == 200
    assert client.get("/api/auth/me").status_code == 401

    # همان نام کاربری باید دوباره قابل ثبت باشد
    assert register(client, username=username).status_code == 200


def test_me_requires_login(client):
    client.post("/api/auth/logout")
    assert client.get("/api/auth/me").status_code == 401
    assert client.patch("/api/auth/me", json={"first_name": "x"}).status_code == 401
