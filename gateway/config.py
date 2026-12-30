"""Configuration loading and API key masking."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

OutputFormat = Literal["pipe", "csv", "json"]


class GatewayConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8080
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"
    llm_timeout_s: float = Field(default=4.0, gt=0.1, le=30.0)
    llm_temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    enable_llm: bool = True
    default_format: OutputFormat = "pipe"

    def llm_configured(self) -> bool:
        return bool(self.enable_llm and self.llm_base_url.strip() and self.llm_api_key.strip())

    def masked_dict(self) -> dict[str, object]:
        data = self.model_dump()
        key = self.llm_api_key
        if not key:
            data["llm_api_key"] = ""
        elif len(key) <= 8:
            data["llm_api_key"] = "*" * len(key)
        else:
            data["llm_api_key"] = f"{key[:4]}...{key[-4:]}"
        data["llm_configured"] = self.llm_configured()
        return data


def load_config(path: str | Path | None = None) -> GatewayConfig:
    """Load config from JSON file and apply WB_LLM_* environment overrides."""
    raw: dict[str, object] = {}
    config_path = Path(path) if path is not None else Path(os.getenv("WB_LLM_CONFIG", "config.json"))
    if config_path.is_file():
        loaded = json.loads(config_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            raw.update(loaded)

    env_map: dict[str, str] = {
        "WB_LLM_HOST": "host",
        "WB_LLM_PORT": "port",
        "WB_LLM_BASE_URL": "llm_base_url",
        "WB_LLM_API_KEY": "llm_api_key",
        "WB_LLM_MODEL": "llm_model",
        "WB_LLM_TIMEOUT_S": "llm_timeout_s",
        "WB_LLM_TEMPERATURE": "llm_temperature",
        "WB_LLM_ENABLE": "enable_llm",
        "WB_LLM_DEFAULT_FORMAT": "default_format",
    }
    for env_key, field_name in env_map.items():
        val = os.getenv(env_key)
        if val is None or val == "":
            continue
        if field_name == "port":
            raw[field_name] = int(val)
        elif field_name in {"llm_timeout_s", "llm_temperature"}:
            raw[field_name] = float(val)
        elif field_name == "enable_llm":
            raw[field_name] = val.strip().lower() in {"1", "true", "yes", "on"}
        else:
            raw[field_name] = val

    return GatewayConfig(**raw)
