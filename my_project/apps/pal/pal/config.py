"""PAL configuration loader.

Fail-closed: any invalid setting raises ConfigError. Paths are never hardcoded in
code; they come from config/pal.json (``~`` is expanded, relative paths are
resolved against the PAL app root). Secrets, live execution and synthetic data
are rejected.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

APP_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = APP_ROOT / "config" / "pal.json"
SCHEMA = "pal_config_v1"
ALLOWED_SOURCES = ("hyperliquid", "bitunix", "bybit")
REQUIRED_PATHS = (
    "raw_market_db", "brains_db", "replay_price_db", "rebuild_status", "database",
    "logs", "events", "reports", "experiments", "archive", "formula_registry",
)
SECRET_TOKENS = ("api_key", "apikey", "secret", "private_key", "passphrase", "mnemonic")


class ConfigError(ValueError):
    """Invalid PAL configuration."""


def resolve_path(raw: str) -> Path:
    p = Path(str(raw)).expanduser()
    if not p.is_absolute():
        p = APP_ROOT / p
    return p.resolve()


def _scan_secrets(node: Any, path: str, errors: list[str]) -> None:
    if isinstance(node, dict):
        for k, v in node.items():
            low = str(k).lower()
            if any(tok in low for tok in SECRET_TOKENS):
                errors.append(f"secret-like key is forbidden: {path}.{k}")
            _scan_secrets(v, f"{path}.{k}", errors)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            _scan_secrets(v, f"{path}[{i}]", errors)


def validate(cfg: Any) -> dict[str, Any]:
    if not isinstance(cfg, dict):
        raise ConfigError("config root must be a JSON object")
    errors: list[str] = []
    _scan_secrets(cfg, "", errors)

    if cfg.get("schema") != SCHEMA:
        errors.append(f"schema must be {SCHEMA!r}")
    project = cfg.get("project") or {}
    if project.get("mode") != "RESEARCH_ONLY":
        errors.append("project.mode must be RESEARCH_ONLY")
    if (cfg.get("execution") or {}).get("enabled") is not False:
        errors.append("execution.enabled must be false: PAL never executes orders")
    if cfg.get("synthetic_data_allowed", False) is not False:
        errors.append("synthetic_data_allowed must be false: only real data is accepted")
    bi = cfg.get("brain_integration") or {}
    if bi.get("read_only") is not True:
        errors.append("brain_integration.read_only must be true")

    paths = cfg.get("paths") or {}
    for key in REQUIRED_PATHS:
        if not isinstance(paths.get(key), str) or not paths.get(key).strip():
            errors.append(f"paths.{key} is required")

    sources = cfg.get("data_sources") or {}
    for name, body in sources.items():
        if name not in ALLOWED_SOURCES:
            errors.append(f"data source {name!r} is not allowed (allowed: {list(ALLOWED_SOURCES)})")
        if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
            errors.append(f"data_sources.{name}.enabled must be a boolean")
    if not any((b or {}).get("enabled") for b in sources.values()):
        errors.append("at least one data source must be enabled")

    quality = cfg.get("quality") or {}
    delay = quality.get("max_receive_delay_ms")
    if not isinstance(delay, int) or isinstance(delay, bool) or delay <= 0:
        errors.append("quality.max_receive_delay_ms must be a positive integer")

    ts = cfg.get("timestamps") or {}
    if ts.get("unit") != "auto":
        errors.append("timestamps.unit must be 'auto' (other units are not implemented)")
    if ts.get("output") != "UTC":
        errors.append("timestamps.output must be 'UTC'")

    if errors:
        raise ConfigError("; ".join(errors))
    return cfg


def load(path: str | Path | None = None) -> dict[str, Any]:
    """Load and validate config; returns a copy with ``resolved_paths`` (absolute)."""
    cfg_path = Path(path) if path else DEFAULT_CONFIG_PATH
    try:
        with open(cfg_path, encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError as exc:
        raise ConfigError(f"config file not found: {cfg_path}") from exc
    except json.JSONDecodeError as exc:
        raise ConfigError(f"config is not valid JSON: {exc}") from exc
    cfg = validate(raw)
    out = dict(cfg)
    out["resolved_paths"] = {k: str(resolve_path(v)) for k, v in cfg["paths"].items()}
    return out
