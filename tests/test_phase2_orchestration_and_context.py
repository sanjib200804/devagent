"""Tests for Phase 2 orchestrator and context improvements."""

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from devagent.context.manager import ContextManager, IncrementalCodeIndex, search_code_fts
from devagent.engine.agent import AgentResult
from devagent.engine.orchestrator import Orchestrator, SubtaskNode
from devagent.providers.litellm_adapter import MockProvider
from devagent.providers.types import LLMResponse, Message, Role, ToolCall
from devagent.security.permissions import PermissionManager
from devagent.tools.base import ToolContext, ToolRegistry


def _ctx(tmp_path: Path) -> ToolContext:
    return ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))


def test_file_conflict_detection_normalizes_and_checks_prefixes() -> None:
    nodes_dir = [
        SubtaskNode(id="a", role="coder", task="t1", owned_files=["./src/auth/"]),
        SubtaskNode(id="b", role="coder", task="t2", owned_files=["src/auth/login.py"]),
    ]
    with pytest.raises(ValueError, match="File ownership conflict"):
        Orchestrator.check_file_conflicts(nodes_dir)

    nodes_glob = [
        SubtaskNode(id="a", role="coder", task="t1", owned_files=["src/api/*.py"]),
        SubtaskNode(id="b", role="coder", task="t2", owned_files=["src/api/routes.py"]),
    ]
    with pytest.raises(ValueError, match="File ownership conflict"):
        Orchestrator.check_file_conflicts(nodes_glob)

    nodes_disjoint = [
        SubtaskNode(id="a", role="coder", task="t1", owned_files=["src/auth/"]),
        SubtaskNode(id="b", role="coder", task="t2", owned_files=["src/billing/"]),
    ]
    Orchestrator.check_file_conflicts(nodes_disjoint)


async def test_orchestrator_skips_dependents_on_failure_and_wires_board(tmp_path: Path) -> None:
    orch = Orchestrator(MockProvider([]), ToolRegistry(), _ctx(tmp_path))
    seen_extra_tool_names: list[str] = []

    async def fake_specialist(role_name, task, provider, registry, ctx, extra_tools=None, **kw):
        if extra_tools:
            seen_extra_tool_names.extend(t.name for t in extra_tools)
        if "FAIL_ME" in task:
            return AgentResult(final_text="boom", turns=1, cancelled=True)
        return AgentResult(final_text="ok", turns=1, cancelled=False)

    nodes = [
        SubtaskNode(id="n1", role="explorer", task="FAIL_ME"),
        SubtaskNode(id="n2", role="coder", task="depends on n1", depends_on=["n1"]),
        SubtaskNode(
            id="n3",
            role="reviewer",
            task="continues anyway",
            depends_on=["n1"],
            on_failure="continue",
        ),
    ]
    with patch("devagent.engine.orchestrator.run_specialist", side_effect=fake_specialist):
        results = await orch.run_dag(nodes)

    assert "post_message" in seen_extra_tool_names
    assert "read_messages" in seen_extra_tool_names
    assert results["n1"].success is False
    assert results["n2"].skipped is True
    assert results["n2"].success is False
    assert results["n3"].success is True
    assert results["n3"].skipped is False


async def test_orchestrator_retry_includes_previous_error(tmp_path: Path) -> None:
    orch = Orchestrator(MockProvider([]), ToolRegistry(), _ctx(tmp_path))
    prompts: list[str] = []

    async def flaky_specialist(role_name, task, **kw):
        prompts.append(task)
        if len(prompts) == 1:
            raise RuntimeError("syntax error in module")
        return AgentResult(final_text="fixed", turns=1, cancelled=False)

    with (
        patch("devagent.engine.orchestrator.run_specialist", side_effect=flaky_specialist),
        patch("devagent.engine.orchestrator.asyncio.sleep", new_callable=AsyncMock),
    ):
        results = await orch.run_dag([SubtaskNode(id="n1", role="coder", task="build", max_retries=1)])

    assert results["n1"].success is True
    assert results["n1"].attempts == 2
    assert "syntax error in module" in prompts[1]


def test_persistent_fts_index_and_deleted_file_pruning(tmp_path: Path) -> None:
    f1 = tmp_path / "alpha.py"
    f2 = tmp_path / "beta.py"
    f1.write_text("def quantum_flux(): return 42\n", encoding="utf-8")
    f2.write_text("def unrelated(): return 0\n", encoding="utf-8")

    hits = search_code_fts(tmp_path, "quantum_flux")
    assert hits == ["alpha.py"]
    assert (tmp_path / ".devagent" / "index.db").exists()

    # Delete file and ensure index prunes it
    f1.unlink()
    idx = IncrementalCodeIndex(tmp_path)
    idx.refresh()
    assert idx.search("quantum_flux") == []


def test_total_tokens_includes_tool_calls_and_framing() -> None:
    cm = ContextManager()
    plain = [Message(role=Role.USER, content="hi")]
    with_tc = [
        Message(
            role=Role.ASSISTANT,
            content="",
            tool_calls=[
                ToolCall(
                    id="call_1",
                    name="write_file",
                    arguments={"path": "big.py", "content": "x = 1\n" * 100},
                )
            ],
        )
    ]
    assert cm.total_tokens(plain) >= 5  # framing overhead + content
    assert cm.total_tokens(with_tc) > 100
    assert LLMResponse(content="ok").content == "ok"
