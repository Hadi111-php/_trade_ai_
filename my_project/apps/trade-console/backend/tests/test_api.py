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
