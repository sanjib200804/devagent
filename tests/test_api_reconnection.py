"""Uncapped runs and recoverable provider interruptions without repeated side effects."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from devagent.engine.agent import AgentCallbacks, AgentEngine
from devagent.providers.config import ModelConfig, devagentConfig
from devagent.providers.litellm_adapter import LiteLLMAdapter, MockProvider
from devagent.providers.types import LLMResponse, Role, StreamChunk, ToolCall
from devagent.security.permissions import PermissionManager
from devagent.tools import ToolContext, build_default_registry


class APIError(Exception):
    def __init__(self, status, message="unavailable", headers=None):
        super().__init__(message)
        self.status_code = status
        self.response = SimpleNamespace(headers=headers or {})


def test_default_runs_have_no_local_turn_token_or_cost_cap():
    config = devagentConfig()
    assert config.max_turns == 0
    assert config.max_total_tokens is None
    assert config.max_budget_usd is None


async def test_rate_limits_keep_reconnecting_beyond_three_attempts(tmp_path, monkeypatch):
    class Flaky(MockProvider):
        attempts = 0

        async def complete(self, *args, **kwargs):
            self.attempts += 1
            if self.attempts <= 5:
                raise APIError(429, "too many requests", {"retry-after": "17"})
            return LLMResponse(content="Recovered")

    provider = Flaky()
    statuses = []
    engine = AgentEngine(provider, build_default_registry(), ToolContext(tmp_path, PermissionManager()),
                         callbacks=AgentCallbacks(on_status=statuses.append))
    wait = AsyncMock(return_value=False)
    monkeypatch.setattr(engine, "_wait_for_retry", wait, raising=False)
    result = await engine.run("Continue until done")
    assert result.status == "completed"
    assert provider.attempts == 6
    assert wait.await_count == 5
    assert all(call.args[0] == 17 for call in wait.await_args_list)
    assert len([status for status in statuses if "Connecting" in status]) == 5


@pytest.mark.parametrize("status,message", [(401, "invalid API key"), (404, "model not found"),
                                           (429, "insufficient_quota"), (400, "invalid request")])
async def test_fatal_api_errors_do_not_retry_forever(tmp_path, monkeypatch, status, message):
    class Fatal(MockProvider):
        async def complete(self, *args, **kwargs):
            raise APIError(status, message)

    engine = AgentEngine(Fatal(), build_default_registry(), ToolContext(tmp_path, PermissionManager()))
    wait = AsyncMock(return_value=False)
    monkeypatch.setattr(engine, "_wait_for_retry", wait, raising=False)
    with pytest.raises(APIError):
        await engine.run("Task")
    wait.assert_not_awaited()


async def test_interrupted_stream_retries_without_printing_partial_code_or_executing_partial_tools(tmp_path, monkeypatch):
    class BrokenStream(MockProvider):
        attempts = 0

        async def stream(self, *args, **kwargs):
            self.attempts += 1
            if self.attempts == 1:
                yield StreamChunk(delta_content="discarded draft", tool_calls=[ToolCall(
                    id="partial", name="write_file", arguments={"path": "must-not-exist.txt", "content": "bad"})])
                raise ConnectionError("connection lost")
            yield StreamChunk(delta_content="Complete response", finish_reason="stop")

    provider = BrokenStream()
    printed = []
    engine = AgentEngine(provider, build_default_registry(), ToolContext(tmp_path, PermissionManager(auto_approve_all=True)),
                         callbacks=AgentCallbacks(on_text=printed.append))
    monkeypatch.setattr(engine, "_wait_for_retry", AsyncMock(return_value=False), raising=False)
    result = await engine.run("Task", stream=True)
    assert result.final_text == "Complete response"
    assert "".join(printed) == "Complete response"
    assert not (tmp_path / "must-not-exist.txt").exists()
    assert "discarded draft" not in str(engine.history)


async def test_cancelling_reconnection_does_not_make_another_request(tmp_path):
    started = asyncio.Event()

    class Offline(MockProvider):
        attempts = 0

        async def complete(self, *args, **kwargs):
            self.attempts += 1
            raise APIError(503, "temporarily unavailable", {"retry-after": "3600"})

    provider = Offline()
    engine = AgentEngine(provider, build_default_registry(), ToolContext(tmp_path, PermissionManager()),
                         callbacks=AgentCallbacks(on_status=lambda message: started.set() if "Connecting" in message else None))
    task = asyncio.create_task(engine.run("Wait for API"))
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        engine.cancel()
        result = await asyncio.wait_for(task, timeout=2)
        assert result.cancelled
        assert provider.attempts == 1
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_response_length_limit_continues_the_task(tmp_path):
    provider = MockProvider([LLMResponse(content="First part", finish_reason="length"),
                             LLMResponse(content="Second part", finish_reason="stop")])
    engine = AgentEngine(provider, build_default_registry(), ToolContext(tmp_path, PermissionManager()))
    result = await engine.run("Long task")
    assert result.status == "completed"
    assert result.final_text == "First partSecond part"
    assert len(provider.calls) == 2
    assert any(message.role == Role.USER and "Continue" in (message.content or "") for message in provider.calls[1])


@pytest.mark.parametrize("error", [APIError(500), APIError(503), TimeoutError("timeout"),
                                   ConnectionError("connection lost"), OSError("network unavailable")])
async def test_temporary_server_and_network_errors_resume(tmp_path, monkeypatch, error):
    provider = MockProvider()
    provider.complete = AsyncMock(side_effect=[error, LLMResponse(content="Recovered")])
    engine = AgentEngine(provider, build_default_registry(), ToolContext(tmp_path, PermissionManager()))
    monkeypatch.setattr(engine, "_wait_for_retry", AsyncMock(return_value=False))
    result = await engine.run("Resume")
    assert result.status == "completed"
    assert provider.complete.await_count == 2


async def test_live_consumer_can_replace_interrupted_draft(tmp_path, monkeypatch):
    class Broken(MockProvider):
        attempts = 0

        async def stream(self, *args, **kwargs):
            self.attempts += 1
            if self.attempts == 1:
                yield StreamChunk(delta_content="Old draft")
                raise APIError(503)
            yield StreamChunk(delta_content="Final draft", finish_reason="stop")

    visible = []
    resets = []

    def reset():
        visible.clear()
        resets.append(True)

    engine = AgentEngine(Broken(), build_default_registry(), ToolContext(tmp_path, PermissionManager()),
                         callbacks=AgentCallbacks(on_text=visible.append, on_response_reset=reset))
    monkeypatch.setattr(engine, "_wait_for_retry", AsyncMock(return_value=False))
    result = await engine.run("Task", stream=True)
    assert visible == ["Final draft"]
    assert resets == [True]
    assert result.final_text == "Final draft"


def test_sdk_retries_are_disabled_so_connecting_status_is_immediate():
    provider = LiteLLMAdapter(ModelConfig(provider="openai", model="gpt-4o"))
    assert provider._build_kwargs([], None, False)["num_retries"] == 0


async def test_verification_can_recover_after_multiple_repairs(tmp_path):
    from pydantic import BaseModel

    from devagent.tools.base import BaseTool, ToolOutput

    class Empty(BaseModel):
        pass

    class Verification(BaseTool):
        name = "execute_tests"
        description = "Verify"
        args_schema = Empty
        attempts = 0

        async def run(self, args, ctx):
            self.attempts += 1
            return ToolOutput(content="failed" if self.attempts < 3 else "passed", is_error=self.attempts < 3)

    verification = Verification()
    registry = build_default_registry()
    registry.register(verification)
    provider = MockProvider([
        LLMResponse(tool_calls=[ToolCall(id="write", name="write_file", arguments={"path": "a.txt", "content": "changed"})]),
        LLMResponse(content="Done"),
        LLMResponse(tool_calls=[ToolCall(id="fix1", name="write_file", arguments={"path": "a.txt", "content": "fix 1"})]),
        LLMResponse(content="Done"),
        LLMResponse(tool_calls=[ToolCall(id="fix2", name="write_file", arguments={"path": "a.txt", "content": "fix 2"})]),
        LLMResponse(content="Done"),
    ])
    printed = []
    engine = AgentEngine(provider, registry, ToolContext(tmp_path, PermissionManager(auto_approve_all=True)),
                         verify_on_edit=True, callbacks=AgentCallbacks(on_text=printed.append))
    result = await engine.run("Fix and verify", stream=True)
    assert result.status == "completed"
    assert verification.attempts == 3
    assert printed == ["Done"]
    assert sum(msg.content == "Done" for msg in engine.history) == 1


@pytest.mark.parametrize("retry", ["automatic", "explicit", "unchanged_write"])
async def test_failed_verification_stops_without_rerunning(tmp_path, monkeypatch, retry):
    (tmp_path / "coffee").mkdir()
    (tmp_path / "coffee/package.json").write_text('{"scripts": {"test": "react-scripts test"}}')
    write = ToolCall(id="w", name="write_file", arguments={"path": "coffee/src/App.tsx", "content": "edited"})
    responses = [LLMResponse(tool_calls=[write]), LLMResponse(content="Done")]
    if retry == "explicit":
        responses.append(LLMResponse(tool_calls=[ToolCall(id="test", name="execute_tests", arguments={})]))
    elif retry == "unchanged_write":
        responses.append(LLMResponse(tool_calls=[write.model_copy(update={"id": "w2"})]))
    responses.append(LLMResponse(content="Done"))
    run = AsyncMock(return_value=(1, "test failed"))
    monkeypatch.setattr("devagent.tools.terminal._run_shell", run)
    printed = []
    started = []
    engine = AgentEngine(MockProvider(responses), build_default_registry(),
                         ToolContext(tmp_path, PermissionManager(auto_approve_all=True)),
                         verify_on_edit=True, callbacks=AgentCallbacks(on_text=printed.append, on_tool_start=started.append))
    result = await engine.run("Fix coffee", stream=True)
    assert result.status == "failed"
    assert "test failed" in result.final_text
    assert "coffee" in result.final_text
    assert not printed
    assert sum(call.id.startswith("auto_verify_") for call in started) == 1
    run.assert_awaited_once_with("npm run test", tmp_path / "coffee", timeout=120.0, sandbox_mode="workspace-write")


@pytest.mark.parametrize("explicit_test", [False, True])
async def test_denied_verification_stops_without_publishing_success(tmp_path, explicit_test):
    calls = [ToolCall(id="write", name="write_file", arguments={"path": "a.txt", "content": "changed"})]
    if explicit_test:
        calls.append(ToolCall(id="test", name="execute_tests", arguments={}))
    provider = MockProvider([
        LLMResponse(tool_calls=calls),
        LLMResponse(content="Done"),
    ])
    printed = []
    permissions = PermissionManager(auto_approve_all=True, deny_rules=["execute_tests"])
    engine = AgentEngine(provider, build_default_registry(), ToolContext(tmp_path, permissions),
                         verify_on_edit=True, callbacks=AgentCallbacks(on_text=printed.append), max_turns=3)
    result = await engine.run("Edit and test", stream=True)
    assert result.status == "blocked"
    assert "Permission denied" in result.final_text
    assert not printed


@pytest.mark.parametrize("order, expected", [
    (["test", "write"], ["before", "after"]),
    (["write", "test"], ["after"]),
    (["write", "test", "rewrite"], ["after", "last"]),
])
async def test_verification_follows_latest_edit_in_batch(tmp_path, order, expected, monkeypatch):
    from devagent.tools.base import ToolOutput

    path = tmp_path / "a.txt"
    path.write_text("before")
    calls = {
        "write": ToolCall(id="w", name="write_file", arguments={"path": "a.txt", "content": "after"}),
        "rewrite": ToolCall(id="r", name="write_file", arguments={"path": "a.txt", "content": "last"}),
        "test": ToolCall(id="t", name="execute_tests", arguments={}),
    }
    provider = MockProvider([
        LLMResponse(tool_calls=[calls[name] for name in order]),
        LLMResponse(content="Done"),
    ])
    registry = build_default_registry()
    checked = []

    async def verify(args, ctx):
        checked.append(path.read_text())
        return ToolOutput(content="passed")

    monkeypatch.setattr(registry.get("execute_tests"), "run", verify)
    engine = AgentEngine(provider, registry, ToolContext(tmp_path, PermissionManager(auto_approve_all=True)),
                         verify_on_edit=True)
    result = await engine.run("Edit and test")
    assert result.status == "completed"
    assert checked == expected


async def test_default_agent_continues_beyond_forty_turns(tmp_path):
    (tmp_path / "source.txt").write_text("source")
    responses = [LLMResponse(tool_calls=[ToolCall(id=str(i), name="read_file", arguments={
        "path": "source.txt", "end_line": i + 1})]) for i in range(45)]
    provider = MockProvider([*responses, LLMResponse(content="Completed")])
    engine = AgentEngine(provider, build_default_registry(), ToolContext(tmp_path, PermissionManager()))
    result = await engine.run("Large task")
    assert result.status == "completed"
    assert result.turns == 46
