"""پیکربندی نسخه‌دار سه‌مغزی (Phase 1).

- فقط سه مغز مجاز است: brain1 (Bybit)، brain2 (Bitunix)، brain3 (رابطهٔ Bitunix).
- هر مغز تنها روی یک کیف پول خودش؛ brain3 کیف پول ندارد.
- فقط صرافی‌های bybit و bitunix و فقط بازار futures.
- Live با فلگ فعال نمی‌شود؛ `live.enabled` باید false باشد.
- کلیدهای ناشناخته رد می‌شوند (خطای تایپی بی‌صدا نمی‌ماند).
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

CONFIG_VERSION = 1
DEFAULT_CONFIG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config", "three_brain.json")
CONFIG_ENV = "SCALPLAB_CONFIG"

ALLOWED_BRAIN_IDS = ("brain1", "brain2", "brain3")
BRAIN_EXCHANGE = {"brain1": "bybit", "brain2": "bitunix"}
TARGET_EXCHANGE_BRAIN3 = "bitunix"
ALLOWED_EXCHANGES = ("bybit", "bitunix")
ALLOWED_MARKET_TYPES = ("futures",)
ALLOWED_MARGIN_MODES = ("isolated", "cross")
ALLOWED_MODES = ("PAPER",)  # LIVE در فاز ۶ و فقط با تیکت


class ConfigError(ValueError):
    """پیکربندی نامعتبر؛ پیام شامل مسیر کلید است."""


@dataclass
class WalletConfig:
    wallet_id: str
    name: str
    exchange: str
    initial_balance: float
    quote_currency: str
    leverage: float
    margin_mode: str
    max_risk_per_trade_pct: float
    max_daily_loss_pct: float
    max_open_positions: int
    fee_bps_per_side: float
    fee_source: str
    funding_rate_per_8h_pct: float
    slippage_pct_per_side: float


@dataclass
class BrainConfig:
    brain_id: str
    role: str
    market_type: str
    enabled: bool
    exchange: Optional[str] = None
    target_exchange: Optional[str] = None
    symbols: List[str] = field(default_factory=list)
    timeframes: List[str] = field(default_factory=list)
    inputs: List[str] = field(default_factory=list)
    wallet_id: Optional[str] = None


@dataclass
class ThreeBrainConfig:
    config_version: int
    mode: str
    live_enabled: bool
    allowed_exchanges: List[str]
    allowed_market_types: List[str]
    allow_unverified_datasets: bool
    brains: List[BrainConfig]
    wallets: List[WalletConfig]

    def brain(self, brain_id: str) -> BrainConfig:
        for b in self.brains:
            if b.brain_id == brain_id:
                return b
        raise ConfigError(f"مغز {brain_id!r} در پیکربندی نیست")

    def wallet(self, wallet_id: str) -> WalletConfig:
        for w in self.wallets:
            if w.wallet_id == wallet_id:
                return w
        raise ConfigError(f"کیف پول {wallet_id!r} در پیکربندی نیست")


# ---------- helpers ----------

def _take(d: Dict[str, Any], key: str, path: str, typ, required: bool = True, default=None):
    if key not in d:
        if required:
            raise ConfigError(f"{path}.{key}: کلید الزامی نیست")
        return default
    val = d[key]
    if typ is float:
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise ConfigError(f"{path}.{key}: باید عدد باشد")
        return float(val)
    if typ is int:
        if isinstance(val, bool) or not isinstance(val, int):
            raise ConfigError(f"{path}.{key}: باید عدد صحیح باشد")
        return val
    if typ is bool:
        if not isinstance(val, bool):
            raise ConfigError(f"{path}.{key}: باید true/false باشد")
        return val
    if typ is str:
        if not isinstance(val, str) or not val.strip():
            raise ConfigError(f"{path}.{key}: باید رشتهٔ غیرخالی باشد")
        return val
    if typ is list:
        if not isinstance(val, list):
            raise ConfigError(f"{path}.{key}: باید لیست باشد")
        return val
    if typ is dict:
        if not isinstance(val, dict):
            raise ConfigError(f"{path}.{key}: باید شیء باشد")
        return val
    raise AssertionError("unsupported type")


def _check_keys(d: Dict[str, Any], allowed: set, path: str) -> None:
    unknown = set(d) - allowed
    if unknown:
        raise ConfigError(f"{path}: کلید(های) ناشناخته {sorted(unknown)}")


# ---------- parsing ----------

_TOP_KEYS = {"config_version", "mode", "live", "data", "brains", "wallets"}


def _parse_wallet(d: Dict[str, Any], idx: int) -> WalletConfig:
    p = f"wallets[{idx}]"
    if not isinstance(d, dict):
        raise ConfigError(f"{p}: باید شیء باشد")
    _check_keys(d, {
        "wallet_id", "name", "exchange", "initial_balance", "quote_currency", "leverage",
        "margin_mode", "max_risk_per_trade_pct", "max_daily_loss_pct", "max_open_positions",
        "fee_bps_per_side", "fee_source", "funding_rate_per_8h_pct", "slippage_pct_per_side",
    }, p)
    w = WalletConfig(
        wallet_id=_take(d, "wallet_id", p, str),
        name=_take(d, "name", p, str),
        exchange=_take(d, "exchange", p, str),
        initial_balance=_take(d, "initial_balance", p, float),
        quote_currency=_take(d, "quote_currency", p, str),
        leverage=_take(d, "leverage", p, float),
        margin_mode=_take(d, "margin_mode", p, str),
        max_risk_per_trade_pct=_take(d, "max_risk_per_trade_pct", p, float),
        max_daily_loss_pct=_take(d, "max_daily_loss_pct", p, float),
        max_open_positions=_take(d, "max_open_positions", p, int),
        fee_bps_per_side=_take(d, "fee_bps_per_side", p, float),
        fee_source=_take(d, "fee_source", p, str),
        funding_rate_per_8h_pct=_take(d, "funding_rate_per_8h_pct", p, float),
        slippage_pct_per_side=_take(d, "slippage_pct_per_side", p, float),
    )
    if w.exchange not in ALLOWED_EXCHANGES:
        raise ConfigError(f"{p}.exchange: {w.exchange!r} مجاز نیست (مجاز: {ALLOWED_EXCHANGES})")
    if w.initial_balance <= 0:
        raise ConfigError(f"{p}.initial_balance: باید > 0 باشد")
    if not (0 < w.leverage <= 125):
        raise ConfigError(f"{p}.leverage: باید بین 0 و 125 باشد")
    if w.margin_mode not in ALLOWED_MARGIN_MODES:
        raise ConfigError(f"{p}.margin_mode: باید isolated یا cross باشد")
    if not (0 < w.max_risk_per_trade_pct <= 100):
        raise ConfigError(f"{p}.max_risk_per_trade_pct: باید در (0, 100] باشد")
    if not (0 < w.max_daily_loss_pct <= 100):
        raise ConfigError(f"{p}.max_daily_loss_pct: باید در (0, 100] باشد")
    if w.max_open_positions < 1:
        raise ConfigError(f"{p}.max_open_positions: باید >= 1 باشد")
    for k in ("fee_bps_per_side", "funding_rate_per_8h_pct", "slippage_pct_per_side"):
        if getattr(w, k) < 0:
            raise ConfigError(f"{p}.{k}: نمی‌تواند منفی باشد")
    return w


def _parse_brain(d: Dict[str, Any], idx: int) -> BrainConfig:
    p = f"brains[{idx}]"
    if not isinstance(d, dict):
        raise ConfigError(f"{p}: باید شیء باشد")
    _check_keys(d, {
        "brain_id", "role", "exchange", "target_exchange", "market_type", "symbols",
        "timeframes", "inputs", "wallet_id", "enabled",
    }, p)
    b = BrainConfig(
        brain_id=_take(d, "brain_id", p, str),
        role=_take(d, "role", p, str),
        market_type=_take(d, "market_type", p, str),
        enabled=_take(d, "enabled", p, bool),
        exchange=_take(d, "exchange", p, str, required=False),
        target_exchange=_take(d, "target_exchange", p, str, required=False),
        symbols=list(_take(d, "symbols", p, list, required=False, default=[])),
        timeframes=list(_take(d, "timeframes", p, list, required=False, default=[])),
        inputs=list(_take(d, "inputs", p, list, required=False, default=[])),
        wallet_id=d.get("wallet_id"),
    )
    return b


def parse_config(raw: Dict[str, Any]) -> ThreeBrainConfig:
    if not isinstance(raw, dict):
        raise ConfigError("ریشهٔ پیکربندی باید شیء باشد")
    _check_keys(raw, _TOP_KEYS, "root")
    version = _take(raw, "config_version", "root", int)
    if version != CONFIG_VERSION:
        raise ConfigError(f"config_version={version} پشتیبانی نمی‌شود (نسخهٔ {CONFIG_VERSION})")
    mode = _take(raw, "mode", "root", str)
    if mode not in ALLOWED_MODES:
        raise ConfigError(f"mode={mode!r} مجاز نیست؛ LIVE فقط با تیکت مجوز فعال می‌شود")

    live = _take(raw, "live", "root", dict)
    _check_keys(live, {"enabled", "note"}, "live")
    if _take(live, "enabled", "live", bool):
        raise ConfigError(
            "live.enabled=true پذیرفته نیست: فعال‌سازی Live فقط با تیکت مجوز ثبت‌شده است")

    data = _take(raw, "data", "root", dict)
    _check_keys(data, {"allowed_exchanges", "allowed_market_types", "allow_unverified_datasets"}, "data")
    allowed_ex = _take(data, "allowed_exchanges", "data", list)
    allowed_mt = _take(data, "allowed_market_types", "data", list)
    for e in allowed_ex:
        if e not in ALLOWED_EXCHANGES:
            raise ConfigError(f"data.allowed_exchanges: {e!r} مجاز نیست")
    for m in allowed_mt:
        if m not in ALLOWED_MARKET_TYPES:
            raise ConfigError(f"data.allowed_market_types: {m!r} مجاز نیست (فقط futures)")
    if set(allowed_ex) != set(ALLOWED_EXCHANGES):
        raise ConfigError("data.allowed_exchanges باید دقیقاً bybit و bitunix باشد")

    brains_raw = _take(raw, "brains", "root", list)
    wallets_raw = _take(raw, "wallets", "root", list)
    brains = [_parse_brain(b, i) for i, b in enumerate(brains_raw)]
    wallets = [_parse_wallet(w, i) for i, w in enumerate(wallets_raw)]

    cfg = ThreeBrainConfig(
        config_version=version,
        mode=mode,
        live_enabled=False,
        allowed_exchanges=list(allowed_ex),
        allowed_market_types=list(allowed_mt),
        allow_unverified_datasets=_take(data, "allow_unverified_datasets", "data", bool),
        brains=brains,
        wallets=wallets,
    )
    validate(cfg)
    return cfg


def validate(cfg: ThreeBrainConfig) -> None:
    """قواعد سخت‌گیرانهٔ معماری. هر تخلف ConfigError می‌دهد."""
    ids = [b.brain_id for b in cfg.brains]
    if sorted(ids) != sorted(ALLOWED_BRAIN_IDS):
        raise ConfigError(
            f"باید دقیقاً سه مغز {ALLOWED_BRAIN_IDS} باشد؛ پیکربندی شده: {ids}")
    if len(set(ids)) != len(ids):
        raise ConfigError("brain_id تکراری است")

    wids = [w.wallet_id for w in cfg.wallets]
    if len(set(wids)) != len(wids):
        raise ConfigError("wallet_id تکراری است")

    for b in cfg.brains:
        p = f"brain[{b.brain_id}]"
        if b.market_type not in cfg.allowed_market_types:
            raise ConfigError(f"{p}.market_type={b.market_type!r} مجاز نیست (فقط futures)")
        if b.brain_id in BRAIN_EXCHANGE:
            if b.exchange != BRAIN_EXCHANGE[b.brain_id]:
                raise ConfigError(
                    f"{p}.exchange باید {BRAIN_EXCHANGE[b.brain_id]!r} باشد")
            if not b.symbols or not b.timeframes:
                raise ConfigError(f"{p}: symbols و timeframes نمی‌تواند خالی باشد")
            if b.wallet_id is None:
                raise ConfigError(f"{p}: wallet_id الزامی است")
            w = cfg.wallet(b.wallet_id)  # ConfigError اگر نباشد
            if w.exchange != b.exchange:
                raise ConfigError(
                    f"{p}: کیف پول {w.wallet_id!r} مربوط به صرافی {w.exchange!r} است")
            owners = [x.brain_id for x in cfg.brains if x.wallet_id == b.wallet_id]
            if owners != [b.brain_id]:
                raise ConfigError(f"کیف پول {b.wallet_id!r} باید فقط متعلق به {b.brain_id} باشد")
        else:  # brain3
            if b.target_exchange != TARGET_EXCHANGE_BRAIN3:
                raise ConfigError(f"{p}.target_exchange باید {TARGET_EXCHANGE_BRAIN3!r} باشد")
            if sorted(b.inputs) != ["brain1", "brain2"]:
                raise ConfigError(f"{p}.inputs باید دقیقاً brain1 و brain2 باشد")
            if b.wallet_id is not None:
                raise ConfigError(f"{p}: brain3 نباید کیف پول داشته باشد (فقط مشاور است)")

    used = {b.wallet_id for b in cfg.brains if b.wallet_id}
    unused = set(wids) - used
    if unused:
        raise ConfigError(f"کیف پول(های) بدون مغز: {sorted(unused)}")


def load_config(path: Optional[str] = None) -> ThreeBrainConfig:
    path = path or os.environ.get(CONFIG_ENV) or DEFAULT_CONFIG_PATH
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError as e:
        raise ConfigError(f"فایل پیکربندی پیدا نشد: {path}") from e
    except json.JSONDecodeError as e:
        raise ConfigError(f"JSON نامعتبر در {path}: {e}") from e
    return parse_config(raw)
