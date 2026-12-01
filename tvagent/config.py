"""Config and environment loading for the three-view agent."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "agent.json"


@dataclass(frozen=True)
class BoundCredential:
    """Private job credential, including an explicitly empty key."""
    value: str = field(repr=False)


def read_env(path: Path) -> Dict[str, str]:
    """Read the current settings file as a single snapshot."""
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        return {}
    settings = {}
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.strip():
            settings.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    return settings


def load_env(env_path: Optional[Path] = None) -> None:
    """Export .env settings for callers that explicitly request process variables."""
    for key, value in read_env(env_path or ROOT / ".env").items():
        os.environ.setdefault(key, value)


def load_config(path: Optional[Path] = None) -> Dict[str, Any]:
    cfg_path = path or CONFIG_PATH
    with cfg_path.open("r", encoding="utf-8") as f:
        config = json.load(f)
    config["_env_path"] = ROOT / ".env"
    return config


def resolve_path(value: str, base: Optional[Path] = None) -> Path:
    p = Path(os.path.expandvars(os.path.expanduser(value)))
    if not p.is_absolute():
        p = (base or ROOT) / p
    return p.resolve()


def get_api_key(provider_cfg: Dict[str, Any]) -> str:
    bound = provider_cfg.get("_credential")
    if isinstance(bound, BoundCredential):
        return bound.value
    env_name = provider_cfg.get("api_key_env")
    return os.environ.get(env_name, "") if env_name else ""


def provider_config(cfg: Dict[str, Any], name: str) -> Dict[str, Any]:
    providers = cfg.get("providers", {})
    if name not in providers:
        raise ValueError(f"unknown provider '{name}'. Available: {', '.join(providers)}")
    result = dict(providers[name])
    result.setdefault("name", name)
    if result.get("api_key_env"):
        result.setdefault("model_env", name.upper() + "_MODEL")
    env_path = cfg.get("_env_path")
    file_values = read_env(env_path) if env_path is not None else {}
    values = {**os.environ, **file_values}
    for key, env_key in (("base_url", "base_url_env"), ("model", "model_env")):
        env_name = result.get(env_key)
        if env_name and values.get(env_name):
            result[key] = values[env_name]
    credential_name = result.get("api_key_env")
    if credential_name in file_values:
        result["_credential"] = BoundCredential(file_values[credential_name])
    return result
