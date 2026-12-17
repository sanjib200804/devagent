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
    monkeypatch.setattr("sys.platform", "win32")
    argv = wrap_sandboxed_command("Get-ChildItem", tmp_path, sandbox_mode="read-only")
    assert "Restricted" in argv
    assert "-NonInteractive" in argv
