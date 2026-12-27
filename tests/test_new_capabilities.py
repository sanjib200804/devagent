"""Unit tests for newly added competitive capabilities."""

from __future__ import annotations

from pathlib import Path

import pytest

from devagent.context.manager import ContextManager, search_code_fts
from devagent.engine.orchestrator import MessageBoard
from devagent.providers.litellm_adapter import MockProvider
from devagent.providers.types import LLMResponse, Message, Role
from devagent.security.os_sandbox import wrap_sandboxed_command
from devagent.security.permissions import PermissionManager
from devagent.tools.base import ToolContext
from devagent.tools.browser import BrowserInspectArgs, BrowserInspectTool


async def test_search_code_fts(tmp_path: Path) -> None:
    (tmp_path / "auth.py").write_text("def verify_jwt_token(token):\n    return True\n", encoding="utf-8")
    (tmp_path / "math_utils.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    hits = search_code_fts(tmp_path, "verify_jwt_token")
    assert "auth.py" in hits


async def test_compact_messages_async_with_mock_provider() -> None:
    cm = ContextManager(max_context_tokens=200)
    msgs = [Message(role=Role.SYSTEM, content="sys")] + [
        Message(role=Role.USER, content="x" * 300) for _ in range(10)
    ]
    provider = MockProvider(responses=[LLMResponse(content="Preserved decisions: use pytest.")])
    compacted = await cm.compact_messages_async(msgs, provider=provider)
    assert len(compacted) < len(msgs)
    assert any("Preserved decisions: use pytest." in (m.content or "") for m in compacted)


async def test_message_board_peer_and_broadcast() -> None:
    board = MessageBoard()
    await board.post("planner", "coder", "Implement auth.py")
    await board.post("reviewer", "*", "Check type hints")
    coder_msgs = await board.read_for("coder")
    assert ("planner", "Implement auth.py") in coder_msgs
    assert ("reviewer", "Check type hints") in coder_msgs


async def test_browser_inspect_handles_missing_playwright(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import builtins

    real_import = builtins.__import__

    def fake_import(name: str, *args: object, **kwargs: object):
        if name.startswith("playwright"):
            raise ImportError("no playwright")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    tool = BrowserInspectTool()
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    out = await tool.run(BrowserInspectArgs(url="https://example.com"), ctx)
    assert out.is_error
    assert "Playwright is not installed" in out.content


def test_windows_read_only_sandbox_flags(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from devagent.security.os_sandbox import is_sandbox_supported, sandbox_status

    monkeypatch.setattr("sys.platform", "win32")
    monkeypatch.setattr("shutil.which", lambda _cmd: None)
    argv = wrap_sandboxed_command("Get-ChildItem", tmp_path, sandbox_mode="read-only")
    assert "Restricted" in argv
    assert "-NonInteractive" in argv
    assert is_sandbox_supported() is False
    assert sandbox_status() == "degraded:win32-no-os-sandbox"


def test_windows_docker_sandbox_enforced(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from devagent.security.os_sandbox import is_sandbox_supported, sandbox_status

    monkeypatch.setattr("sys.platform", "win32")
    monkeypatch.setattr("shutil.which", lambda cmd: "docker.exe" if cmd == "docker" else None)
    monkeypatch.setattr("devagent.security.os_sandbox.check_docker_daemon", lambda: True)
    argv = wrap_sandboxed_command("ls", tmp_path, sandbox_mode="read-only")
    assert argv[0] == "docker"
    assert "--network" in argv and "none" in argv
    assert is_sandbox_supported() is True
    assert sandbox_status() == "enforced:docker"


async def test_browser_inspect_live_data_url(tmp_path: Path) -> None:
    pytest.importorskip("playwright.async_api")
    tool = BrowserInspectTool()
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    out = await tool.run(
        BrowserInspectArgs(
            url="data:text/html,<title>Demo</title><body><h1 id='h'>Hello</h1></body>",
            selector="#h",
            screenshot_path="shot.png",
        ),
        ctx,
    )
    assert not out.is_error
    assert "Title: Demo" in out.content
    assert "Hello" in out.content
    assert (tmp_path / "shot.png").is_file()


def test_mcp_parse_sse_json() -> None:
    from devagent.mcp.client import MCPClient

    sse_body = 'event: message\ndata: {"jsonrpc": "2.0", "id": 1, "result": {"tools": [{"name": "ping"}]}}\n\n'
    parsed = MCPClient._parse_sse_json(sse_body)
    assert parsed["result"]["tools"][0]["name"] == "ping"


def test_compact_oversized_single_message() -> None:
    cm = ContextManager(max_context_tokens=200)
    msgs = [
        Message(role=Role.SYSTEM, content="sys"),
        Message(role=Role.USER, content="x" * 5000),
    ]
    compacted = cm.compact_messages(msgs)
    assert cm.total_tokens(compacted) < cm.total_tokens(msgs)


async def test_scheduler_partial_parallel_failure_preserves_success(tmp_path: Path) -> None:
    from devagent.engine.scheduler import ToolScheduler
    from devagent.providers.types import ToolCall
    from devagent.tools import build_default_registry

    (tmp_path / "ok.txt").write_text("hello", encoding="utf-8")
    reg = build_default_registry()
    sched = ToolScheduler(reg)
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    res = await sched.execute_batch(
        [
            ToolCall(id="c1", name="read_file", arguments={"path": "ok.txt"}),
            ToolCall(id="c2", name="read_file", arguments={"path": "missing.txt"}),
        ],
        ctx,
    )
    assert [r.tool_call_id for r in res] == ["c1", "c2"]
    assert not res[0].is_error and "hello" in res[0].content
    assert res[1].is_error


def test_analyze_impact_finds_callers(tmp_path: Path) -> None:
    from devagent.tools.intelligence import analyze_impact

    (tmp_path / "core.py").write_text("def compute_hash():\n    return 1\n", encoding="utf-8")
    (tmp_path / "test_core.py").write_text("from core import compute_hash\n", encoding="utf-8")
    (tmp_path / "unrelated.py").write_text("x = 42\n", encoding="utf-8")
    impacted = analyze_impact(tmp_path, "compute_hash")
    assert impacted == ["core.py", "test_core.py"]


def test_render_diff_preview_handles_empty_and_diff() -> None:
    from devagent.ui.terminal import render_diff_preview

    render_diff_preview("")
    render_diff_preview("--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a=1\n+a=2\n")


def test_route_model_for_role() -> None:
    from devagent.providers.config import ModelConfig, devagentConfig, route_model_for_role

    cfg = devagentConfig(
        default_model="main",
        models={
            "main": ModelConfig(provider="anthropic", model="claude-sonnet"),
            "flash": ModelConfig(provider="gemini", model="gemini-flash"),
        },
    )
    alias, _ = route_model_for_role(cfg, "explorer")
    assert alias == "flash"
    alias_coder, _ = route_model_for_role(cfg, "coder")
    assert alias_coder == "main"


def test_incremental_code_index(tmp_path: Path) -> None:
    from devagent.context.manager import IncrementalCodeIndex

    (tmp_path / "app.py").write_text("def handle_webhook():\n    pass\n", encoding="utf-8")
    idx = IncrementalCodeIndex(tmp_path)
    assert idx.refresh() == 1
    assert idx.refresh() == 0  # unchanged
    assert "app.py" in idx.search("handle_webhook")


def test_apply_selected_hunks() -> None:
    from devagent.tools.file_edit import apply_selected_hunks

    orig = "a = 1\nb = 2\nc = 3\n"
    upd = "a = 10\nb = 2\nc = 30\n"
    # Accept only hunk 0 (a = 10), reject hunk 1 (c = 30)
    res = apply_selected_hunks(orig, upd, accepted_indices={0})
    assert res == "a = 10\nb = 2\nc = 3\n"


async def test_max_budget_usd_stops_cleanly(tmp_path: Path) -> None:
    from devagent.engine.agent import AgentEngine
    from devagent.providers.types import TokenUsage
    from devagent.tools import build_default_registry

    provider = MockProvider(
        responses=[
            LLMResponse(
                content="Step 1",
                usage=TokenUsage(prompt_tokens=100, completion_tokens=50, total_tokens=150, estimated_cost_usd=0.60),
            ),
            LLMResponse(content="Step 2"),
        ]
    )
    engine = AgentEngine(
        provider=provider,
        registry=build_default_registry(),
        ctx=ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True)),
        max_budget_usd=0.50,
    )
    engine.total_usage.estimated_cost_usd = 0.50
    res = await engine.run("hello")
    assert "reached max budget ($0.50)" in res.final_text


async def test_race_specialists_returns_winner(tmp_path: Path) -> None:
    from devagent.engine.subagents import race_specialists
    from devagent.tools import build_default_registry

    provider = MockProvider(responses=[LLMResponse(content="Winner output"), LLMResponse(content="Second output")])
    res = await race_specialists(
        role_name="explorer",
        task="Inspect",
        provider=provider,
        registry=build_default_registry(),
        ctx=ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True)),
        n=2,
        use_worktree=False,
    )
    assert not res.cancelled
    assert res.final_text in ("Winner output", "Second output")
