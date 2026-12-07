"""Path constants + model config (config.toml).

config.toml is copied from config.example.toml on first start and is not committed to git.
The key is only read when a model is actually called; outwardly (web page, logs) we only say "set / not set" and show the last 4 characters.
"""
from __future__ import annotations

import os
import shutil
import tomllib
from pathlib import Path

from .i18n import DEFAULT, AppError

ROOT = Path(__file__).resolve().parent.parent
WORKSPACE = ROOT / "workspace"
HOST, PORT = "127.0.0.1", 8765

CONFIG_FILE = ROOT / "config.toml"
CONFIG_EXAMPLE = ROOT / "config.example.toml"


class ConfigError(AppError):
    """config.toml is missing an entry or is malformed. Messages never contain the key."""


def ensure_config() -> None:
    if not CONFIG_FILE.exists() and CONFIG_EXAMPLE.exists():
        shutil.copyfile(CONFIG_EXAMPLE, CONFIG_FILE)


def load_config() -> dict:
    """Read the file every time, so edits to config.toml need no restart."""
    ensure_config()
    if not CONFIG_FILE.exists():
        return {}
    try:
        with CONFIG_FILE.open("rb") as f:
            return tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError("config.bad", detail=str(e)) from None


def _key(prov: dict) -> str:
    return prov.get("api_key") or os.environ.get(prov.get("api_key_env") or "", "")


def model_config(role: str) -> dict:
    """Full call parameters for a role (vision / text): provider, model, base_url, api_key."""
    cfg = load_config()
    m = cfg.get("models", {}).get(role)
    if not m or not m.get("provider") or not m.get("model"):
        raise ConfigError("config.noModel", role=role)
    prov = cfg.get("providers", {}).get(m["provider"])
    if not prov or not prov.get("base_url"):
        raise ConfigError("config.noProvider", provider=m["provider"])
    key = _key(prov)
    if not key:
        raise ConfigError("config.noKey", provider=m["provider"])
    return {"role": role, "provider": m["provider"], "model": m["model"],
            "base_url": prov["base_url"], "api_key": key}


def llm_status(lang: str = DEFAULT) -> dict:
    """Config overview for the web page: provider, model and whether a key is set, per role. Never returns the key.
    key_tail (last 4 characters) is only given for keys of 12+ characters; for shorter keys it would reveal too much."""
    try:
        cfg = load_config()
    except ConfigError as e:
        return {"error": e.text(lang), "models": {}}
    provs = cfg.get("providers", {})
    out = {}
    for role, m in cfg.get("models", {}).items():
        key = _key(provs.get(m.get("provider"), {}))
        out[role] = {"provider": m.get("provider"), "model": m.get("model"),
                     "key_set": bool(key), "key_tail": key[-4:] if len(key) >= 12 else None}
    return {"error": None, "models": out}
