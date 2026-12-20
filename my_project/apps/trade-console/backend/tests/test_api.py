import os
import shutil
import sys

import pytest
from fastapi.testclient import TestClient

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from app import config_store  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)


@pytest.fixture(autouse=True)
def _restore_settings(tmp_path):
    backup = tmp_path / "settings.bak"
    shutil.copy(config_store.SETTINGS_PATH, backup)
    yield
    shutil.copy(backup, config_store.SETTINGS_PATH)


def test_live_disabled_by_default_and_banner():
    d = client.get("/api/dashboard").json()
    assert d["live_status"] == "LIVE DISABLED"
    assert d["paper_status"] == "PAPER ACTIVE"
    assert d["kill_switch"] is True


def test_live_cannot_be_enabled_via_settings():
    r = client.put("/api/settings", json={"live": {"enabled": True}})
    assert r.status_code == 403
    assert client.get("/api/settings").json()["live"]["enabled"] is False


def test_kill_switch_cannot_be_turned_off():
    r = client.put("/api/settings", json={"live": {"kill_switch": False}})
    assert r.status_code == 403


def test_wallet_limits_enforced():
    s = client.get("/api/settings").json()
    bad = {"wallets": {**s["wallets"], "brain2_bitunix": {**s["wallets"]["brain2_bitunix"], "leverage": 50}}}
    r = client.put("/api/settings", json=bad)
    assert r.status_code == 400


def test_only_two_wallets():
    s = client.get("/api/settings").json()
    w = dict(s["wallets"])
    w["brain3"] = w["brain2_bitunix"]
    r = client.put("/api/settings", json={"wallets": w})
    assert r.status_code == 400


def test_valid_setting_persisted():
    s = client.get("/api/settings").json()
    s["theme"] = "ivory"
    r = client.put("/api/settings", json={"theme": "ivory"})
    assert r.status_code == 200
    assert client.get("/api/settings").json()["theme"] == "ivory"


def test_candles_real_provenance_and_shape():
    r = client.get("/api/candles", params={"exchange": "bitunix", "symbol": "BTCUSDT", "interval": "1h", "limit": 50})
    assert r.status_code == 200
    d = r.json()
    assert d["count"] == 50
    assert d["provenance"] == "UNVERIFIED"
    c = d["candles"][-1]
    assert c["high"] >= max(c["open"], c["close"]) and c["low"] <= min(c["open"], c["close"])
    times = [x["time"] for x in d["candles"]]
    assert times == sorted(times) and len(set(times)) == len(times)


def test_rejects_unknown_symbol_and_exchange():
    assert client.get("/api/candles", params={"exchange": "binance", "symbol": "BTCUSDT"}).status_code == 400
    assert client.get("/api/candles", params={"exchange": "bybit", "symbol": "SOLUSDT"}).status_code == 400
    assert client.get("/api/candles", params={"exchange": "bybit", "symbol": "BTCUSDT", "interval": "1m"}).status_code == 400


def test_paper_trades_marked_virtual():
    d = client.get("/api/paper-trades/brain2_bitunix").json()
    assert d["virtual"] is True and d["live_trading"] is False
    assert len(d["trades"]) == 77
    assert all(t["side"] in ("LONG", "SHORT") for t in d["trades"])


def test_paper_trades_unknown_brain():
    assert client.get("/api/paper-trades/brain3").status_code == 400


def test_checkpoints_are_json_paper_only():
    cps = client.get("/api/brains").json()["checkpoints"]
    assert len(cps) == 2
    assert all(c["status"] == "PAPER_ONLY" and c["live_trading"] is False and c["format"] == "json" for c in cps)


def test_datasets_list_has_provenance():
    ds = client.get("/api/datasets").json()["datasets"]
    assert ds and all(d["provenance"] for d in ds)


# ---------- معامله‌ی دستی / ترید واقعی ----------
import json as _json  # noqa: E402
from app import audit as _audit, orders as _orders  # noqa: E402
from app.live import bitunix_adapter as _bx, gate as _gate  # noqa: E402

_GOOD = {"brain": "brain2_bitunix", "symbol": "BTCUSDT", "side": "BUY", "order_type": "LIMIT", "qty": 0.01,
         "price": 60000.0, "sl": 59000.0, "tp": 62000.0, "leverage": 5, "margin_mode": "isolated", "effect": "GTC"}


