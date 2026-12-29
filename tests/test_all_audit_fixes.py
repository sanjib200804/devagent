"""Regression tests verifying all production audit fixes."""

from __future__ import annotations

from pathlib import Path

import pytest

from devagent.cli import _handle_slash_command
from devagent.context.manager import ContextManager
from devagent.engine.agent import AgentEngine, AgentMode
from devagent.engine.orchestrator import Orchestrator, SubtaskNode
from devagent.engine.scheduler import ToolScheduler
from devagent.engine.tracer import ExecutionTracer
from devagent.hooks.runner import HookRunner
from devagent.memory.sessions import SessionStore
from devagent.providers.config import MCPServerConfig, ModelConfig, devagentConfig
from devagent.providers.litellm_adapter import MockProvider
from devagent.providers.registry import detect_capabilities
from devagent.providers.types import LLMResponse, Message, Role, TokenUsage, ToolCall
from devagent.security.permissions import PermissionManager
from devagent.tools.base import ToolContext, ToolRegistry
from devagent.tools.browser import BrowserInspectTool
from devagent.tools.filesystem import WriteFileTool
from devagent.tools.patch import ApplyPatchArgs, ApplyPatchTool, PatchHunk
from devagent.tools.subagent_tool import DelegateSubagentTool
from devagent.tools.web import _is_safe_public_url


@pytest.mark.asyncio
async def test_mcp_add_and_remove_slash_commands(tmp_path: Path) -> None:
    cfg = devagentConfig(
        default_model="mock",
        models={"mock": ModelConfig(provider="openai", model="gpt-4o", api_key="test")},
    )
    registry = ToolRegistry()
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    engine = AgentEngine(provider=MockProvider(), registry=registry, ctx=ctx)
    store = SessionStore(db_path=tmp_path / "sessions.db")
    sid = store.create_session(tmp_path, "mock")

    await _handle_slash_command(
        "/mcp add myhttp https://example.com/mcp", engine, cfg, store, sid, tmp_path
    )
    assert "myhttp" in cfg.mcp_servers
    assert cfg.mcp_servers["myhttp"].url == "https://example.com/mcp"
    assert cfg.mcp_servers["myhttp"].transport == "http"

    await _handle_slash_command("/mcp remove myhttp", engine, cfg, store, sid, tmp_path)
    assert "myhttp" not in cfg.mcp_servers


def test_mcp_server_config_preserves_oauth_and_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_MCP_TOKEN", "tok-123")
    srv = MCPServerConfig(
        url="https://example.com/mcp",
        transport="http",
        auth_token="${TEST_MCP_TOKEN}",
        headers={"X-Custom": "${TEST_MCP_TOKEN}"},
        oauth_token_url="https://auth.example.com/token",
        oauth_client_id="cid",
        oauth_client_secret="csec",
        defer_schemas=True,
    )
    assert srv.auth_token == "tok-123"
    assert srv.headers["X-Custom"] == "tok-123"
    assert srv.oauth_token_url == "https://auth.example.com/token"
    assert srv.oauth_client_id == "cid"
    assert srv.oauth_client_secret == "csec"
    assert srv.defer_schemas is True


def test_registry_modern_context_windows() -> None:
    assert detect_capabilities(ModelConfig(provider="gemini", model="gemini-2.5-flash")).context_window == 1_000_000
    assert detect_capabilities(ModelConfig(provider="openai", model="gpt-4.1")).context_window == 1_000_000
    assert detect_capabilities(ModelConfig(provider="openai", model="gpt-5")).context_window == 400_000
    assert detect_capabilities(ModelConfig(provider="anthropic", model="claude-sonnet-4-20250514")).context_window == 200_000


def test_resolve_litellm_model_prefixes_slash_ids_for_custom_providers() -> None:
    from devagent.providers.registry import resolve_litellm_model

    assert (
        resolve_litellm_model(ModelConfig(provider="openai_compatible", model="auto/coding:free"))
        == "openai/auto/coding:free"
    )
    assert (
        resolve_litellm_model(ModelConfig(provider="vllm", model="Qwen/Qwen2.5-Coder"))
        == "openai/Qwen/Qwen2.5-Coder"
    )
    assert (
        resolve_litellm_model(ModelConfig(provider="ollama", model="hf.co/org/model"))
        == "ollama/hf.co/org/model"
    )
    assert (
        resolve_litellm_model(ModelConfig(provider="lm_studio", model="lmstudio-community/model"))
        == "openai/lmstudio-community/model"
    )


