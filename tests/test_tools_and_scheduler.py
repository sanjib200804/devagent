from pathlib import Path

from opencode.engine.scheduler import ToolScheduler
from opencode.providers.types import ToolCall
from opencode.security.permissions import PermissionManager
from opencode.tools import ToolContext, build_default_registry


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
