import os

import pytest

from devagent.providers.config import ModelConfig
from devagent.providers.litellm_adapter import LiteLLMAdapter


@pytest.mark.live
@pytest.mark.skipif(not os.environ.get("ANTHROPIC_API_KEY"), reason="ANTHROPIC_API_KEY not set")
async def test_live_anthropic_health() -> None:
    adapter = LiteLLMAdapter(
        ModelConfig(
            provider="anthropic",
            model="claude-3-5-sonnet-20241022",
            api_key=os.environ["ANTHROPIC_API_KEY"],
            max_tokens=32,
        )
    )
    ok, msg = await adapter.health_check()
    assert ok, msg


@pytest.mark.live
@pytest.mark.skipif(not os.environ.get("OPENAI_API_KEY"), reason="OPENAI_API_KEY not set")
async def test_live_openai_health() -> None:
    adapter = LiteLLMAdapter(
        ModelConfig(
            provider="openai",
            model="gpt-4o-mini",
            api_key=os.environ["OPENAI_API_KEY"],
            max_tokens=32,
        )
    )
    ok, msg = await adapter.health_check()
    assert ok, msg


@pytest.mark.live
@pytest.mark.skipif(not os.environ.get("GEMINI_API_KEY"), reason="GEMINI_API_KEY not set")
async def test_live_gemini_health() -> None:
    adapter = LiteLLMAdapter(
        ModelConfig(
            provider="gemini",
            model="gemini-3.5-flash-lite",
            api_key=os.environ["GEMINI_API_KEY"],
            max_tokens=32,
        )
    )
    ok, msg = await adapter.health_check()
    assert ok, msg