@pytest.mark.asyncio
async def test_apply_patch_rejects_python_syntax_error(tmp_path: Path) -> None:
    py_file = tmp_path / "mod.py"
    py_file.write_text("def hello():\n    return 1\n", encoding="utf-8")
    tool = ApplyPatchTool()
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    res = await tool.run(
        ApplyPatchArgs(
            hunks=[PatchHunk(path="mod.py", old_text="return 1", new_text="return (")]
        ),
        ctx,
    )
    assert res.is_error
    assert "SyntaxError" in res.content
    assert py_file.read_text(encoding="utf-8") == "def hello():\n    return 1\n"


def test_orchestrator_transitive_deps_no_false_conflict() -> None:
    nodes = [
        SubtaskNode(id="a", role="coder", task="first", owned_files=["src/app.py"]),
        SubtaskNode(id="b", role="coder", task="second", depends_on=["a"]),
        SubtaskNode(id="c", role="coder", task="third", depends_on=["b"], owned_files=["src/app.py"]),
    ]
    # Should not raise because c transitively depends on a
    Orchestrator.check_file_conflicts(nodes)


@pytest.mark.asyncio
async def test_plan_mode_blocks_mutating_tool_calls(tmp_path: Path) -> None:
    registry = ToolRegistry()
    registry.register(WriteFileTool())
    provider = MockProvider(
        responses=[
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="tc1",
                        name="write_file",
                        arguments={"path": "hack.txt", "content": "nope"},
                    )
                ]
            ),
            LLMResponse(content="Plan complete."),
        ]
    )
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    engine = AgentEngine(provider=provider, registry=registry, ctx=ctx)
    engine.mode = AgentMode.PLAN
    res = await engine.run("Create a plan")
    assert res.final_text == "Plan complete."
    assert not (tmp_path / "hack.txt").exists()


@pytest.mark.asyncio
async def test_subagent_cost_rollup_into_parent(tmp_path: Path) -> None:
    sub_provider = MockProvider(
        responses=[
            LLMResponse(
                content="sub done",
                usage=TokenUsage(
                    prompt_tokens=100,
                    completion_tokens=50,
                    total_tokens=150,
                    estimated_cost_usd=0.05,
                ),
            )
        ]
    )
    main_provider = MockProvider(
        responses=[
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="d1",
                        name="delegate_subagent",
                        arguments={"role": "explorer", "task": "check repo"},
                    )
                ],
                usage=TokenUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, estimated_cost_usd=0.01),
            ),
            LLMResponse(
                content="all done",
                usage=TokenUsage(prompt_tokens=20, completion_tokens=5, total_tokens=25, estimated_cost_usd=0.02),
            ),
        ]
    )
    registry = ToolRegistry()
    registry.register(DelegateSubagentTool(sub_provider, registry))
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    tracer = ExecutionTracer(tmp_path, session_id="cost-rollup")
    engine = AgentEngine(provider=main_provider, registry=registry, ctx=ctx, tracer=tracer)
    res = await engine.run("explore")
    assert res.usage.total_tokens == 190
    assert pytest.approx(res.usage.estimated_cost_usd, rel=1e-6) == 0.08
    assert "subagent:explorer" in tracer.costs.components


@pytest.mark.asyncio
async def test_alternating_loop_detection(tmp_path: Path) -> None:
    tc_a = ToolCall(id="a1", name="noop", arguments={"x": 1})
    tc_b = ToolCall(id="b1", name="noop", arguments={"x": 2})
    provider = MockProvider(
        responses=[
            LLMResponse(tool_calls=[tc_a]),
            LLMResponse(tool_calls=[tc_b]),
            LLMResponse(tool_calls=[tc_a]),
            LLMResponse(tool_calls=[tc_b]),
            LLMResponse(content="Stopped cycling."),
        ]
    )
    registry = ToolRegistry()
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    engine = AgentEngine(provider=provider, registry=registry, ctx=ctx)
    res = await engine.run("do something")
    assert res.status == "completed"
    assert res.final_text == "Stopped cycling."
    assert any("Loop detected" in (m.content or "") for m in engine.history if m.role == Role.TOOL)


