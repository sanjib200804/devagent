"""Regression tests for production audit fixes across engine, context, providers, and security."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from devagent.context.manager import ContextManager
from devagent.engine.agent import AgentEngine
from devagent.engine.orchestrator import Orchestrator, SubtaskNode
from devagent.engine.scheduler import ToolScheduler
from devagent.engine.subagents import ROLE_TOOL_ALLOWLISTS
from devagent.hooks.runner import HookRunner
from devagent.memory.checkpoints import CheckpointManager
from devagent.providers.litellm_adapter import FallbackProvider, LiteLLMAdapter, MockProvider
from devagent.providers.types import (
    LLMResponse,
    Message,
    ProviderCapabilities,
    Role,
    TokenUsage,
    ToolCall,
)
from devagent.security.permissions import PermissionCategory, PermissionManager
from devagent.tools.base import BaseTool, ToolContext, ToolOutput, ToolRegistry
from devagent.tools.patch import ApplyPatchArgs, ApplyPatchTool, PatchHunk


def test_compact_messages_preserves_tool_pairs_and_single_system() -> None:
    mgr = ContextManager(max_context_tokens=120)
    msgs = [
        Message(role=Role.SYSTEM, content="You are devagent."),
        Message(role=Role.USER, content="Start task " + ("a" * 200)),
        Message(
            role=Role.ASSISTANT,
            content=None,
            tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "x.py"})],
        ),
        Message(role=Role.TOOL, tool_call_id="c1", name="read_file", content="b" * 200),
        Message(role=Role.USER, content="Continue " + ("c" * 100)),
        Message(role=Role.ASSISTANT, content="Done " + ("d" * 100)),
    ]
    compacted = mgr.compact_messages(msgs, keep_recent=2)
    system_count = sum(1 for m in compacted if m.role == Role.SYSTEM)
    assert system_count == 1
    assert compacted[0].role == Role.SYSTEM
    # Ensure no orphaned tool message exists in compacted output
    for idx, m in enumerate(compacted):
        if m.role == Role.TOOL:
            assert idx > 0
            prev = compacted[idx - 1]
            assert prev.role in (Role.ASSISTANT, Role.TOOL)


def test_is_retryable_error_distinguishes_4xx_and_5xx() -> None:
    class Fake403(Exception):
        status_code = 403

    class Fake429(Exception):
        status_code = 429

    class Fake503(Exception):
        status_code = 503

    assert LiteLLMAdapter._is_retryable_error(Fake403("denied")) is False
    assert LiteLLMAdapter._is_retryable_error(Fake429("rate limit")) is True
    assert LiteLLMAdapter._is_retryable_error(Fake503("unavailable")) is True


def test_fallback_provider_capabilities_follow_active_provider() -> None:
    p0 = MockProvider()
    p0._caps = ProviderCapabilities(context_window=200_000)
    p1 = MockProvider()
    p1._caps = ProviderCapabilities(context_window=32_000)
    fb = FallbackProvider([p0, p1], failure_threshold=1, cooldown_seconds=60.0)
    assert fb.capabilities.context_window == 200_000
    fb._record_failure(0, now=1_000_000_000.0)
    assert fb.capabilities.context_window == 32_000


async def test_mock_provider_stream_emits_tool_calls_and_usage() -> None:
    tc = ToolCall(id="call_1", name="read_file", arguments={"path": "a.py"})
    usage = TokenUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, cached_tokens=4)
    p = MockProvider([LLMResponse(content="", tool_calls=[tc], finish_reason="tool_calls", usage=usage)])
    chunks = [c async for c in p.stream([Message(role=Role.USER, content="hi")])]
    assert len(chunks) == 1
    assert chunks[0].tool_calls == [tc]
    assert chunks[0].usage is not None
    assert chunks[0].usage.cached_tokens == 4


def test_checkpoint_manager_preserves_binary_and_bounds_stack(tmp_path: Path) -> None:
    bin_file = tmp_path / "img.bin"
    raw = b"\x89PNG\r\n\x1a\n\x00\xff\xfe"
    bin_file.write_bytes(raw)
    mgr = CheckpointManager(max_checkpoints=2)
    cp = mgr.begin_turn()
    cp.snapshot(bin_file)
    bin_file.write_bytes(b"corrupted")
    mgr.undo_last()
    assert bin_file.read_bytes() == raw

    for _ in range(5):
        mgr.begin_turn()
    assert len(mgr._stack) == 2


async def test_read_only_sandbox_cannot_be_bypassed_by_allow_rules() -> None:
    pm = PermissionManager(
        sandbox_mode="read-only",
        allow_rules=["execute_command(*)", "edit_file(*)"],
    )
    assert await pm.check(PermissionCategory.EXECUTION, "execute_command", "echo hi") is False
    assert await pm.check(PermissionCategory.WRITE, "edit_file", "a.py") is False
    assert await pm.check(PermissionCategory.READ, "read_file", "a.py") is True


async def test_hook_runner_skips_bad_regex_and_empty_tool_matcher(tmp_path: Path) -> None:
    hooks_dir = tmp_path / ".devagent"
    hooks_dir.mkdir()
    (hooks_dir / "hooks.yaml").write_text(
        "pre_tool:\n"
        "  - command: echo bad\n"
        "    matcher: '[unclosed'\n"
        "  - command: echo scoped\n"
        "    matcher: '^edit_file$'\n",
        encoding="utf-8",
    )
    runner = HookRunner(tmp_path, trust_workspace=True)
    assert await runner.run_event("pre_tool", tool_name="") == []
    assert await runner.run_event("pre_tool", tool_name="read_file") == []
    res = await runner.run_event("pre_tool", tool_name="edit_file")
    assert len(res) == 1 and "scoped" in res[0][1]


async def test_scheduler_propagates_cancellation(tmp_path: Path) -> None:
    class SlowTool(BaseTool):
        name = "slow"
        description = "slow"
        args_schema = type("Empty", (), {})  # replaced below
        read_only = True

        async def run(self, args, ctx):
            await asyncio.sleep(5)
            return ToolOutput(content="done")

    from pydantic import BaseModel

    class EmptyArgs(BaseModel):
        pass

    SlowTool.args_schema = EmptyArgs
    reg = ToolRegistry()
    reg.register(SlowTool())
    sched = ToolScheduler(reg)
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    task = asyncio.create_task(
        sched.execute_batch([ToolCall(id="1", name="slow", arguments={})], ctx)
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def test_coder_and_debugger_cannot_recursively_orchestrate() -> None:
    assert "orchestrate_tasks" not in ROLE_TOOL_ALLOWLISTS["coder"]
    assert "delegate_subagent" not in ROLE_TOOL_ALLOWLISTS["coder"]
    assert "orchestrate_tasks" not in ROLE_TOOL_ALLOWLISTS["debugger"]
    assert "delegate_subagent" not in ROLE_TOOL_ALLOWLISTS["debugger"]


async def test_orchestrator_rolls_up_usage(tmp_path: Path) -> None:
    usage = TokenUsage(prompt_tokens=12, completion_tokens=8, total_tokens=20, estimated_cost_usd=0.01)
    provider = MockProvider([LLMResponse(content="ok", usage=usage, finish_reason="stop")])
    reg = ToolRegistry()
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    orch = Orchestrator(provider, reg, ctx)
    res = await orch.run_dag([SubtaskNode(id="t1", role="explorer", task="check")])
    assert res["t1"].success is True
    assert orch.total_usage.total_tokens == 20
    assert orch.total_usage.estimated_cost_usd == pytest.approx(0.01)


async def test_apply_patch_atomic_leaves_no_temp_files(tmp_path: Path) -> None:
    f = tmp_path / "a.txt"
    f.write_text("hello world\n", encoding="utf-8")
    tool = ApplyPatchTool()
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    out = await tool.run(ApplyPatchArgs(hunks=[PatchHunk(path="a.txt", old_text="world", new_text="prod")]), ctx)
    assert not out.is_error
    assert f.read_text(encoding="utf-8") == "hello prod\n"
    assert not list(tmp_path.glob(".devagent_patch_*"))


async def test_agent_engine_pre_tool_hook_veto_and_tracer(tmp_path: Path) -> None:
    from devagent.engine.tracer import ExecutionTracer

    hooks_dir = tmp_path / ".devagent"
    hooks_dir.mkdir()
    (hooks_dir / "hooks.yaml").write_text(
        "pre_tool:\n  - command: exit 2\n    matcher: '^read_file$'\n",
        encoding="utf-8",
    )
    reg = ToolRegistry()
    tracer = ExecutionTracer(tmp_path, session_id="audit_test")
    provider = MockProvider(
        [
            LLMResponse(
                tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "x.py"})],
                finish_reason="tool_calls",
            ),
            LLMResponse(content="blocked handled", finish_reason="stop"),
        ]
    )
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    from devagent.hooks.runner import HookRunner

    hooks = HookRunner(tmp_path, trust_workspace=True)
    engine = AgentEngine(provider=provider, registry=reg, ctx=ctx, hooks=hooks, tracer=tracer)
    result = await engine.run("read x.py")
    assert result.final_text == "blocked handled"
    assert any("Hook vetoed read_file" in (m.content or "") for m in engine.history if m.role == Role.TOOL)
    assert tracer.trace_path.is_file()
