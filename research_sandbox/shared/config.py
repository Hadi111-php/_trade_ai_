"""بارگذاری و اعتبارسنجی پیکربندی research_sandbox.

قواعد سخت (fail-closed):
- فقط صرافی‌های bybit (auxiliary) و bitunix (target)، هر دو فیوچرز.
- هیچ منبع داده‌ی دیگر (Binance، CoinGecko، OKX، Hyperliquid) و هیچ داده‌ی ساختگی مجاز نیست.
- معامله‌ی زنده (live) همیشه غیرفعال است؛ فعال‌سازی در این فاز پذیرفته نمی‌شود.
- SOL تا وجود تاریخچه‌ی تأییدشده‌ی Bitunix غیرفعال می‌ماند.
- اهرم، مارجین و ریسک فقط از همین فایل خوانده می‌شوند.
"""
from __future__ import annotations

import json
import os
from typing import Any, Dict

ALLOWED_EXCHANGES = frozenset({"bybit", "bitunix"})
FORBIDDEN_TOKENS = ("binance", "coingecko", "okx", "hyperliquid", "synthetic", "fake", "random_data")
DEFAULT_CONFIG_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                   "configs", "research.json")


class ConfigError(ValueError):
    """پیکربندی نامعتبر؛ همیشه با پیام فارسی/انگلیسی روشن."""


def _scan_forbidden(node: Any, path: str = "") -> None:
    if isinstance(node, dict):
        for k, v in node.items():
            _scan_forbidden(k, f"{path}.{k}" if path else str(k))
            _scan_forbidden(v, f"{path}.{k}" if path else str(k))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            _scan_forbidden(v, f"{path}[{i}]")
    elif isinstance(node, str):
        low = node.lower()
        for tok in FORBIDDEN_TOKENS:
            # allowed_margin_modes / forbidden lists are not string values; only scan values/keys
            if tok in low and not path.endswith("allowed_margin_modes"):
                raise ConfigError(f"منبع/حالت ممنوع «{tok}» در {path}")


def validate(cfg: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(cfg, dict):
        raise ConfigError("ریشهٔ پیکربندی باید object باشد")
    _scan_forbidden(cfg)

    if cfg.get("schema_version") != 1:
        raise ConfigError("schema_version باید 1 باشد")

    live = cfg.get("live_trading", {})
    if live.get("enabled") is not False:
        raise ConfigError("live_trading.enabled باید false باشد (معامله‌ی زنده در این فاز غیرفعال است)")

    exchanges = cfg.get("exchanges", {})
    if set(exchanges) != ALLOWED_EXCHANGES:
        raise ConfigError(f"صرافی‌ها باید دقیقاً {sorted(ALLOWED_EXCHANGES)} باشند؛ دریافت شد: {sorted(exchanges)}")
    roles = {name: ex.get("role") for name, ex in exchanges.items()}
    if roles != {"bybit": "auxiliary", "bitunix": "target"}:
        raise ConfigError("نقش‌ها باید bybit=auxiliary و bitunix=target باشند")
    for name, ex in exchanges.items():
        if ex.get("market") != "futures":
            raise ConfigError(f"{name}: فقط فیوچرز مجاز است (market=futures)")
        if not str(ex.get("base_url", "")).startswith("https://"):
            raise ConfigError(f"{name}: base_url باید https باشد")
        if int(ex.get("kline_limit", 0)) <= 0:
            raise ConfigError(f"{name}: kline_limit باید مثبت باشد")

    projects = cfg.get("projects", {})
    for pname, p in projects.items():
        if p.get("target") != "bitunix" or p.get("auxiliary") not in ALLOWED_EXCHANGES - {"bitunix"}:
            raise ConfigError(f"پروژهٔ {pname}: هدف باید bitunix و کمکی bybit باشد")

    assets = cfg.get("assets", {})
    for sym, a in assets.items():
        if sym == "SOLUSDT" and a.get("enabled") and not a.get("bitunix_history_verified"):
            raise ConfigError("SOLUSDT تا تأیید تاریخچه‌ی واقعی Bitunix نباید فعال باشد")
    if not any(a.get("enabled") for a in assets.values()):
        raise ConfigError("حداقل یک دارایی باید فعال باشد")

    tfs = cfg.get("timeframes", {})
    for name, tf in tfs.items():
        if tf.get("enabled") and tf.get("minutes") != _tf_minutes(name):
            raise ConfigError(f"timeframe {name}: minutes نامعتبر")

    win = cfg.get("window", {})
    if not (win.get("start") and win.get("end")) or win["start"] >= win["end"]:
        raise ConfigError("window.start باید قبل از window.end باشد (فرمت ISO UTC)")

    w = cfg.get("wallet", {})
    if w.get("base_currency") != "USDT":
        raise ConfigError("base_currency باید USDT باشد")
    if float(w.get("initial_equity", 0)) <= 0:
        raise ConfigError("initial_equity باید مثبت باشد")
    lev = float(w.get("leverage", 0))
    if not (0 < lev <= float(w.get("max_allowed_leverage", 0))):
        raise ConfigError("leverage باید بین 0 و max_allowed_leverage باشد")
    if w.get("margin_mode") not in w.get("allowed_margin_modes", []):
        raise ConfigError("margin_mode باید از allowed_margin_modes باشد")
    if not (0 < float(w.get("max_risk_per_trade_pct", 0)) <= 100):
        raise ConfigError("max_risk_per_trade_pct نامعتبر")
    if not (0 < float(w.get("max_daily_loss_pct", 0)) <= 100):
        raise ConfigError("max_daily_loss_pct نامعتبر")

    lr = cfg.get("learning", {})
    split = lr.get("split", {})
    if abs(sum(split.values()) - 1.0) > 1e-9:
        raise ConfigError("مجموع نسبت‌های train/validation/test باید 1 باشد")
    if int(lr.get("folds", 0)) < 2:
        raise ConfigError("folds باید حداقل 2 باشد")
    if lr.get("calibration") not in ("platt", "isotonic"):
        raise ConfigError("calibration باید platt یا isotonic باشد")
    if not (0 < float(lr.get("error_corr_max", 0)) <= 1):
        raise ConfigError("error_corr_max باید در (0,1] باشد")
    return cfg


def _tf_minutes(name: str) -> int:
    unit = name[-1]
    value = int(name[:-1])
    return value * {"m": 1, "h": 60, "d": 1440}[unit]


def load(path: str = DEFAULT_CONFIG_PATH) -> Dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return validate(json.load(f))