@pytest.fixture()
def isolated_logs(tmp_path, monkeypatch):
    """ممیزی و سفارش‌ها را به پوشهٔ موقت می‌برد تا فایل‌های واقعی لاگ آلوده نشوند."""
    monkeypatch.setattr(_audit, "LOG_DIR", str(tmp_path))
    monkeypatch.setattr(_audit, "AUDIT_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setattr(_orders, "ORDERS_PATH", str(tmp_path / "orders.jsonl"))
    monkeypatch.setattr(_gate, "TICKET_DIR", str(tmp_path / "tickets"))
    monkeypatch.delenv("BITUNIX_API_KEY", raising=False)
    monkeypatch.delenv("BITUNIX_API_SECRET", raising=False)
    return tmp_path


def test_live_status_blocked_by_default(isolated_logs):
    st = client.get("/api/live/status").json()
    assert st["allowed"] is False and st["live_trading"] is False
    assert any("live.enabled" in r for r in st["reasons"])


def test_live_order_rejected_without_gate(isolated_logs):
    r = client.post("/api/orders/live", json={**_GOOD, "confirm": "SEND LIVE ORDER"})
    assert r.status_code == 403
    ev = _audit.read(10)
    assert ev and ev[-1]["body"]["event"] == "LIVE_ORDER_REJECTED"


def test_live_order_needs_explicit_confirm(isolated_logs):
    r = client.post("/api/orders/live", json=_GOOD)
    assert r.status_code == 403 and "تأیید" in r.json()["detail"]


def test_ticket_must_be_valid(isolated_logs, tmp_path):
    tdir = tmp_path / "tickets"
    tdir.mkdir()
    body = {"ticket_id": "T1", "scope": "live_trading", "approver": "owner",
            "valid_until": "2000-01-01T00:00:00Z"}
    raw = _json.dumps(body, sort_keys=True, ensure_ascii=False)
    import hashlib
    body["sha256"] = hashlib.sha256(raw.encode()).hexdigest()
    (tdir / "T1.json").write_text(_json.dumps(body), encoding="utf-8")
    ok, msg = _gate._ticket_ok("T1")
    assert ok is False and "منقضی" in msg


def test_ticket_hash_mismatch_rejected(isolated_logs, tmp_path):
    tdir = tmp_path / "tickets"
    tdir.mkdir()
    body = {"ticket_id": "T2", "scope": "live_trading", "approver": "owner", "valid_until": "2999-01-01T00:00:00Z",
            "sha256": "0" * 64}
    (tdir / "T2.json").write_text(_json.dumps(body), encoding="utf-8")
    ok, msg = _gate._ticket_ok("T2")
    assert ok is False and "hash" in msg


def test_bitunix_signature_formula_and_compact_body():
    body = _bx.build_place_order({"symbol": "BTCUSDT", "side": "BUY", "order_type": "LIMIT", "qty": 0.01,
                                  "price": 60000, "sl": 59000, "tp": 62000, "effect": "GTC"})
    s = _bx.json.dumps(body, separators=(",", ":"))
    assert " " not in s and body["tradeSide"] == "OPEN" and body["price"] == "60000"
    h = _bx.sign_request(s, "", "KEY", "SECRET", nonce="n1", timestamp_ms=1700000000000)
    digest = _bx.sha256_hex("n1" + "1700000000000" + "KEY" + "" + s)
    assert h["sign"] == _bx.sha256_hex(digest + "SECRET")


def test_prepare_does_not_leak_keys(isolated_logs, monkeypatch):
    monkeypatch.setenv("BITUNIX_API_KEY", "SUPERSECRETKEY")
    monkeypatch.setenv("BITUNIX_API_SECRET", "SUPERSECRETSECRET")
    p = _bx.prepare({"symbol": "BTCUSDT", "side": "BUY", "order_type": "MARKET", "qty": 0.01,
                     "price": 60000, "sl": 59000, "tp": 62000})
    dumped = _json.dumps(p)
    assert "SUPERSECRET" not in dumped and "sign" not in p["headers_keys"]


def test_preview_enforces_risk_and_side(isolated_logs):
    bad = {**_GOOD, "qty": 1.0}  # ریسک بسیار بالاتر از ۱٪
    r = client.post("/api/orders/preview", json=bad).json()
    assert r["ok"] is False and any("ریسک" in e for e in r["errors"])
    wrong_side = {**_GOOD, "sl": 61000}
    r = client.post("/api/orders/preview", json=wrong_side).json()
    assert r["ok"] is False


def test_preview_requires_sl_tp(isolated_logs):
    r = client.post("/api/orders/preview", json={**_GOOD, "sl": None, "tp": None}).json()
    assert r["ok"] is False and len(r["errors"]) >= 2


def test_brain1_bybit_not_allowed_for_manual_orders(isolated_logs):
    r = client.post("/api/orders/preview", json={**_GOOD, "brain": "brain1_bybit"})
    assert r.status_code == 400


def test_paper_order_recorded_and_audited(isolated_logs):
    r = client.post("/api/orders/paper", json=_GOOD)
    assert r.status_code == 200
    d = r.json()
    assert d["mode"] == "PAPER" and d["virtual"] is True and d["status"] == "PAPER_RECORDED"
    assert client.get("/api/orders/paper").json()["orders"][0]["virtual"] is True
    assert _audit.verify()["ok"] is True


def test_audit_chain_detects_tampering(isolated_logs):
    client.post("/api/orders/paper", json=_GOOD)
    client.post("/api/orders/paper", json=_GOOD)
    assert _audit.verify()["ok"] is True
    p = _audit.AUDIT_PATH
    lines = open(p, encoding="utf-8").read().splitlines()
    assert '"qty": 0.01' in lines[0], "فرض تست: مقدار در خط اول باشد"
    lines[0] = lines[0].replace('"qty": 0.01', '"qty": 9.99')  # دست‌کاری یک فیلد
    open(p, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    assert _audit.verify()["ok"] is False


def test_kill_switch_cannot_be_disabled_by_api(isolated_logs):
    assert client.post("/api/kill-switch").json()["kill_switch"] is True
    r = client.put("/api/settings", json={"live": {"kill_switch": False}})
    assert r.status_code == 403
