"""Tests for granular permissions, enhanced hooks, custom agents, and MCP deferred schemas."""

from __future__ import annotations

from pathlib import Path

import pytest

from devagent.engine.subagents import load_custom_agents
from devagent.hooks.runner import HookRunner
from devagent.security.permissions import PermissionCategory, PermissionManager


@pytest.mark.asyncio
async def test_permission_manager_granular_rules() -> None:
    pm = PermissionManager(
        auto_approve_read=True,
        auto_approve_all=False,
        allow_rules=["execute_command(pytest *)"],
        deny_rules=["edit_file(.env*)"],
        ask_rules=["read_file(.env*)"],
    )
    assert await pm.check(PermissionCategory.EXECUTION, "execute_command", "pytest -q") is True
    assert await pm.check(PermissionCategory.EXECUTION, "execute_command", "rm -rf /tmp") is False
    assert await pm.check(PermissionCategory.WRITE, "edit_file", ".env.local") is False
    # ask_rules overrides auto_approve_read when no callback is set -> returns False
    assert await pm.check(PermissionCategory.READ, "read_file", ".env") is False


@pytest.mark.asyncio
async def test_hook_runner_matcher_and_veto(tmp_path: Path) -> None:
    dev_dir = tmp_path / ".devagent"
    dev_dir.mkdir()
    (dev_dir / "hooks.yaml").write_text(
        "pre_tool:\n"
        "  - command: 'python -c \"import sys; sys.exit(2)\"'\n"
        "    matcher: 'edit_file'\n"
        "  - command: 'python -c \"print(123)\"'\n"
        "    matcher: 'read_file'\n",
        encoding="utf-8",
    )
    runner = HookRunner(tmp_path, trust_workspace=True)
    res_edit = await runner.run_event("pre_tool", payload={"file": "a.py"}, tool_name="edit_file")
    assert len(res_edit) == 1
    assert runner.is_vetoed(res_edit) is True

    res_read = await runner.run_event("pre_tool", tool_name="read_file")
    assert len(res_read) == 1
    assert runner.is_vetoed(res_read) is False
    assert res_read[0][1] == "123"


def test_load_custom_agents(tmp_path: Path) -> None:
    agents_dir = tmp_path / ".devagent" / "agents"
    agents_dir.mkdir(parents=True)
    (agents_dir / "auditor.md").write_text(
        "---\nread_only: true\n---\nYou are a strict security auditor.\n",
        encoding="utf-8",
    )
    loaded = load_custom_agents(tmp_path)
    assert "auditor" in loaded
    prompt, read_only = loaded["auditor"]
    assert read_only is True
    assert "strict security auditor" in prompt


@pytest.mark.asyncio
async def test_sandbox_modes() -> None:
    ro = PermissionManager(sandbox_mode="read-only", auto_approve_all=True)
    assert await ro.check(PermissionCategory.READ, "read_file", "a.py") is True
    assert await ro.check(PermissionCategory.WRITE, "edit_file", "a.py") is False
    assert await ro.check(PermissionCategory.EXECUTION, "execute_command", "ls") is False

    full = PermissionManager(sandbox_mode="danger-full-access", auto_approve_all=False)
    assert await full.check(PermissionCategory.WRITE, "edit_file", "a.py") is True
    assert await full.check(PermissionCategory.EXECUTION, "execute_command", "ls") is True


def test_keyring_store_env_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    from devagent.security.keyring_store import get_secret

    monkeypatch.setenv("DEVAGENT_TEST_KEY", "secret-123")
    assert get_secret("DEVAGENT_TEST_KEY") == "secret-123"


def test_os_sandbox_wrapper(tmp_path: Path) -> None:
    from devagent.security.os_sandbox import wrap_sandboxed_command

    argv = wrap_sandboxed_command("echo hi", tmp_path, "read-only")
    assert isinstance(argv, list) and len(argv) >= 2


@pytest.mark.asyncio
async def test_parallel_specialists_runs_multiple_agents(tmp_path: Path) -> None:
    from devagent.engine.subagents import run_parallel_specialists
    from devagent.providers.types import LLMResponse, ProviderCapabilities, TokenUsage
    from devagent.tools.base import ToolContext, ToolRegistry

    class FakeProvider:
        capabilities = ProviderCapabilities()

        async def complete(self, *args: object, **kwargs: object) -> LLMResponse:
            return LLMResponse(text="done", tool_calls=[], usage=TokenUsage())

    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    results = await run_parallel_specialists(
        [("explorer", "t1"), ("explorer", "t2"), ("explorer", "t3")],
        FakeProvider(),  # type: ignore[arg-type]
        ToolRegistry(),
        ctx,
        use_worktree=False,
    )
    assert len(results) == 3
    assert all(isinstance(r.final_text, str) for r in results)


def test_auto_memory_lifecycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from devagent.memory.project_memory import AutoMemory

    mem = AutoMemory(tmp_path, base_dir=tmp_path / "mem_root")
    mem.append("Use pytest for testing")
    mem.append("Use pytest for testing")  # deduplicated
    assert "Use pytest for testing" in mem.load_context()

    monkeypatch.setenv("DEVAGENT_DISABLE_AUTO_MEMORY", "1")
    assert mem.load_context() == ""
    monkeypatch.delenv("DEVAGENT_DISABLE_AUTO_MEMORY")

    mem.clear()
    assert mem.load_context() == ""


def test_skill_frontmatter_parsing(tmp_path: Path) -> None:
    from devagent.skills.loader import discover_skills, load_skill

    skill_dir = tmp_path / ".devagent" / "skills" / "deploy-staging"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: deploy-staging\ndescription: Deploy to staging\nallowed-tools: [execute_command, read_file]\n---\n\n# Steps\n1. Run tests\n",
        encoding="utf-8",
    )
    skills = {s.name: s for s in discover_skills(tmp_path)}
    assert "deploy-staging" in skills
    s = skills["deploy-staging"]
    assert s.description == "Deploy to staging"
    assert s.allowed_tools == ["execute_command", "read_file"]
    assert "1. Run tests" in load_skill(s)
