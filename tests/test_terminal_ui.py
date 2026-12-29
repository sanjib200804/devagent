"""Presentation contracts: safe tool logs, intact streamed code, and plain output."""

import asyncio
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from rich.console import Console

from devagent.providers.types import TokenUsage, ToolCall
from devagent.security.permissions import PermissionCategory
from devagent.ui import terminal


@pytest.fixture
def captured_ui(monkeypatch):
    diagnostics, response = StringIO(), StringIO()
    monkeypatch.setattr(terminal, "console", Console(file=diagnostics, width=64, color_system=None, theme=terminal.THEME))
    monkeypatch.setattr(terminal, "response_console", Console(file=response, width=64, color_system=None, theme=terminal.THEME))
    return diagnostics, response


def test_banner_wraps_and_keeps_paths_literal(captured_ui):
    diagnostics, _ = captured_ui
    terminal.render_banner("main", "openai", Path("C:/projects/[important]/long-project-name"), session_id="test-session")
    output = diagnostics.getvalue()
    assert "DEVAGENT" in output
    assert "[important]" in output
    assert "workspace-write" in output
    assert max(map(len, output.splitlines())) <= 64
    assert "\x1b" not in output


def test_streaming_preserves_markdown_and_code_across_chunks(captured_ui):
    _, response = captured_ui
    ui = terminal.TerminalUI()
    chunks = ["# He", "ading\n\n**bo", "ld**\n```python\n", "\tx = 1\n```\n"]
    for chunk in chunks:
        ui.on_text(chunk)
    ui.finish_response()
    assert response.getvalue() == "".join(chunks)


def test_tool_logs_redact_secrets_and_escape_markup_and_controls(captured_ui):
    diagnostics, response = captured_ui
    ui = terminal.TerminalUI()
    key = "sk-" + "X" * 25
    call = ToolCall(id="run", name="execute_command", arguments={"command": f"echo [red] {key}"})
    ui.on_tool_start(call)
    ui.on_tool_end(call, f"[exit_code=1]\n[red] literal \x1b[2J {key}", True)
    output = diagnostics.getvalue()
    assert "FAIL" in output and "[red]" in output
    assert "[REDACTED]" in output
    assert key not in output and "\x1b" not in output
    assert "Bash" not in output
    assert response.getvalue() == ""


def test_successful_checks_show_useful_summary(captured_ui):
    diagnostics, _ = captured_ui
    ui = terminal.TerminalUI()
    call = ToolCall(id="test", name="execute_tests", arguments={})
    ui.on_tool_start(call)
    ui.on_tool_end(call, "[exit_code=0]\n..\n2 passed in 0.1s", False)
    assert "2 passed" in diagnostics.getvalue()
    assert "OK" in diagnostics.getvalue()


def test_finish_task_does_not_repeat_streamed_answer(captured_ui):
    diagnostics, response = captured_ui
    ui = terminal.TerminalUI()
    ui.begin_task()
    ui.on_text("Fixed the issue.")
    ui.finish_task("Fixed the issue.", "completed", TokenUsage(total_tokens=1200))
    assert response.getvalue().count("Fixed the issue.") == 1
    assert "COMPLETED" in diagnostics.getvalue()
    assert "1.2k tokens" in diagnostics.getvalue()


def test_toolbar_and_help_describe_actions(captured_ui):
    diagnostics, _ = captured_ui
    fragments = terminal.prompt_toolbar("plan", "main", 250, 1000, TokenUsage(total_tokens=1200))
    text = "".join(fragment[1] for fragment in fragments)
    assert "PLAN" in text and "25%" in text and "main" in text
    terminal.render_help()
    assert "/rewind" in diagnostics.getvalue()
    assert "Alt+Enter" in diagnostics.getvalue()


async def test_plain_permission_enter_denies_and_displays_full_command(captured_ui, monkeypatch):
    diagnostics, _ = captured_ui
    monkeypatch.setattr(terminal.sys, "stdin", SimpleNamespace(isatty=lambda: False))
    monkeypatch.setattr(terminal.console, "input", lambda *args, **kwargs: "")
    command = "python " + "long-argument " * 30 + "important-tail"
    assert not await terminal.prompt_permission(PermissionCategory.EXECUTION, "execute_command", command)
    assert "important-tail" in diagnostics.getvalue()


async def test_keyboard_permission_defaults_to_deny(captured_ui, monkeypatch):
    captured = []

    class FakeApplication:
        def __init__(self, **kwargs):
            captured.append(kwargs)

        async def run_async(self):
            return "no"

    monkeypatch.setattr(terminal.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(terminal, "Application", FakeApplication)
    assert not await terminal.prompt_permission(PermissionCategory.WRITE, "write_file", "a.py")
    control = captured[0]["layout"].container.content
    text = "".join(part[1] for part in control.text())
    assert "> Deny" in text


async def test_prompt_ctrl_j_inserts_newline_and_enter_submits(tmp_path, captured_ui):
    from prompt_toolkit import PromptSession
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    from devagent import cli
    from devagent.memory.sessions import SessionStore
    from devagent.providers.config import ModelConfig, devagentConfig
    from devagent.providers.litellm_adapter import MockProvider
    from devagent.providers.types import LLMResponse

    called = asyncio.Event()

    class RecordingProvider(MockProvider):
        async def complete(self, messages, tools=None):
            called.set()
            return await super().complete(messages, tools)

    provider = RecordingProvider([LLMResponse(content="Understood")])
    config = devagentConfig(default_model="mock", models={"mock": ModelConfig(provider="openai", model="mock")})
    store = SessionStore(tmp_path / "sessions.db")
    with (create_pipe_input() as pipe,
          patch.object(cli, "load_config", return_value=config),
          patch.object(cli, "LiteLLMAdapter", return_value=provider),
          patch.object(cli, "SessionStore", return_value=store),
          patch.object(cli, "PromptSession", side_effect=lambda **kwargs: PromptSession(input=pipe, output=DummyOutput(), **kwargs))):
        task = asyncio.create_task(cli._run_async(None, None, False, None, False, True, tmp_path))
        try:
            pipe.send_text("first line\nsecond line\r")
            await asyncio.wait_for(called.wait(), timeout=5)
            pipe.send_text("/exit\r")
            assert await asyncio.wait_for(task, timeout=5) == 0
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
    assert provider.calls[0][-1].content == "first line\nsecond line"
