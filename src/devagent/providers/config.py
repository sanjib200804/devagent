"""Configuration models and YAML/environment loader for devagent CLI."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, field_validator

_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def expand_env_vars(value: str | None) -> str | None:
    """Expand ${VAR} placeholders from os.environ."""
    if value is None:
        return None

    def _replace(match: re.Match[str]) -> str:
        return os.environ.get(match.group(1), "")

    return _ENV_PATTERN.sub(_replace, value)


class ModelConfig(BaseModel):
    """Configuration for a single model/provider entry."""

    provider: str
    model: str
    api_key: str | None = None
    base_url: str | None = None
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    max_tokens: int = Field(default=4096, gt=0)
    timeout: float = Field(default=120.0, gt=0.0)

    @field_validator("api_key", "base_url", mode="before")
    @classmethod
    def _expand_env(cls, v: Any) -> Any:
        if isinstance(v, str):
            return expand_env_vars(v)
        return v


class MCPServerConfig(BaseModel):
    """Configuration for an external MCP server."""

    command: str = ""
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    url: str | None = None
    transport: str = "stdio"


class devagentConfig(BaseModel):
    """Top-level devagent CLI configuration."""

    default_model: str | None = None
    models: dict[str, ModelConfig] = Field(default_factory=dict)
    mcp_servers: dict[str, MCPServerConfig] = Field(default_factory=dict)
    max_turns: int = Field(default=30, gt=0)
    auto_approve_read: bool = True

    def get_model(self, name: str | None = None) -> tuple[str, ModelConfig]:
        """Return (alias, ModelConfig) for the requested or default model."""
        if not self.models:
            raise ValueError(
                "No models configured. Run '/init' or add models to .devagent/config.yaml."
            )
        target = name or self.default_model
        if target and target in self.models:
            return target, self.models[target]
        if target is None:
            first_key = next(iter(self.models))
            return first_key, self.models[first_key]
        raise KeyError(f"Model '{target}' not found in configuration.")


def _load_yaml_file(path: Path) -> dict[str, Any]:
    try:
        if not path.is_file():
            return {}
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError:
        return {}
    return data if isinstance(data, dict) else {}


def load_config(workspace: Path | None = None) -> devagentConfig:
    """Load config from ~/.devagent/config.yaml and <workspace>/.devagent/config.yaml."""
    user_cfg_path = Path.home() / ".devagent" / "config.yaml"
    merged: dict[str, Any] = _load_yaml_file(user_cfg_path)

    if workspace is not None:
        proj_cfg_path = workspace / ".devagent" / "config.yaml"
        proj_data = _load_yaml_file(proj_cfg_path)
        for key, val in proj_data.items():
            if key in ("models", "mcp_servers") and isinstance(val, dict):
                merged.setdefault(key, {})
                merged[key].update(val)
            else:
                merged[key] = val

    cfg = devagentConfig.model_validate(merged)
    if not cfg.models:
        if os.environ.get("ANTHROPIC_API_KEY"):
            cfg.models["claude"] = ModelConfig(
                provider="anthropic",
                model="claude-3-5-sonnet-20241022",
                api_key=os.environ["ANTHROPIC_API_KEY"],
            )
        if os.environ.get("GEMINI_API_KEY"):
            cfg.models["gemini"] = ModelConfig(
                provider="gemini",
                model="gemini-3.5-flash-lite",
                api_key=os.environ["GEMINI_API_KEY"],
            )
        if os.environ.get("OPENAI_API_KEY"):
            cfg.models["openai"] = ModelConfig(
                provider="openai",
                model="gpt-4o",
                api_key=os.environ["OPENAI_API_KEY"],
            )
    return cfg
