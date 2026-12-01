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


def load_env(env_path: Optional[Path] = None) -> None:
    """Load a simple KEY=VALUE .env file without overriding real environment vars."""
    path = env_path or (ROOT / ".env")
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def load_config(path: Optional[Path] = None) -> Dict[str, Any]:
    load_env()
    cfg_path = path or CONFIG_PATH
    with cfg_path.open("r", encoding="utf-8") as f:
        return json.load(f)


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
    # Allow environment overrides for endpoints/models even in built-in providers.
    for key, env_key in (("base_url", "base_url_env"), ("model", "model_env")):
        env_name = result.get(env_key)
        if env_name and os.environ.get(env_name):
            result[key] = os.environ[env_name]
    return result
