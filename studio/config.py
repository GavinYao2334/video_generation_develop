"""路径常量 + 模型配置(config.toml)。

config.toml 第一次启动时从 config.example.toml 复制生成，不提交到 git。
key 只在真正调用模型时取出来用；对外(网页、日志)只说“已配置/未配置”和末尾 4 位。
"""
from __future__ import annotations

import os
import shutil
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKSPACE = ROOT / "workspace"
HOST, PORT = "127.0.0.1", 8765

CONFIG_FILE = ROOT / "config.toml"
CONFIG_EXAMPLE = ROOT / "config.example.toml"


class ConfigError(Exception):
    """config.toml 缺项或格式不对。消息里不含 key 的值。"""


def ensure_config() -> None:
    if not CONFIG_FILE.exists() and CONFIG_EXAMPLE.exists():
        shutil.copyfile(CONFIG_EXAMPLE, CONFIG_FILE)


def load_config() -> dict:
    """每次现读文件：改完 config.toml 不用重启。"""
    ensure_config()
    if not CONFIG_FILE.exists():
        return {}
    try:
        with CONFIG_FILE.open("rb") as f:
            return tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"config.toml 格式有误：{e}") from None


def model_config(role: str) -> dict:
    """取某个用途(vision / text)的完整调用参数：provider、model、base_url、api_key。"""
    cfg = load_config()
    m = cfg.get("models", {}).get(role)
    if not m or not m.get("provider") or not m.get("model"):
        raise ConfigError(f"config.toml 里没有配置 [models.{role}]")
    prov = cfg.get("providers", {}).get(m["provider"])
    if not prov or not prov.get("base_url"):
        raise ConfigError(f"config.toml 里没有配置 [providers.{m['provider']}]")
    key = prov.get("api_key") or os.environ.get(prov.get("api_key_env") or "", "")
    if not key:
        raise ConfigError(f"还没有填 {m['provider']} 的 API key（config.toml）")
    return {"role": role, "provider": m["provider"], "model": m["model"],
            "base_url": prov["base_url"], "api_key": key}


def mask_key(key: str | None) -> str:
    if not key:
        return "未配置"
    return f"已配置（…{key[-4:]}）" if len(key) >= 12 else "已配置"


def llm_status() -> dict:
    """给网页看的配置概况：每个用途用哪家、哪个模型、key 填没填。绝不返回 key 本身。"""
    try:
        cfg = load_config()
    except ConfigError as e:
        return {"error": str(e), "models": {}}
    provs = cfg.get("providers", {})
    out = {}
    for role, m in cfg.get("models", {}).items():
        prov = provs.get(m.get("provider"), {})
        key = prov.get("api_key") or os.environ.get(prov.get("api_key_env") or "", "")
        out[role] = {"provider": m.get("provider"), "model": m.get("model"), "key": mask_key(key)}
    return {"error": None, "models": out}
