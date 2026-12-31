"""Behavioral tests for permissions, recovery and worker cancellation."""

import asyncio
from unittest.mock import patch

import pytest

from devagent.engine.agent import AgentEngine, AgentResult
from devagent.engine.orchestrator import Orchestrator, SubtaskNode
from devagent.memory.sessions import SessionStore
from devagent.providers.litellm_adapter import MockProvider
from devagent.providers.types import LLMResponse, Message, Role, ToolCall
from devagent.security.permissions import PermissionManager
from devagent.tools import ToolContext, build_default_registry


@pytest.mark.parametrize("path", ["protected.txt", "./protected.txt", "sub/../protected.txt"])
async def test_patch_and_move_obey_all_target_rules(tmp_path, path):
    (tmp_path / "protected.txt").write_text("original")
    reg = build_default_registry()
    ctx = ToolContext(tmp_path, PermissionManager(auto_approve_all=True, deny_rules=[
        "apply_patch(protected.txt)", "move_file(protected.txt)",
    ]))
    result = await reg.execute("apply_patch", {"hunks": [
        {"path": path, "old_text": "original", "new_text": "changed"},
    ]}, ctx)
    assert result.is_error
    (tmp_path / "other.txt").write_text("other")
    result = await reg.execute("move_file", {"source": "other.txt", "destination": "protected.txt"}, ctx)
    assert result.is_error
    assert (tmp_path / "protected.txt").read_text() == "original"


async def test_undo_protects_human_edits_and_retains_checkpoint(tmp_path):
    target = tmp_path / "a.txt"
    target.write_text("before")
    provider = MockProvider([
        LLMResponse(tool_calls=[ToolCall(id="w", name="write_file", arguments={"path": "a.txt", "content": "agent"})]),
        LLMResponse(content="Done"),
    ])
    engine = AgentEngine(provider, build_default_registry(), ToolContext(tmp_path, PermissionManager(auto_approve_all=True)))
    await engine.run("edit")
    target.write_text("human")
    with pytest.raises(RuntimeError, match="changed after"):
        engine.checkpoints.undo_last()
    assert target.read_text() == "human"
    target.write_text("agent")
    assert engine.checkpoints.undo_last()
    assert target.read_text() == "before"


async def test_denied_edit_cannot_undo_human_change(tmp_path):
    target = tmp_path / "a.txt"
    target.write_text("before")
    provider = MockProvider([
        LLMResponse(tool_calls=[ToolCall(id="w", name="write_file", arguments={"path": "a.txt", "content": "agent"})]),
        LLMResponse(content="Denied"),
    ])
    engine = AgentEngine(provider, build_default_registry(), ToolContext(tmp_path, PermissionManager(deny_rules=["write_file"])))
    await engine.run("edit")
    target.write_text("human")
    assert engine.checkpoints.undo_last() == []
    assert target.read_text() == "human"


async def test_orchestrator_enforces_actual_ownership(tmp_path):
    provider = MockProvider([
        LLMResponse(tool_calls=[ToolCall(id="w", name="write_file", arguments={"path": "unowned.txt", "content": "bad"})]),
        LLMResponse(content="Blocked"),
    ])
    orch = Orchestrator(provider, build_default_registry(), ToolContext(tmp_path, PermissionManager(auto_approve_all=True)))
    await orch.run_dag([SubtaskNode(id="worker", role="coder", task="edit", owned_files=["owned.txt"])])
    assert not (tmp_path / "unowned.txt").exists()
    assert any("owned_files" in (m.content or "") for m in provider.calls[-1])


async def test_orchestrator_cancellation_joins_workers(tmp_path):
    cancelled = asyncio.Event()
    started = asyncio.Event()

    async def worker(**kwargs):
        started.set()
        try:
            await asyncio.sleep(10)
        finally:
            cancelled.set()
        return AgentResult(final_text="done", turns=1)

    orch = Orchestrator(MockProvider(), build_default_registry(), ToolContext(tmp_path, PermissionManager()))
    with patch("devagent.engine.orchestrator.run_specialist", side_effect=worker):
        task = asyncio.create_task(orch.run_dag([SubtaskNode(id="w", role="coder", task="wait")]))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert cancelled.is_set()


def test_sessions_redact_nested_tool_arguments(tmp_path):
    store = SessionStore(tmp_path / "sessions.db")
    sid = store.create_session(tmp_path, "test")
    secret = "sk-" + "X" * 25
    message = Message(role=Role.ASSISTANT, tool_calls=[ToolCall(
        id="w", name="write_file", arguments={"path": "config.json", "content": secret,
                                                "nested": {"api_key": "nonstandard-short-key"}})])
    for persist in (store.save_messages, store.append_messages):
        persist(sid, [message])
        assert secret not in str(store.load_messages(sid))
        assert "nonstandard-short-key" not in str(store.load_messages(sid))


async def test_read_only_blocks_browser_before_execution(tmp_path):
    result = await build_default_registry().execute("browser_inspect", {
        "url": "http://localhost", "screenshot_path": "changed.png",
    }, ToolContext(tmp_path, PermissionManager(auto_approve_all=True, sandbox_mode="read-only")))
    assert result.is_error
    assert "read-only" in result.content


async def test_read_only_git_status_does_not_refresh_index(tmp_path):
    from devagent.tools.git_tools import run_git

    assert (await run_git(["init"], tmp_path))[0] == 0
    source = tmp_path / "tracked.txt"
    source.write_text("tracked")
    assert (await run_git(["add", "tracked.txt"], tmp_path))[0] == 0
    index = tmp_path / ".git" / "index"
    before = index.read_bytes()
    source.touch()
    ctx = ToolContext(tmp_path, PermissionManager(sandbox_mode="read-only"))
    result = await build_default_registry().execute("git_status", {}, ctx)
    assert not result.is_error
    assert "tracked.txt" in result.content
    assert index.read_bytes() == before


@pytest.mark.parametrize("commit_changes", [False, True])
async def test_worktrees_preserve_committed_changes_and_remove_clean_runs(tmp_path, commit_changes):
    from devagent.engine.subagents import run_specialist
    from devagent.tools.git_tools import run_git

    for args in (["init"], ["config", "user.name", "Test"], ["config", "user.email", "test@example.com"]):
        code, output = await run_git(args, tmp_path)
        assert code == 0, output
    (tmp_path / "a.txt").write_text("before")
    await run_git(["add", "a.txt"], tmp_path)
    code, output = await run_git(["commit", "-m", "initial"], tmp_path)
    assert code == 0, output
    responses = []
    if commit_changes:
        responses.extend([
            LLMResponse(tool_calls=[ToolCall(id="w", name="write_file", arguments={"path": "a.txt", "content": "after"})]),
            LLMResponse(tool_calls=[ToolCall(id="c", name="execute_command", arguments={"command": "git commit -am changed"})]),
        ])
    responses.append(LLMResponse(content="Done"))
    result = await run_specialist("coder", "Work", MockProvider(responses), build_default_registry(),
                                  ToolContext(tmp_path, PermissionManager(auto_approve_all=True)), use_worktree=True)
    worktrees = list((tmp_path / ".devagent" / "worktrees").iterdir())
    assert len(worktrees) == int(commit_changes)
    if commit_changes:
        assert "Worktree preserved" in result.final_text
        assert (worktrees[0] / "a.txt").read_text() == "after"
