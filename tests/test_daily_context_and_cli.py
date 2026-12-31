"""Budget, discovery and machine-output behavior for daily coding."""

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from devagent import cli
from devagent.context.manager import ContextManager
from devagent.engine.agent import AgentEngine
from devagent.memory.sessions import SessionStore
from devagent.providers.config import MCPServerConfig, ModelConfig, devagentConfig
from devagent.providers.litellm_adapter import MockProvider
from devagent.providers.types import LLMResponse, Message, Role, TokenUsage, ToolCall
from devagent.security.permissions import PermissionManager
from devagent.tools import ToolContext, build_default_registry
from devagent.tools.base import ToolRegistry
from devagent.tools.context import ReadToolOutputTool


def test_compaction_fits_budget_and_preserves_tool_groups():
    manager = ContextManager(max_context_tokens=1000)
    messages = [Message(role=Role.SYSTEM, content="system"), Message(role=Role.USER, content="Never change the public API.")]
    for i in range(20):
        messages.extend([
            Message(role=Role.ASSISTANT, tool_calls=[ToolCall(id=str(i), name="read_file", arguments={"path": "a.py"})]),
            Message(role=Role.TOOL, tool_call_id=str(i), name="read_file", content=str(i) + "x" * 1000),
        ])
    compacted = manager.compact_messages(messages, tool_schema_tokens=100, reserve_tokens=100)
    assert manager.total_tokens(compacted) + 200 <= 800
    assert "Never change the public API." in str(compacted)
    calls = {tc.id for m in compacted for tc in m.tool_calls}
    assert all(m.tool_call_id in calls for m in compacted if m.role == Role.TOOL)


def test_oversized_requirements_are_not_silently_discarded():
    with pytest.raises(ValueError, match="context budget"):
        ContextManager(max_context_tokens=100).compact_messages([Message(role=Role.USER, content="x" * 1000)])


async def test_bounded_reads_and_output_retrieval(tmp_path):
    (tmp_path / "large.txt").write_text("\n".join(str(i) for i in range(1000)))
    registry = build_default_registry()
    ctx = ToolContext(tmp_path, PermissionManager(auto_approve_all=True))
    read = await registry.execute("read_file", {"path": "large.txt"}, ctx)
    assert "start_line=201" in read.content
    assert "999: " not in read.content
    manager = ContextManager(max_tool_output_chars=100)
    manager.truncate_tool_output("large", "\n".join(str(i) for i in range(1000)))
    registry.register(ReadToolOutputTool(manager))
    result = await registry.execute("read_tool_output", {"tool_call_id": "large", "start_line": 900, "max_lines": 2}, ctx)
    assert result.content == "900: 899\n901: 900"


async def test_discovery_exposes_optional_tools_next_turn(tmp_path):
    class RecordingProvider(MockProvider):
        schemas = []

        async def complete(self, messages, tools=None):
            self.schemas.append({t["function"]["name"] for t in tools})
            return await super().complete(messages, tools)

    provider = RecordingProvider([
        LLMResponse(tool_calls=[ToolCall(id="d", name="discover_tools", arguments={"query": "browser"})]),
        LLMResponse(content="Ready"),
    ])
    engine = AgentEngine(provider, build_default_registry(), ToolContext(tmp_path, PermissionManager(auto_approve_all=True)))
    await engine.run("Fix the application")
    assert "browser_inspect" not in provider.schemas[0]
    assert "browser_inspect" in provider.schemas[1]


@pytest.mark.parametrize("exhausted", [False, True])
async def test_headless_json_and_exit_status(tmp_path, capsys, exhausted):
    config = devagentConfig(default_model="mock", models={"mock": ModelConfig(provider="openai", model="mock")})
    provider = MockProvider([
        LLMResponse(tool_calls=[ToolCall(id="r", name="read_file", arguments={"path": "missing.txt"})])
        if exhausted else LLMResponse(content="Hello"),
    ])
    store = SessionStore(tmp_path / "sessions.db")
    with (patch.object(cli, "load_config", return_value=config),
          patch.object(cli, "LiteLLMAdapter", return_value=provider),
          patch.object(cli, "SessionStore", return_value=store)):
        code = await cli._run_async("test", None, False, None, True, True, tmp_path,
                                    output_format="json", max_turns=1)
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == ("limit_reached" if exhausted else "completed")
    assert code == (1 if exhausted else 0)


async def test_context_failure_stops_before_provider_call(tmp_path):
    provider = MockProvider()
    engine = AgentEngine(provider, ToolRegistry(), ToolContext(tmp_path, PermissionManager()))
    engine.context_mgr.max_context_tokens = 50
    result = await engine.run("x" * 1000)
    assert result.status == "blocked"
    assert not provider.calls


async def test_indexed_search_returns_relevant_source(tmp_path):
    (tmp_path / "auth.py").write_text("def validate_session_token():\n    return True\n")
    result = await build_default_registry().execute("search_code", {"query": "validate_session_token"},
                                                    ToolContext(tmp_path, PermissionManager()))
    assert not result.is_error
    assert "auth.py:1-2" in result.content


