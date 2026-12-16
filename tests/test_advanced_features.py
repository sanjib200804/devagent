from pathlib import Path

from devagent.engine.agent import AgentEngine
from devagent.providers.litellm_adapter import MockProvider
from devagent.providers.types import LLMResponse, ToolCall
from devagent.security.permissions import PermissionManager
from devagent.tools import ToolContext, build_default_registry
from devagent.tools.subagent_tool import DelegateSubagentTool


async def test_find_references_and_delegate_subagent(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("def compute():\n    return 1\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("from a import compute\nx = compute()\n", encoding="utf-8")

    reg = build_default_registry()
    provider = MockProvider(responses=[LLMResponse(content="Subagent done.", finish_reason="stop")])
    reg.register(DelegateSubagentTool(provider, reg))

    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    refs = await reg.execute("find_references", {"symbol": "compute"}, ctx)
    assert not refs.is_error
    assert "a.py:1" in refs.content
    assert "b.py:2" in refs.content

    sub = await reg.execute(
        "delegate_subagent",
        {"role": "explorer", "task": "Inspect a.py"},
        ctx,
    )
    assert not sub.is_error
    assert "Subagent done." in sub.content


async def test_agent_auto_checkpoints_before_edit(tmp_path: Path) -> None:
    (tmp_path / "f.py").write_text("x = 1\n", encoding="utf-8")
    provider = MockProvider(
        responses=[
            LLMResponse(
                content=None,
                tool_calls=[
                    ToolCall(
                        id="1",
                        name="edit_file",
                        arguments={"path": "f.py", "old_text": "x = 1", "new_text": "x = 2"},
                    )
                ],
            ),
            LLMResponse(content="Edited.", finish_reason="stop"),
        ]
    )
    reg = build_default_registry()
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    engine = AgentEngine(provider=provider, registry=reg, ctx=ctx)
    await engine.run("Change x to 2")
    assert (tmp_path / "f.py").read_text(encoding="utf-8") == "x = 2\n"

    restored = engine.checkpoints.undo_last()
    assert len(restored) == 1
    assert (tmp_path / "f.py").read_text(encoding="utf-8") == "x = 1\n"
