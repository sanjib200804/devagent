"""Tests for OrchestrateTasksTool and isolated per-subagent context windows."""

from pathlib import Path

from devagent.providers.litellm_adapter import MockProvider
from devagent.providers.types import LLMResponse
from devagent.security.permissions import PermissionManager
from devagent.tools.base import ToolContext, ToolRegistry
from devagent.tools.subagent_tool import (
    OrchestratedSubtask,
    OrchestrateTasksArgs,
    OrchestrateTasksTool,
)


def _ctx(tmp_path: Path) -> ToolContext:
    return ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))


async def test_orchestrate_tasks_isolated_contexts_and_summary(tmp_path: Path) -> None:
    provider = MockProvider(
        responses=[
            LLMResponse(content="Backend Express API ready.", finish_reason="stop"),
            LLMResponse(content="React frontend ready.", finish_reason="stop"),
            LLMResponse(content="Integration tests passed.", finish_reason="stop"),
        ]
    )
    tool = OrchestrateTasksTool(provider, ToolRegistry())
    args = OrchestrateTasksArgs(
        tasks=[
            OrchestratedSubtask(
                id="backend",
                role="coder",
                task="Build Express API SECRET_BACKEND_MARKER",
                owned_files=["backend/"],
            ),
            OrchestratedSubtask(
                id="frontend",
                role="coder",
                task="Build React UI SECRET_FRONTEND_MARKER",
                owned_files=["frontend/"],
            ),
            OrchestratedSubtask(
                id="tests",
                role="tester",
                task="Run integration tests",
                depends_on=["backend", "frontend"],
                owned_files=["tests/"],
            ),
        ]
    )
    out = await tool.run(args, _ctx(tmp_path))
    assert not out.is_error
    assert "[OK] backend" in out.content
    assert "[OK] frontend" in out.content
    assert "[OK] tests" in out.content
    assert "isolated contexts" in out.content

    # Each subagent received its own fresh context (system + single user task)
    assert len(provider.calls) == 3
    for call_msgs in provider.calls:
        assert len(call_msgs) == 2

    # Sibling parallel subagents must not see each other's prompts
    call_texts = [m[1].content or "" for m in provider.calls]
    assert not any("SECRET_BACKEND_MARKER" in t and "SECRET_FRONTEND_MARKER" in t for t in call_texts)


async def test_orchestrate_tasks_rejects_overlapping_owned_files(tmp_path: Path) -> None:
    tool = OrchestrateTasksTool(MockProvider([]), ToolRegistry())
    args = OrchestrateTasksArgs(
        tasks=[
            OrchestratedSubtask(id="a", role="coder", task="Edit app", owned_files=["src/app.js"]),
            OrchestratedSubtask(id="b", role="coder", task="Edit app too", owned_files=["src/app.js"]),
        ]
    )
    out = await tool.run(args, _ctx(tmp_path))
    assert out.is_error
    assert "File ownership conflict" in out.content
