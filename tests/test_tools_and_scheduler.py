from pathlib import Path

from devagent.engine.scheduler import ToolScheduler
from devagent.providers.types import ToolCall
from devagent.security.permissions import PermissionManager
from devagent.tools import ToolContext, build_default_registry


async def test_parallel_and_sequential_scheduler(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("alpha", encoding="utf-8")
    (tmp_path / "b.txt").write_text("beta", encoding="utf-8")

    reg = build_default_registry()
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    scheduler = ToolScheduler(reg)

    calls = [
        ToolCall(id="1", name="read_file", arguments={"path": "a.txt"}),
        ToolCall(id="2", name="read_file", arguments={"path": "b.txt"}),
        ToolCall(id="3", name="write_file", arguments={"path": "c.txt", "content": "gamma"}),
        ToolCall(id="4", name="read_file", arguments={"path": "c.txt"}),
    ]
    results = await scheduler.execute_batch(calls, ctx)
    assert len(results) == 4
    assert "alpha" in results[0].content
    assert "beta" in results[1].content
    assert not results[2].is_error
    assert "gamma" in results[3].content


async def test_execute_python_and_git_status(tmp_path: Path) -> None:
    reg = build_default_registry()
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    res = await reg.execute("execute_python", {"code": "print(2 + 2)"}, ctx)
    assert not res.is_error
    assert "4" in res.content


async def test_conflict_aware_parallel_waves_and_barriers(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("alpha", encoding="utf-8")
    reg = build_default_registry()
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    scheduler = ToolScheduler(reg, max_concurrency=4)

    calls = [
        ToolCall(id="1", name="read_file", arguments={"path": "a.txt"}),
        ToolCall(id="2", name="write_file", arguments={"path": "b.txt", "content": "beta"}),
        ToolCall(id="3", name="write_file", arguments={"path": "c.txt", "content": "gamma"}),
        ToolCall(id="4", name="read_file", arguments={"path": "a.txt"}),  # deduped in wave 1
        ToolCall(id="5", name="read_file", arguments={"path": "b.txt"}),  # waits for write b.txt
        ToolCall(id="6", name="execute_command", arguments={"command": "echo hi"}),  # barrier
    ]
    waves = scheduler.plan_waves(calls)
    assert waves == [[0, 1, 2, 3], [4], [5]]

    results = await scheduler.execute_batch(calls, ctx)
    assert [r.tool_call_id for r in results] == ["1", "2", "3", "4", "5", "6"]
    assert "alpha" in results[0].content
    assert "alpha" in results[3].content
    assert "beta" in results[4].content
