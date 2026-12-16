from pathlib import Path

from typer.testing import CliRunner

from devagent.cli import app
from devagent.engine.agent import AgentEngine
from devagent.providers.litellm_adapter import MockProvider
from devagent.providers.types import LLMResponse, ToolCall
from devagent.security.permissions import PermissionManager
from devagent.tools import ToolContext, build_default_registry


def test_cli_help() -> None:
    runner = CliRunner()
    res = runner.invoke(app, ["--help"])
    assert res.exit_code == 0
    assert "devagent CLI" in res.output


async def test_blackbox_bugfix_and_real_pytest(tmp_path: Path) -> None:
    """Black-box test: agent inspects repo, fixes real bug, and runs real pytest."""
    (tmp_path / "math_utils.py").write_text(
        "def multiply(a: int, b: int) -> int:\n    return a + b\n",
        encoding="utf-8",
    )
    (tmp_path / "test_math.py").write_text(
        "from math_utils import multiply\n\ndef test_multiply():\n    assert multiply(3, 4) == 12\n",
        encoding="utf-8",
    )

    provider = MockProvider(
        responses=[
            LLMResponse(
                content=None,
                tool_calls=[
                    ToolCall(id="1", name="list_directory", arguments={"path": "."}),
                    ToolCall(id="2", name="read_file", arguments={"path": "math_utils.py"}),
                ],
            ),
            LLMResponse(
                content=None,
                tool_calls=[
                    ToolCall(
                        id="3",
                        name="edit_file",
                        arguments={
                            "path": "math_utils.py",
                            "old_text": "return a + b",
                            "new_text": "return a * b",
                        },
                    )
                ],
            ),
            LLMResponse(
                content=None,
                tool_calls=[ToolCall(id="4", name="execute_tests", arguments={})],
            ),
            LLMResponse(content="Bug fixed and verified with pytest.", finish_reason="stop"),
        ]
    )

    reg = build_default_registry()
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    engine = AgentEngine(provider=provider, registry=reg, ctx=ctx)
    res = await engine.run("Find and fix the bug in math_utils.py and run tests.")
    assert res.turns == 4
    assert "Bug fixed" in res.final_text
    assert "return a * b" in (tmp_path / "math_utils.py").read_text(encoding="utf-8")
