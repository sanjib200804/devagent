from pathlib import Path

import pytest

from devagent.security.boundaries import (
    SecurityError,
    redact_secrets,
    resolve_workspace_path,
    validate_command,
)
from devagent.security.permissions import PermissionCategory, PermissionManager
from devagent.tools.file_edit import compute_sha256, edit_file_lines, edit_file_targeted


def test_workspace_boundary_blocks_traversal(tmp_path: Path) -> None:
    with pytest.raises(SecurityError):
        resolve_workspace_path(tmp_path, "../outside.txt")


def test_redact_secrets() -> None:
    text = "Using key sk-ant-1234567890abcdefghij123456 and api_key=my_super_secret_1234"
    redacted = redact_secrets(text)
    assert "sk-ant-1234567890" not in redacted
    assert "my_super_secret_1234" not in redacted
    assert "[REDACTED]" in redacted


def test_validate_command() -> None:
    ok, _ = validate_command("pytest -q")
    assert ok
    bad, reason = validate_command("rm -rf /")
    assert not bad
    assert "Blocked" in reason


async def test_permission_manager() -> None:
    pm = PermissionManager(auto_approve_read=True, auto_approve_all=False)
    assert await pm.check(PermissionCategory.READ, "read_file", "read a.py")
    assert not await pm.check(PermissionCategory.WRITE, "write_file", "write a.py")
    pm.grant_category(PermissionCategory.WRITE)
    assert await pm.check(PermissionCategory.WRITE, "write_file", "write a.py")


def test_targeted_and_line_edit(tmp_path: Path) -> None:
    target = tmp_path / "app.py"
    target.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    h = compute_sha256(target.read_text(encoding="utf-8"))

    diff, h2 = edit_file_targeted(tmp_path, "app.py", "return a - b", "return a + b", expected_hash=h)
    assert "-    return a - b" in diff
    assert "+    return a + b" in diff

    with pytest.raises(RuntimeError, match="Concurrent modification"):
        edit_file_targeted(tmp_path, "app.py", "a + b", "a * b", expected_hash=h)

    with pytest.raises(ValueError, match="SyntaxError"):
        edit_file_lines(tmp_path, "app.py", 2, 2, "    return (a +", expected_hash=h2)
