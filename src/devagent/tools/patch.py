"""Atomic multi-hunk file patch tool with all-or-nothing rollback."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from pydantic import BaseModel, Field

from devagent.security.boundaries import SecurityError, resolve_workspace_path
from devagent.security.permissions import PermissionCategory
from devagent.tools.base import BaseTool, ToolContext, ToolOutput
from devagent.tools.file_edit import verify_python_syntax


class PatchHunk(BaseModel):
    """A single exact-match replacement hunk targeting a workspace file."""

    path: str = Field(..., description="Workspace-relative file path.")
    old_text: str = Field(..., min_length=1, description="Exact unique text to replace.")
    new_text: str = Field(..., description="Replacement text.")


class ApplyPatchArgs(BaseModel):
    hunks: list[PatchHunk] = Field(
        ...,
        min_length=1,
        description="Ordered list of replacement hunks applied atomically (all-or-nothing).",
    )


class ApplyPatchTool(BaseTool):
    """Validate and apply multiple file edits atomically; writes nothing if any hunk fails."""

    name = "apply_patch"
    description = (
        "Apply one or more exact-match hunks across one or more files atomically. "
        "If any hunk fails to match uniquely, no files are modified."
    )
    args_schema = ApplyPatchArgs
    permission = PermissionCategory.WRITE
    read_only = False

    async def run(self, args: ApplyPatchArgs, ctx: ToolContext) -> ToolOutput:
        staged: dict[Path, str] = {}
        rel_labels: dict[Path, str] = {}
        errors: list[str] = []

        for idx, hunk in enumerate(args.hunks, start=1):
            try:
                target = resolve_workspace_path(ctx.workspace, hunk.path)
            except SecurityError as exc:
                errors.append(f"Hunk #{idx} ({hunk.path}): {exc}")
                continue

            if target not in staged:
                if not target.is_file():
                    errors.append(f"Hunk #{idx} ({hunk.path}): file not found.")
                    continue
                staged[target] = target.read_text(encoding="utf-8")
                rel_labels[target] = hunk.path

            content = staged[target]
            count = content.count(hunk.old_text)
            if count == 0:
                errors.append(f"Hunk #{idx} ({hunk.path}): old_text not found.")
                continue
            if count > 1:
                errors.append(
                    f"Hunk #{idx} ({hunk.path}): old_text matched {count} times (must be unique)."
                )
                continue
            staged[target] = content.replace(hunk.old_text, hunk.new_text, 1)

        for target, new_content in staged.items():
            syntax_err = verify_python_syntax(target, new_content)
            if syntax_err:
                errors.append(f"({rel_labels[target]}): {syntax_err}")

        if errors:
            return ToolOutput(
                content="Atomic patch aborted (0 files modified):\n- " + "\n- ".join(errors),
                is_error=True,
            )

        originals: dict[Path, bytes] = {}
        written: list[Path] = []
        try:
            for target, new_content in staged.items():
                originals[target] = target.read_bytes()
                fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".devagent_patch_")
                tmp_path = Path(tmp_name)
                try:
                    os.chmod(tmp_path, target.stat().st_mode & 0o777)
                    with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                        fh.write(new_content)
                    os.replace(tmp_path, target)
                    written.append(target)
                except Exception:
                    if tmp_path.exists():
                        tmp_path.unlink(missing_ok=True)
                    raise
        except Exception as exc:
            for prev_target in written:
                if prev_target in originals:
                    prev_target.write_bytes(originals[prev_target])
            return ToolOutput(
                content=f"Atomic patch failed and rolled back ({len(written)} file(s) reverted): {exc}",
                is_error=True,
            )

        summary = ", ".join(rel_labels[p] for p in staged)
        return ToolOutput(
            content=f"Applied {len(args.hunks)} hunk(s) atomically across {len(staged)} file(s): {summary}"
        )
