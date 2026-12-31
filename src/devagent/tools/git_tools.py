"""Real Git tools for status, diff, log, branch, show, commit, and restore."""

from __future__ import annotations

import asyncio
from pathlib import Path

from pydantic import BaseModel, Field

from devagent.security.boundaries import resolve_workspace_path
from devagent.security.permissions import PermissionCategory
from devagent.security.processes import process_options, terminate_process_tree
from devagent.tools.base import BaseTool, ToolContext, ToolOutput


async def run_git(args: list[str], cwd: Path) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        "git",
        "--no-optional-locks",
        "-c", "core.fsmonitor=false",
        *args,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        stdin=asyncio.subprocess.DEVNULL,
        **process_options(),
    )
    try:
        stdout_bytes, _ = await asyncio.wait_for(proc.communicate(), timeout=30.0)
    except (TimeoutError, asyncio.CancelledError):
        await terminate_process_tree(proc)
        raise
    out = stdout_bytes.decode("utf-8", errors="replace") if stdout_bytes else ""
    return proc.returncode or 0, out.strip()


class EmptyArgs(BaseModel):
    pass


class GitStatusTool(BaseTool):
    name = "git_status"
    description = "Show git working tree status."
    args_schema = EmptyArgs
    permission = PermissionCategory.READ
    read_only = True

    async def run(self, args: EmptyArgs, ctx: ToolContext) -> ToolOutput:
        if not (ctx.workspace / ".git").exists():
            return ToolOutput(content="Not a git repository (no .git directory).")
        code, out = await run_git(["status", "--short"], ctx.workspace)
        return ToolOutput(content=out or "(clean)", is_error=(code != 0))


class GitDiffArgs(BaseModel):
    path: str | None = None
    staged: bool = False


class GitDiffTool(BaseTool):
    name = "git_diff"
    description = "Show git diff for working tree or staged changes."
    args_schema = GitDiffArgs
    permission = PermissionCategory.READ
    read_only = True

    async def run(self, args: GitDiffArgs, ctx: ToolContext) -> ToolOutput:
        if not (ctx.workspace / ".git").exists():
            return ToolOutput(content="Not a git repository (no .git directory).")
        cmd = ["diff", "--no-ext-diff", "--no-textconv"]
        if args.staged:
            cmd.append("--staged")
        if args.path:
            cmd.extend(["--", args.path])
        code, out = await run_git(cmd, ctx.workspace)
        return ToolOutput(content=out or "(no diff)", is_error=(code != 0))


class GitLogArgs(BaseModel):
    limit: int = Field(default=10, ge=1, le=50)


class GitLogTool(BaseTool):
    name = "git_log"
    description = "Show recent git commits."
    args_schema = GitLogArgs
    permission = PermissionCategory.READ
    read_only = True

    async def run(self, args: GitLogArgs, ctx: ToolContext) -> ToolOutput:
        code, out = await run_git(["log", f"-n{args.limit}", "--oneline"], ctx.workspace)
        return ToolOutput(content=out or "(no commits)", is_error=(code != 0))


class GitBranchTool(BaseTool):
    name = "git_branch"
    description = "List git branches."
    args_schema = EmptyArgs
    permission = PermissionCategory.READ
    read_only = True

    async def run(self, args: EmptyArgs, ctx: ToolContext) -> ToolOutput:
        code, out = await run_git(["branch"], ctx.workspace)
        return ToolOutput(content=out or "(no branches)", is_error=(code != 0))


class GitShowArgs(BaseModel):
    rev: str = "HEAD"


class GitShowTool(BaseTool):
    name = "git_show"
    description = "Show a git commit or object."
    args_schema = GitShowArgs
    permission = PermissionCategory.READ
    read_only = True

    async def run(self, args: GitShowArgs, ctx: ToolContext) -> ToolOutput:
        code, out = await run_git(
            ["show", "--stat", "--no-ext-diff", "--no-textconv", "--end-of-options", args.rev], ctx.workspace
        )
        return ToolOutput(content=out, is_error=(code != 0))


class GitCommitArgs(BaseModel):
    message: str
    files: list[str] = Field(default_factory=list)


class GitCommitTool(BaseTool):
    name = "git_commit"
    description = "Stage specified files (or all tracked) and create a git commit."
    args_schema = GitCommitArgs
    permission = PermissionCategory.WRITE
    read_only = False

    async def run(self, args: GitCommitArgs, ctx: ToolContext) -> ToolOutput:
        if args.files:
            c1, o1 = await run_git(["add", "--", *args.files], ctx.workspace)
            if c1 != 0:
                return ToolOutput(content=o1, is_error=True)
        else:
            c1, o1 = await run_git(["add", "-u"], ctx.workspace)
            if c1 != 0:
                return ToolOutput(content=o1, is_error=True)
        code, out = await run_git(["commit", "-m", args.message], ctx.workspace)
        return ToolOutput(content=out, is_error=(code != 0))


class GitRestoreArgs(BaseModel):
    path: str


class GitRestoreTool(BaseTool):
    name = "git_restore"
    description = "Restore a file in the working tree from HEAD."
    args_schema = GitRestoreArgs
    permission = PermissionCategory.WRITE
    read_only = False

    async def run(self, args: GitRestoreArgs, ctx: ToolContext) -> ToolOutput:
        target = resolve_workspace_path(ctx.workspace, args.path)
        if not target.is_file():
            return ToolOutput(content="git_restore accepts a single existing file.", is_error=True)
        code, out = await run_git(["restore", "--source=HEAD", "--", args.path], ctx.workspace)
        return ToolOutput(content=out or f"Restored {args.path}.", is_error=(code != 0))
