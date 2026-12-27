"""Provider and model registry with capability detection."""

from __future__ import annotations

from devagent.providers.config import ModelConfig
from devagent.providers.types import ProviderCapabilities

SUPPORTED_PROVIDERS: dict[str, str] = {
    "anthropic": "anthropic",
    "openai": "openai",
    "gemini": "gemini",
    "deepseek": "deepseek",
    "groq": "groq",
    "mistral": "mistral",
    "openrouter": "openrouter",
    "together": "together_ai",
    "fireworks": "fireworks_ai",
    "ollama": "ollama",
    "lm_studio": "openai",
    "vllm": "openai",
    "openai_compatible": "openai",
}

_DEFAULT_BASE_URLS: dict[str, str] = {
    "lm_studio": "http://localhost:1234/v1",
    "vllm": "http://localhost:8000/v1",
    "ollama": "http://localhost:11434",
}

_CONTEXT_WINDOWS: dict[str, int] = {
    "claude-4": 200_000,
    "claude-3": 200_000,
    "claude": 200_000,
    "gpt-5": 400_000,
    "gpt-4.1": 1_000_000,
    "gpt-4o": 128_000,
    "gpt-4": 128_000,
    "o4": 200_000,
    "o3": 200_000,
    "o1": 200_000,
    "gemini-3": 1_000_000,
    "gemini-2.5": 1_000_000,
    "gemini-2": 1_000_000,
    "gemini-1.5": 1_000_000,
    "deepseek": 128_000,
    "llama": 128_000,
    "mistral": 128_000,
}


def resolve_litellm_model(cfg: ModelConfig) -> str:
    """Format provider + model into LiteLLM's expected model string."""
    provider = cfg.provider.lower()
    prefix = SUPPORTED_PROVIDERS.get(provider, provider)
    if "/" in cfg.model and provider not in (
        "openrouter",
        "together",
        "fireworks",
        "openai_compatible",
        "lm_studio",
        "vllm",
        "ollama",
    ):
        return cfg.model
    return f"{prefix}/{cfg.model}"


def resolve_base_url(cfg: ModelConfig) -> str | None:
    """Return explicit base_url or provider default if applicable."""
    if cfg.base_url:
        return cfg.base_url
    return _DEFAULT_BASE_URLS.get(cfg.provider.lower())


def detect_capabilities(cfg: ModelConfig) -> ProviderCapabilities:
    """Detect capabilities and context window for a model configuration."""
    model_lower = cfg.model.lower()
    ctx = 128_000
    for key, window in _CONTEXT_WINDOWS.items():
        if key in model_lower:
            ctx = window
            break

    provider_lower = cfg.provider.lower()
    supports_structured = provider_lower in ("openai", "anthropic", "gemini", "openai_compatible")
    return ProviderCapabilities(
        supports_streaming=True,
        supports_tool_calling=True,
        supports_structured_output=supports_structured,
        context_window=ctx,
    )
