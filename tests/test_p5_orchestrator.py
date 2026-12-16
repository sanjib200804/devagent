from pathlib import Path

import pytest

from devagent.engine.orchestrator import Orchestrator, SubtaskNode
from devagent.providers.litellm_adapter import MockProvider
from devagent.providers.types import LLMResponse
from devagent.security.permissions import PermissionManager
from devagent.tools import ToolContext, build_default_registry


def test_dag_cycle_and_conflict_detection(tmp_path: Path) -> None:
    orch = Orchestrator(
        provider=MockProvider(),
        registry=build_default_registry(),
        ctx=ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True)),
    )
    with pytest.raises(ValueError, match="Circular dependency"):
        orch.validate_dag(
            [
                SubtaskNode(id="a", role="explorer", task="t1", depends_on=["b"]),
                SubtaskNode(id="b", role="explorer", task="t2", depends_on=["a"]),
            ]
        )

    with pytest.raises(ValueError, match="File ownership conflict"):
        orch.check_file_conflicts(
            [
                SubtaskNode(id="c1", role="coder", task="edit", owned_files=["app.py"]),
                SubtaskNode(id="c2", role="coder", task="edit", owned_files=["app.py"]),
            ]
        )


async def test_orchestrator_parallel_and_dependent_dag(tmp_path: Path) -> None:
    provider = MockProvider(
        responses=[
            LLMResponse(content="Explored auth.", finish_reason="stop"),
            LLMResponse(content="Explored db.", finish_reason="stop"),
            LLMResponse(content="Implemented feature.", finish_reason="stop"),
            LLMResponse(content="Reviewed diff.", finish_reason="stop"),
        ]
    )
    orch = Orchestrator(
        provider=provider,
        registry=build_default_registry(),
        ctx=ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True)),
    )
    results = await orch.run_dag(
        [
            SubtaskNode(id="r1", role="explorer", task="Inspect auth"),
            SubtaskNode(id="r2", role="explorer", task="Inspect db"),
            SubtaskNode(id="dev", role="coder", task="Implement", depends_on=["r1", "r2"], owned_files=["api.py"]),
            SubtaskNode(id="rev", role="reviewer", task="Review", depends_on=["dev"]),
        ]
    )
    assert len(results) == 4
    assert all(r.success for r in results.values())
