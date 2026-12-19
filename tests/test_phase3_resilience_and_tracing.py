"""Tests for Phase 3 provider resilience, prompt caching, and execution tracing."""

import json
from pathlib import Path
from typing import Any

import pytest

from devagent.engine.tracer import CostTracker, ExecutionTracer
from devagent.providers.config import ModelConfig
from devagent.providers.litellm_adapter import BaseProvider, FallbackProvider, LiteLLMAdapter
from devagent.providers.types import (
    LLMResponse,
    Message,
    ProviderCapabilities,
    Role,
    StreamChunk,
    TokenUsage,
)


class _FlakyProvider(BaseProvider):
    def __init__(self, fail_times: int = 0, label: str = "flaky") -> None:
        self.fail_times = fail_times
        self.label = label
        self.calls = 0
        self._caps = ProviderCapabilities()

    @property
    def capabilities(self) -> ProviderCapabilities:
        return self._caps

    async def complete(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        self.calls += 1
        if self.calls <= self.fail_times:
            raise RuntimeError(f"{self.label} failed on call {self.calls}")
        return LLMResponse(content=f"ok from {self.label}", model=self.label)

    async def stream(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
    ):
        resp = await self.complete(messages, tools)
        yield StreamChunk(delta_content=resp.content or "", finish_reason="stop")

    async def health_check(self) -> tuple[bool, str]:
        if self.fail_times > 0:
            return False, f"{self.label} unhealthy"
        return True, f"OK ({self.label})"


async def test_fallback_provider_fails_over_and_opens_circuit(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [100.0]
    monkeypatch.setattr("devagent.providers.litellm_adapter.time.monotonic", lambda: clock[0])

    primary = _FlakyProvider(fail_times=2, label="primary")
    backup = _FlakyProvider(fail_times=0, label="backup")
    fb = FallbackProvider([primary, backup], failure_threshold=2, cooldown_seconds=30.0)

    r1 = await fb.complete([Message(role=Role.USER, content="hi")])
    assert r1.content == "ok from backup"
    assert not fb.is_circuit_open(0)

    r2 = await fb.complete([Message(role=Role.USER, content="hi")])
    assert r2.content == "ok from backup"
    assert fb.is_circuit_open(0)

    # Primary should be skipped while circuit is open
    r3 = await fb.complete([Message(role=Role.USER, content="hi")])
    assert r3.content == "ok from backup"
    assert primary.calls == 2

    # After cooldown, primary is retried and succeeds
    clock[0] = 135.0
    assert not fb.is_circuit_open(0)
    r4 = await fb.complete([Message(role=Role.USER, content="hi")])
    assert r4.content == "ok from primary"
    assert primary.calls == 3


def test_expanded_prompt_cache_injection_points() -> None:
    cfg = ModelConfig(provider="anthropic", model="claude-3-5-sonnet-20241022", api_key="test")
    adapter = LiteLLMAdapter(cfg)
    msgs = [
        Message(role=Role.SYSTEM, content="sys"),
        Message(role=Role.USER, content="u1"),
        Message(role=Role.ASSISTANT, content="a1"),
        Message(role=Role.USER, content="u2"),
    ]
    tools = [{"type": "function", "function": {"name": "read_file", "parameters": {}}}]
    kwargs = adapter._build_kwargs(msgs, tools, stream=False)
    pts = kwargs["cache_control_injection_points"]
    locations = {p["location"] for p in pts}
    assert "message" in locations
    assert "tool" in locations
    assert len(pts) == 3


def test_execution_tracer_and_cost_tracker(tmp_path: Path) -> None:
    tracer = ExecutionTracer(tmp_path, session_id="sess123")
    tracer.log_turn_start(1, component="main")
    tracer.log_llm_call(
        component="main",
        model="claude",
        usage=TokenUsage(prompt_tokens=100, completion_tokens=50, total_tokens=150, estimated_cost_usd=0.01),
        latency_ms=120.5,
        tool_call_count=2,
    )
    tracer.log_llm_call(
        component="subagent",
        model="gemini",
        usage=TokenUsage(prompt_tokens=40, completion_tokens=20, total_tokens=60, estimated_cost_usd=0.002),
        latency_ms=60.0,
    )
    tracer.log_tool_call("read_file", is_error=False, duration_ms=5.2, component="main")
    tracer.log_cost_summary()

    lines = tracer.trace_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 5
    events = [json.loads(line) for line in lines]
    assert [e["event"] for e in events] == [
        "turn_start",
        "llm_call",
        "llm_call",
        "tool_call",
        "cost_summary",
    ]
    assert events[-1]["total_cost_usd"] == 0.012
    assert set(events[-1]["breakdown"].keys()) == {"main", "subagent"}

    tracker = CostTracker()
    tracker.record("compaction", TokenUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, estimated_cost_usd=0.001))
    assert tracker.breakdown()["compaction"]["calls"] == 1
