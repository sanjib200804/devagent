from pathlib import Path

from devagent.context.manager import ContextManager, discover_project_instructions
from devagent.engine.agent import AgentEngine, AgentMode
from devagent.providers.litellm_adapter import MockProvider
from devagent.providers.types import LLMResponse, ToolCall
from devagent.security.permissions import PermissionManager
from devagent.tools import ToolContext, build_default_registry


def test_discover_project_instructions(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("Always use pytest.", encoding="utf-8")
    out = discover_project_instructions(tmp_path)
    assert "Always use pytest." in out


def test_context_truncation() -> None:
    cm = ContextManager(max_tool_output_chars=100)
    big = "x" * 500
    short = cm.truncate_tool_output("tc_1", big)
    assert len(short) < 500
    assert cm.truncated_outputs["tc_1"] == big


async def test_agent_multi_turn_fix_and_verify(tmp_path: Path) -> None:
    (tmp_path / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    provider = MockProvider(
        responses=[
            LLMResponse(
                content="Let me read calc.py",
                tool_calls=[ToolCall(id="1", name="read_file", arguments={"path": "calc.py"})],
            ),
            LLMResponse(
                content="Fixing bug in calc.py",
                tool_calls=[
                    ToolCall(
                        id="2",
                        name="edit_file",
                        arguments={
                            "path": "calc.py",
                            "old_text": "return a - b",
                            "new_text": "return a + b",
                        },
                    )
                ],
            ),
            LLMResponse(content="Fixed add() in calc.py.", finish_reason="stop"),
        ]
    )
    reg = build_default_registry()
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    engine = AgentEngine(provider=provider, registry=reg, ctx=ctx)
    engine.mode = AgentMode.EXECUTION
    result = await engine.run("Fix the bug in calc.py")
    assert result.turns == 3
    assert "Fixed add()" in result.final_text
    assert "return a + b" in (tmp_path / "calc.py").read_text(encoding="utf-8")
