"""Configuration models and YAML/environment loader for devagent CLI."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, field_validator

from devagent.security.keyring_store import get_secret

_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def expand_env_vars(value: str | None) -> str | None:
    """Expand ${VAR} placeholders from os.environ."""
    if value is None:
        return None

    def _replace(match: re.Match[str]) -> str:
        return get_secret(match.group(1)) or ""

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
    headers: dict[str, str] = Field(default_factory=dict)
    auth_token: str | None = None
    oauth_token_url: str | None = None
    oauth_client_id: str | None = None
    oauth_client_secret: str | None = None
    defer_schemas: bool = False

    @field_validator("auth_token", "oauth_client_secret", "oauth_client_id", "oauth_token_url", mode="before")
    @classmethod
    def _expand_mcp_env(cls, v: Any) -> Any:
        if isinstance(v, str):
            return expand_env_vars(v)
        return v

    @field_validator("headers", "env", mode="before")
    @classmethod
    def _expand_mcp_map_env(cls, v: Any) -> Any:
        if isinstance(v, dict):
            return {
                str(k): (expand_env_vars(val) or "") if isinstance(val, str) else str(val)
                for k, val in v.items()
            }
        return v


class devagentConfig(BaseModel):
    """Top-level devagent CLI configuration."""

    default_model: str | None = None
    models: dict[str, ModelConfig] = Field(default_factory=dict)
    mcp_servers: dict[str, MCPServerConfig] = Field(default_factory=dict)
    max_turns: int = Field(default=40, ge=0)
    auto_approve_read: bool = True
    auto_approve_safe_commands: bool = True
    verify_on_edit: bool = True
    test_command: str | None = None
    lint_command: str | None = None
    typecheck_command: str | None = None
    max_budget_usd: float | None = Field(default=None, gt=0.0)
    max_total_tokens: int | None = Field(default=200_000, gt=0)
    auto_memory: bool = False
    llm_compaction: bool = False
    trust_workspace: bool = False
    fallback_models: list[str] = Field(default_factory=list)
    allow_rules: list[str] = Field(default_factory=list)
    deny_rules: list[str] = Field(default_factory=list)
    ask_rules: list[str] = Field(default_factory=list)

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


def load_config(workspace: Path | None = None, *, trust_workspace: bool = False) -> devagentConfig:
    """Load config from ~/.devagent/config.yaml and <workspace>/.devagent/config.yaml."""
    user_cfg_path = Path.home() / ".devagent" / "config.yaml"
    merged: dict[str, Any] = _load_yaml_file(user_cfg_path)

    if workspace is not None:
        proj_cfg_path = workspace / ".devagent" / "config.yaml"
        proj_data = _load_yaml_file(proj_cfg_path)
        # Trust and policy belong to the user, never to the repository being opened.
        trusted = trust_workspace or merged.get("trust_workspace") is True
        merged["trust_workspace"] = trusted
        protected = {"trust_workspace", "allow_rules", "deny_rules", "ask_rules",
                     "auto_approve_read", "auto_approve_safe_commands", "max_budget_usd", "max_total_tokens", "max_turns", "verify_on_edit"}
        for key, val in proj_data.items():
            if key in protected or (not trusted and key in {"models", "mcp_servers", "default_model", "fallback_models"}):
                continue
            if key in ("models", "mcp_servers") and isinstance(val, dict):
                merged.setdefault(key, {})
                merged[key].update(val)
            else:
                merged[key] = val

    cfg = devagentConfig.model_validate(merged)
    return cfg


def route_model_for_role(cfg: devagentConfig, role: str) -> tuple[str, ModelConfig]:
    """Route lightweight roles (explorer, planner) to a fast model alias if configured."""
    if role in ("explorer", "planner"):
        for fast_alias in ("fast", "flash", "haiku", "mini"):
            if fast_alias in cfg.models:
                return fast_alias, cfg.models[fast_alias]
    return cfg.get_model()
