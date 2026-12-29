from pathlib import Path

from devagent.engine.agent import AgentEngine
from devagent.engine.scheduler import ToolScheduler
from devagent.providers.litellm_adapter import MockProvider
from devagent.providers.types import LLMResponse, Role, ToolCall
from devagent.security.permissions import PermissionManager
from devagent.tools import ToolContext, build_default_registry


async def test_multi_tool_single_turn_and_dedup(tmp_path: Path) -> None:
    (tmp_path / "f1.txt").write_text("one", encoding="utf-8")
    reg = build_default_registry()
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    scheduler = ToolScheduler(reg)

    # Duplicate read-only calls + duplicate IDs + write + read-after-write in one turn
    calls = [
        ToolCall(id="dup", name="read_file", arguments={"path": "f1.txt"}),
        ToolCall(id="dup", name="read_file", arguments={"path": "f1.txt"}),
        ToolCall(id="w1", name="write_file", arguments={"path": "f2.txt", "content": "two"}),
        ToolCall(id="r2", name="read_file", arguments={"path": "f2.txt"}),
    ]
    results = await scheduler.execute_batch(calls, ctx)
    assert len(results) == 4
    assert "one" in results[0].content
    assert "one" in results[1].content
    assert not results[2].is_error
    assert "two" in results[3].content


async def test_loop_detection_preserves_tool_call_ids(tmp_path: Path) -> None:
    repeated = LLMResponse(
        content=None,
        tool_calls=[ToolCall(id="tc_loop", name="list_directory", arguments={"path": "."})],
    )
    provider = MockProvider(
        responses=[
            repeated,
            repeated,
            repeated,
            LLMResponse(content="Stopped looping.", finish_reason="stop"),
        ]
    )
    reg = build_default_registry()
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    engine = AgentEngine(provider=provider, registry=reg, ctx=ctx, max_turns=6)
    res = await engine.run("List files")
    assert res.status == "completed"
    assert res.final_text == "Stopped looping."
    # Every assistant message with tool_calls must be followed by matching Role.TOOL messages
    for idx, msg in enumerate(engine.history):
        if msg.role == Role.ASSISTANT and msg.tool_calls:
            next_msg = engine.history[idx + 1]
            assert next_msg.role == Role.TOOL
            assert next_msg.tool_call_id == msg.tool_calls[0].id


async def test_malformed_tool_call_recovery(tmp_path: Path) -> None:
    provider = MockProvider(
        responses=[
            LLMResponse(
                content=None,
                tool_calls=[ToolCall(id="bad1", name="read_file", arguments={"wrong_key": 123})],
            ),
            LLMResponse(content="Recovered from invalid args.", finish_reason="stop"),
        ]
    )
    reg = build_default_registry()
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    engine = AgentEngine(provider=provider, registry=reg, ctx=ctx)
    res = await engine.run("Read file")
    assert res.final_text == "Recovered from invalid args."
    tool_msgs = [m for m in engine.history if m.role == Role.TOOL]
    assert len(tool_msgs) == 1
    assert "Invalid arguments" in tool_msgs[0].content
