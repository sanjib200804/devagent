from pathlib import Path

from devagent.memory.checkpoints import CheckpointManager
from devagent.security.permissions import PermissionCategory, PermissionManager


def test_checkpoint_manager_undo_preserves_unrelated(tmp_path: Path) -> None:
    target = tmp_path / "app.py"
    target.write_text("v1\n", encoding="utf-8")
    new_file = tmp_path / "created.py"

    cm = CheckpointManager()
    cp = cm.begin_turn()
    cp.snapshot(target)
    cp.snapshot(new_file)

    target.write_text("v2\n", encoding="utf-8")
    new_file.write_text("new\n", encoding="utf-8")

    restored = cm.undo_last()
    assert target.read_text(encoding="utf-8") == "v1\n"
    assert not new_file.exists()
    assert len(restored) == 2


async def test_permission_always_grants_category() -> None:
    async def cb(_cat: PermissionCategory, _tool: str, _sum: str) -> str:
        return "always"

    pm = PermissionManager(auto_approve_read=True, auto_approve_all=False, approval_callback=cb)
    assert not pm.auto_approve[PermissionCategory.WRITE]
    assert await pm.check(PermissionCategory.WRITE, "write_file", "write x.py")
    assert pm.auto_approve[PermissionCategory.WRITE]
