"""تنظیمات پارامتریک کنسول. منبع: config/settings.json (نه کد).

قواعد:
- live.enabled همیشه false است؛ از API قابل تغییر نیست. فعال‌سازی فقط با تیکت مجوز ثبت‌شده
  (در این نسخه پیاده‌سازی نشده، پس رد می‌شود).
- kill_switch فقط می‌تواند true شود (توقف)، نه false، از طریق API.
- پارامترهای کیف‌پول در بازه‌ی امن اعتبارسنجی می‌شوند.
"""
from __future__ import annotations

import json
import os
import threading
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # apps/trade-console
SETTINGS_PATH = os.path.join(ROOT, "config", "settings.json")
_lock = threading.Lock()


class WalletSettings(BaseModel):
    exchange: Literal["bybit", "bitunix"]
    role: Literal["auxiliary", "target"]
    initial_equity: float = Field(gt=0, le=1_000_000)
    base_currency: Literal["USDT"] = "USDT"
    leverage: float = Field(gt=0, le=5)  # سقف امن ۵x مطابق سند فاز ۰
    margin_mode: Literal["isolated", "cross"] = "isolated"
    max_risk_pct: float = Field(gt=0, le=2)
    max_daily_loss_pct: float = Field(gt=0, le=5)


class DataSettings(BaseModel):
    research_root: str
    chart_max_candles: int = Field(gt=0, le=20000)


class LiveSettings(BaseModel):
    enabled: Literal[False] = False
    kill_switch: bool = True
    authorization_ticket: str | None = None


class Settings(BaseModel):
    schema_: Literal["trade_console_settings_v1"] = Field(default="trade_console_settings_v1", alias="schema")
    theme: Literal["dark", "ivory", "gray"] = "dark"
    wallets: dict[str, WalletSettings]
    data: DataSettings
    live: LiveSettings

    model_config = {"populate_by_name": True}

    @field_validator("wallets")
    @classmethod
    def _two_brains(cls, v: dict[str, WalletSettings]) -> dict[str, WalletSettings]:
        if set(v) != {"brain1_bybit", "brain2_bitunix"}:
            raise ValueError("فقط دو کیف‌پول مستقل مجاز است: brain1_bybit و brain2_bitunix")
        return v


def load() -> dict:
    with _lock, open(SETTINGS_PATH, encoding="utf-8") as f:
        raw = json.load(f)
    return Settings.model_validate(raw).model_dump(by_alias=True)


def update(patch: dict) -> dict:
    """به‌روزرسانی جزئی؛ بخش live فقط می‌تواند kill_switch را true کند."""
    current = load()
    if "live" in patch:
        lp = patch["live"]
        if lp.get("enabled") not in (None, False):
            raise PermissionError("live trading غیرفعال است؛ فعال‌سازی نیاز به تیکت مجوز ثبت‌شده دارد")
        if lp.get("kill_switch") is False:
            raise PermissionError("kill switch فقط از مسیر امن قابل خاموش شدن است")
        if lp.get("authorization_ticket") not in (None, current["live"]["authorization_ticket"]):
            raise PermissionError("تیکت مجوز فقط از مسیر ثبت تیکت قابل تغییر است")
        current["live"]["kill_switch"] = True
        patch = {k: v for k, v in patch.items() if k != "live"}
    merged = {**current, **patch}
    if "live" not in merged:
        merged["live"] = current["live"]
    try:
        clean = Settings.model_validate(merged).model_dump(by_alias=True)
    except ValidationError as e:
        raise ValueError(str(e)) from e
    clean["live"]["enabled"] = False
    tmp = SETTINGS_PATH + ".tmp"
    with _lock:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(clean, f, ensure_ascii=False, indent=2)
        os.replace(tmp, SETTINGS_PATH)
    return clean
