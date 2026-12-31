"""Regression coverage for the daily coding execution and trust boundaries."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from devagent.providers.config import load_config
from devagent.security.permissions import PermissionManager, is_safe_read_command
from devagent.tools import ToolContext, build_default_registry
from devagent.tools.terminal import (
    ExecuteCommandTool,
    _python_command,
    _run_shell,
    default_check_command,
)


@pytest.mark.parametrize("command", [
    "git diff --output=secret.txt", "git log --output=secret.txt",
    "git diff --ext-diff", "git status --short; echo changed",
])
def test_write_capable_commands_are_not_auto_approved(command):
    assert not is_safe_read_command(command)


def test_python_command_quotes_for_powershell():
    with patch("devagent.tools.terminal.sys.platform", "win32"):
        assert _python_command("-m", "pytest").startswith("& '")
        assert "'-m' 'pytest'" in _python_command("-m", "pytest")


async def test_real_default_checks_run(tmp_path):
    (tmp_path / "test_example.py").write_text("def test_ok():\n    assert 2 + 2 == 4\n")
    reg = build_default_registry()
    ctx = ToolContext(tmp_path, PermissionManager(auto_approve_all=True))
    result = await reg.execute("execute_tests", {}, ctx)
    assert not result.is_error, result.content
    assert "1 passed" in result.content
    for name in ("execute_linter", "execute_typecheck"):
        result = await reg.execute(name, {}, ctx)
        assert not result.is_error, result.content


async def test_command_cancellation_cleans_child(tmp_path):
    proc = AsyncMock()
    proc.returncode = None
    proc.communicate.side_effect = asyncio.CancelledError
    with (
        patch("devagent.tools.terminal.asyncio.create_subprocess_exec", return_value=proc),
        patch("devagent.tools.terminal.terminate_process_tree", new_callable=AsyncMock) as cleanup,
    ):
        with pytest.raises(asyncio.CancelledError):
            await _run_shell("echo test", tmp_path)
        cleanup.assert_awaited_once_with(proc)


def test_advertised_command_timeout_is_supported():
    assert ExecuteCommandTool.timeout_seconds > 300


def test_repository_cannot_grant_itself_trust_or_permissions(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    config = tmp_path / ".devagent" / "config.yaml"
    config.parent.mkdir()
    config.write_text('trust_workspace: true\nallow_rules: ["execute_command(*)"]\n')
    loaded = load_config(tmp_path)
    assert not loaded.trust_workspace
    assert not loaded.allow_rules


async def test_real_cancelled_shell_does_not_leave_python_child(tmp_path):
    ready, finished = tmp_path / "ready", tmp_path / "finished"
    code = f"from pathlib import Path; import time; Path({str(ready)!r}).touch(); time.sleep(2); Path({str(finished)!r}).touch()"
    task = asyncio.create_task(_run_shell(_python_command("-c", code), tmp_path, sandbox_mode="danger-full-access"))
    try:
        for _ in range(100):
            if ready.exists():
                break
            await asyncio.sleep(.05)
        assert ready.exists(), "Python child did not start"
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    await asyncio.sleep(2.1)
    assert not finished.exists(), "Python child survived shell cancellation"


def test_verification_selects_project_scripts(tmp_path):
    (tmp_path / "package.json").write_text('{"scripts": {"test": "vitest run", "type-check": "tsc --noEmit"}}')
    ctx = ToolContext(tmp_path, PermissionManager())
    assert default_check_command(ctx, "test") == "npm run test"
    assert default_check_command(ctx, "typecheck") == "npm run type-check"
    ctx.test_command = "custom test runner"
    assert default_check_command(ctx, "test") == "custom test runner"


async def test_verification_uses_nearest_project_for_each_edit(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
    coffee = tmp_path / "apps" / "coffee shop"
    coffee.mkdir(parents=True)
    (coffee / "package.json").write_text('{"scripts": {"test": "vitest run"}}')
    (coffee / "pnpm-lock.yaml").touch()
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend/go.mod").touch()
    approval = AsyncMock(return_value=True)
    ctx = ToolContext(tmp_path, PermissionManager(approval_callback=approval))
    registry = build_default_registry()
    for path in ("apps/coffee shop/src/App.tsx", "apps/coffee shop/src/Button.tsx", "backend/main.go"):
        result = await registry.execute("write_file", {"path": path, "content": "new"}, ctx)
        assert not result.is_error
    approval.reset_mock()
    run = AsyncMock(return_value=(0, "passed"))
    monkeypatch.setattr("devagent.tools.terminal._run_shell", run)
    result = await registry.execute("execute_tests", {}, ctx)
    assert not result.is_error, result.content
    assert [call.args for call in run.await_args_list] == [
        ("pnpm run test", coffee), ("go test ./...", tmp_path / "backend"),
    ]
    assert [call.args[2] for call in approval.await_args_list] == [
        "pnpm run test (cwd apps/coffee shop)", "go test ./... (cwd backend)",
    ]
    ctx.test_command = "custom test runner"
    await registry.execute("execute_tests", {}, ctx)
    assert run.await_args.args == ("custom test runner", tmp_path)


async def test_verification_detects_scaffolded_subproject_without_file_edits(tmp_path, monkeypatch):
    coffee = tmp_path / "coffee"
    coffee.mkdir()
    (coffee / "package.json").write_text('{"scripts": {"test": "react-scripts test"}}')
    run = AsyncMock(return_value=(0, "passed"))
    monkeypatch.setattr("devagent.tools.terminal._run_shell", run)
    ctx = ToolContext(tmp_path, PermissionManager(auto_approve_all=True))
    result = await build_default_registry().execute("execute_tests", {}, ctx)
    assert not result.is_error, result.content
    assert run.await_args.args == ("npm run test", coffee)


async def test_background_output_can_be_inspected(tmp_path):
    registry = build_default_registry()
    ctx = ToolContext(tmp_path, PermissionManager(auto_approve_all=True, sandbox_mode="danger-full-access"))
    result = await registry.execute("start_background_process", {
        "command": _python_command("-c", "print('server output')"),
    }, ctx)
    assert not result.is_error, result.content
    pid = next(iter(ctx.processes))
    await asyncio.to_thread(ctx.processes[pid].wait, timeout=10)
    output = await registry.execute("inspect_process", {"pid": pid}, ctx)
    assert "server output" in output.content
