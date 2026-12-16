from pathlib import Path

from devagent.context.manager import TaskState
from devagent.memory.project_memory import ProjectMemory
from devagent.security.permissions import PermissionManager
from devagent.tools import ToolContext, build_default_registry


async def test_build_repo_map(tmp_path: Path) -> None:
    (tmp_path / "main.py").write_text("print('hi')\n", encoding="utf-8")
    (tmp_path / "utils.py").write_text("def x(): pass\n", encoding="utf-8")
    (tmp_path / "test_utils.py").write_text("def test_x(): pass\n", encoding="utf-8")

    reg = build_default_registry()
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    res = await reg.execute("build_repo_map", {}, ctx)
    assert not res.is_error
    assert "main.py" in res.content
    assert "test_utils.py" in res.content
    assert "utils.py" in res.content


def test_task_state_and_project_memory(tmp_path: Path) -> None:
    ts = TaskState(goal="Fix auth bug")
    ts.record_modified("auth.py")
    assert "Fix auth bug" in ts.summary()
    assert "auth.py" in ts.summary()

    pm = ProjectMemory(tmp_path)
    pm.add("conventions", "Use pytest for all tests")
    pm2 = ProjectMemory(tmp_path)
    assert "Use pytest for all tests" in pm2.render()
