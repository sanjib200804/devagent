"""Reliable real-file editing engine with atomic writes, hash checks, and diffing."""

from __future__ import annotations

import ast
import difflib
import hashlib
import os
import tempfile
from pathlib import Path

from devagent.security.boundaries import resolve_workspace_path


def compute_sha256(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def atomic_write_text(path: Path, content: str, encoding: str = "utf-8") -> None:
    """Write content atomically via a temporary file in the same directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".devagent_tmp_")
    tmp_path = Path(tmp_name)
    try:
        if path.exists():
            os.chmod(tmp_path, path.stat().st_mode & 0o777)
        with os.fdopen(fd, "w", encoding=encoding, newline="") as f:
            f.write(content)
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def verify_python_syntax(path: Path, content: str) -> str | None:
    """Return syntax error message if path is .py and invalid, else None."""
    if path.suffix != ".py":
        return None
    try:
        ast.parse(content, filename=str(path))
        return None
    except SyntaxError as exc:
        return f"SyntaxError at line {exc.lineno}: {exc.msg}"


def make_diff(old: str, new: str, filename: str) -> str:
    """Generate a unified diff string."""
    diff_lines = difflib.unified_diff(
        old.splitlines(keepends=True),
        new.splitlines(keepends=True),
        fromfile=f"a/{filename}",
        tofile=f"b/{filename}",
    )
    return "".join(diff_lines)


def edit_file_targeted(
    workspace: Path,
    target: str,
    old_text: str,
    new_text: str,
    expected_hash: str | None = None,
) -> tuple[str, str]:
    """Replace exact old_text with new_text, returning (diff, new_hash)."""
    path = resolve_workspace_path(workspace, target)
    if not path.is_file():
        raise FileNotFoundError(f"File not found: {target}")

    original = path.read_text(encoding="utf-8")
    current_hash = compute_sha256(original)
    if expected_hash is not None and current_hash != expected_hash:
        raise RuntimeError(
            f"Concurrent modification detected on {target}: expected {expected_hash[:8]}, got {current_hash[:8]}"
        )

    count = original.count(old_text)
    if count == 0:
        raise ValueError(f"Target text not found in {target}.")
    if count > 1:
        raise ValueError(
            f"Target text matched {count} times in {target}; provide more surrounding context."
        )

    updated = original.replace(old_text, new_text, 1)
    syntax_err = verify_python_syntax(path, updated)
    if syntax_err:
        raise ValueError(f"Edit rejected due to {syntax_err}")

    atomic_write_text(path, updated)
    return make_diff(original, updated, target), compute_sha256(updated)


def edit_file_lines(
    workspace: Path,
    target: str,
    start_line: int,
    end_line: int,
    new_content: str,
    expected_hash: str | None = None,
) -> tuple[str, str]:
    """Replace 1-indexed inclusive line range [start_line, end_line] with new_content."""
    path = resolve_workspace_path(workspace, target)
    if not path.is_file():
        raise FileNotFoundError(f"File not found: {target}")

    original = path.read_text(encoding="utf-8")
    current_hash = compute_sha256(original)
    if expected_hash is not None and current_hash != expected_hash:
        raise RuntimeError(f"Concurrent modification detected on {target}")

    lines = original.splitlines(keepends=True)
    if start_line < 1 or end_line < start_line or end_line > len(lines):
        raise ValueError(f"Invalid line range {start_line}-{end_line} for {len(lines)} lines.")

    replacement_lines = new_content.splitlines(keepends=True)
    if new_content and not new_content.endswith(("\n", "\r\n")):
        replacement_lines[-1] += "\n"

    updated_lines = lines[: start_line - 1] + replacement_lines + lines[end_line:]
    updated = "".join(updated_lines)

    syntax_err = verify_python_syntax(path, updated)
    if syntax_err:
        raise ValueError(f"Edit rejected due to {syntax_err}")

    atomic_write_text(path, updated)
    return make_diff(original, updated, target), compute_sha256(updated)


def apply_selected_hunks(
    original: str,
    updated: str,
    accepted_indices: set[int] | None = None,
) -> str:
    """Apply only selected difflib opcode hunks (0-based) from `original` to `updated`."""
    if accepted_indices is None:
        return updated
    import difflib

    orig_lines = original.splitlines(keepends=True)
    upd_lines = updated.splitlines(keepends=True)
    sm = difflib.SequenceMatcher(None, orig_lines, upd_lines)
    out: list[str] = []
    hunk_idx = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            out.extend(orig_lines[i1:i2])
        else:
            if hunk_idx in accepted_indices:
                out.extend(upd_lines[j1:j2])
            else:
                out.extend(orig_lines[i1:i2])
            hunk_idx += 1
    return "".join(out)