async def test_read_only_cli_preserves_workspace_and_skips_hooks_and_mcp(tmp_path):
    workspace = tmp_path / "project"
    config_dir = workspace / ".devagent"
    config_dir.mkdir(parents=True)
    (config_dir / "hooks.yaml").write_text("session_start:\n  - echo hook > hook.txt\n")
    (workspace / "auth.py").write_text("def validate_session_token():\n    return True\n")
    before = {p: p.read_bytes() for p in workspace.rglob("*") if p.is_file()}
    config = devagentConfig(
        default_model="mock", models={"mock": ModelConfig(provider="openai", model="mock")},
        trust_workspace=True, auto_memory=True,
        mcp_servers={"local": MCPServerConfig(command="unused")},
    )
    provider = MockProvider([
        LLMResponse(tool_calls=[
            ToolCall(id="s", name="search_code", arguments={"query": "validate_session_token"}),
            ToolCall(id="l", name="lsp_diagnostics", arguments={}),
        ]),
        LLMResponse(content="Done"),
    ])
    prompt = AsyncMock()
    prompt.prompt_async.side_effect = [
        "!echo changed > shell.txt", "/init", "/memory add note", "/mcp add test cmd",
        "/swarm review", "Search the code", "/exit",
    ]
    with (patch.object(Path, "home", return_value=workspace),
          patch.object(cli, "load_config", return_value=config),
          patch.object(cli, "LiteLLMAdapter", return_value=provider),
          patch.object(cli, "MCPClient") as mcp,
          patch.object(cli, "PromptSession", return_value=prompt)):
        await cli._run_async(None, None, False, None, False, True, workspace, sandbox_mode="read-only")
    mcp.assert_not_called()
    assert "auth.py:1-2" in provider.calls[-1][-2].content
    assert "read-only" in provider.calls[-1][-1].content
    assert {p: p.read_bytes() for p in workspace.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize("initialized", [False, True])
async def test_swarm_returns_to_prompt_before_starting_workers_without_commit(tmp_path, initialized, monkeypatch):
    # A custom pytest base directory may itself be inside the DevAgent checkout.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    if initialized:
        code, output = await cli.run_git(["init"], tmp_path)
        assert code == 0, output
    config = devagentConfig(default_model="mock", models={"mock": ModelConfig(provider="openai", model="mock")})
    prompt = AsyncMock()
    prompt.prompt_async.side_effect = ["/swarm create a task manager", "/exit"]
    with (patch.object(Path, "home", return_value=tmp_path),
          patch.object(cli, "load_config", return_value=config),
          patch.object(cli, "LiteLLMAdapter", return_value=MockProvider()),
          patch.object(cli, "PromptSession", return_value=prompt),
          patch("devagent.engine.subagents.run_parallel_specialists") as workers,
          cli.console.capture() as capture):
        await cli._run_async(None, None, False, None, False, True, tmp_path)
    workers.assert_not_called()
    assert prompt.prompt_async.await_count == 2
    assert not (tmp_path / ".devagent" / "worktrees").exists()
    output = capture.get()
    assert "Running 1 parallel subagents" not in output
    assert ("initial commit" if initialized else "Git repository") in output


async def test_swarm_accepts_committed_repo_from_subfolder(tmp_path):
    for args in (["init"], ["-c", "user.name=Test", "-c", "user.email=test@example.com",
                            "commit", "--allow-empty", "-m", "initial"]):
        code, output = await cli.run_git(args, tmp_path)
        assert code == 0, output
    workspace = tmp_path / "app"
    workspace.mkdir()
    provider = MockProvider([LLMResponse(content="Done")])
    engine = AgentEngine(provider, build_default_registry(), ToolContext(workspace, PermissionManager()))
    with cli.console.capture() as capture:
        result = await cli._handle_slash_command("/swarm review", engine, devagentConfig(), None, "id", workspace)
    assert result == (False, "id")
    assert "Done" in capture.get()
    assert len(provider.calls) == 1


async def test_clear_replaces_saved_session_instead_of_retaining_old_messages(tmp_path):
    config = devagentConfig(default_model="mock", models={"mock": ModelConfig(provider="openai", model="mock")})
    provider = MockProvider([LLMResponse(content="first answer"), LLMResponse(content="second answer")])
    store = SessionStore(tmp_path / "sessions.db")
    prompt = AsyncMock()
    prompt.prompt_async.side_effect = ["first task", "/clear", "second task", "/exit"]
    with (patch.object(cli, "load_config", return_value=config),
          patch.object(cli, "LiteLLMAdapter", return_value=provider),
          patch.object(cli, "SessionStore", return_value=store),
          patch.object(cli, "PromptSession", return_value=prompt)):
        await cli._run_async(None, None, False, None, False, True, tmp_path)
    latest = store.get_latest_session(tmp_path)
    loaded = store.load_messages(latest.id)
    assert "first task" not in str(loaded)
    assert "second task" in str(loaded)


async def test_token_budget_stops_before_another_paid_request(tmp_path):
    provider = MockProvider([LLMResponse(usage=TokenUsage(total_tokens=50), tool_calls=[
        ToolCall(id="r", name="read_file", arguments={"path": "missing.txt"}),
    ])])
    engine = AgentEngine(provider, build_default_registry(), ToolContext(tmp_path, PermissionManager()), max_total_tokens=40)
    result = await engine.run("Inspect")
    assert result.status == "limit_reached"
    assert len(provider.calls) == 1