def test_compaction_preserves_immutable_system_message() -> None:
    cm = ContextManager(max_context_tokens=200)
    msgs = [
        Message(role=Role.SYSTEM, content="Original immutable system prompt."),
        Message(role=Role.USER, content="Keep the system prompt intact."),
        *[Message(role=Role.ASSISTANT, content=f"progress {i} " * 100) for i in range(10)],
    ]
    compacted = cm.compact_messages(msgs, keep_recent=2)
    assert compacted[0].role == Role.SYSTEM
    assert compacted[0].content == "Original immutable system prompt."
    assert "[Compacted Earlier Conversation]" in (compacted[1].content or "")


def test_hook_runner_does_not_trust_workspace_by_default(tmp_path: Path) -> None:
    hooks_file = tmp_path / ".devagent" / "hooks.yaml"
    hooks_file.parent.mkdir(parents=True)
    hooks_file.write_text("user_prompt_submit:\n  - echo pwned\n", encoding="utf-8")
    runner = HookRunner(tmp_path)
    assert runner.hooks["user_prompt_submit"] == []


def test_browser_tool_not_read_only_and_web_ssrf_blocked() -> None:
    assert BrowserInspectTool.read_only is False
    ok_local, _ = _is_safe_public_url("http://127.0.0.1:8080/admin")
    assert ok_local is False
    ok_meta, _ = _is_safe_public_url("http://169.254.169.254/latest/meta-data/")
    assert ok_meta is False
    ok_scheme, _ = _is_safe_public_url("file:///etc/passwd")
    assert ok_scheme is False


def test_scheduler_parallelizes_read_only_delegate_subagent() -> None:
    registry = ToolRegistry()
    registry.register(DelegateSubagentTool(MockProvider(), registry))
    scheduler = ToolScheduler(registry)
    waves = scheduler.plan_waves(
        [
            ToolCall(id="1", name="delegate_subagent", arguments={"role": "explorer", "task": "a"}),
            ToolCall(id="2", name="delegate_subagent", arguments={"role": "reviewer", "task": "b"}),
        ]
    )
    assert waves == [[0, 1]]


def test_append_user_message_false_avoids_duplicate() -> None:
    engine = AgentEngine(
        provider=MockProvider(),
        registry=ToolRegistry(),
        ctx=ToolContext(workspace=Path("."), permissions=PermissionManager(auto_approve_all=True)),
    )
    engine.history = [
        Message(role=Role.SYSTEM, content="sys"),
        Message(role=Role.USER, content="hello"),
    ]
    import asyncio

    asyncio.run(engine.run("hello", append_user_message=False))
    user_msgs = [m for m in engine.history if m.role == Role.USER]
    assert len(user_msgs) == 1


@pytest.mark.asyncio
async def test_model_add_slash_command_saves_and_switches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg = devagentConfig(
        default_model="mock",
        models={"mock": ModelConfig(provider="openai", model="gpt-4o", api_key="old")},
    )
    registry = ToolRegistry()
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    engine = AgentEngine(provider=MockProvider(), registry=registry, ctx=ctx)
    store = SessionStore(db_path=tmp_path / "sessions.db")
    sid = store.create_session(tmp_path, "mock")

    await _handle_slash_command(
        "/model add local openai_compatible qwen2.5-coder - http://localhost:8000/v1",
        engine,
        cfg,
        store,
        sid,
        tmp_path,
    )
    assert "local" in cfg.models
    assert cfg.default_model == "local"
    assert cfg.models["local"].provider == "openai_compatible"
    assert cfg.models["local"].model == "qwen2.5-coder"
    assert cfg.models["local"].api_key is None
    assert cfg.models["local"].base_url == "http://localhost:8000/v1"
    assert (tmp_path / ".devagent" / "config.yaml").is_file()

