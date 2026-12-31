"""Real filesystem tools with workspace boundary enforcement."""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from pydantic import BaseModel, Field

from devagent.security.boundaries import resolve_workspace_path
from devagent.security.permissions import PermissionCategory
from devagent.tools.base import BaseTool, ToolContext, ToolOutput
from devagent.tools.file_edit import (
    atomic_write_text,
    compute_sha256,
    edit_file_lines,
    edit_file_targeted,
    verify_python_syntax,
)


class ReadFileArgs(BaseModel):
    path: str = Field(..., description="Relative or absolute path within workspace.")
    start_line: int | None = Field(default=None, ge=1)
    end_line: int | None = Field(default=None, ge=1)
    max_lines: int = Field(default=200, ge=1, le=1000)


class ReadFileTool(BaseTool):
    name = "read_file"
    description = "Read file contents, optionally by 1-indexed line range, with SHA-256 hash. Always prefer this over shell cat/type/Get-Content."
    args_schema = ReadFileArgs
    permission = PermissionCategory.READ
    read_only = True

    async def run(self, args: ReadFileArgs, ctx: ToolContext) -> ToolOutput:
        p = resolve_workspace_path(ctx.workspace, args.path)
        if not p.is_file():
            return ToolOutput(content=f"File not found: {args.path}", is_error=True)
        text = p.read_text(encoding="utf-8", errors="replace")
        file_hash = compute_sha256(text)
        lines = text.splitlines()
        s = (args.start_line or 1) - 1
        e = min(args.end_line or len(lines), s + args.max_lines)
        if e < s:
            return ToolOutput(content="end_line must not precede start_line.", is_error=True)
        selected = lines[s:e]
        numbered = "\n".join(f"{i}: {line}" for i, line in enumerate(selected, start=s + 1))
        if e < len(lines):
            numbered += f"\n[More content available: read_file start_line={e + 1}]"
        return ToolOutput(
            content=f"# {args.path} (sha256={file_hash}, lines={len(lines)})\n{numbered}",
            metadata={"sha256": file_hash},
        )


class WriteFileArgs(BaseModel):
    path: str
    content: str


class WriteFileTool(BaseTool):
    name = "write_file"
    description = "Create or replace a file atomically (creates parent dirs). Always prefer this over shell echo/redirection."
    args_schema = WriteFileArgs
    permission = PermissionCategory.WRITE
    read_only = False

    async def run(self, args: WriteFileArgs, ctx: ToolContext) -> ToolOutput:
        p = resolve_workspace_path(ctx.workspace, args.path)
        syntax_err = verify_python_syntax(p, args.content)
        if syntax_err:
            return ToolOutput(content=f"Write rejected due to {syntax_err}", is_error=True)
        atomic_write_text(p, args.content)
        return ToolOutput(content=f"Wrote {args.path} ({len(args.content)} bytes).")


class CreateFileTool(WriteFileTool):
    name = "create_file"
    description = "Create a new file (fails if it already exists)."

    async def run(self, args: WriteFileArgs, ctx: ToolContext) -> ToolOutput:
        p = resolve_workspace_path(ctx.workspace, args.path)
        if p.exists():
            return ToolOutput(content=f"File already exists: {args.path}", is_error=True)
        return await super().run(args, ctx)


class CreateDirectoryArgs(BaseModel):
    path: str = Field(
        min_length=1,
        description="Use 'taskmanager' for a workspace-root folder or 'coffee/taskmanager' for a folder inside coffee.",
    )


class CreateDirectoryTool(BaseTool):
    name = "create_directory"
    description = "Create a directory and its parents without shell quoting. Usually unnecessary: write_file creates parent directories automatically."
    args_schema = CreateDirectoryArgs
    permission = PermissionCategory.WRITE
    read_only = False

    async def run(self, args: CreateDirectoryArgs, ctx: ToolContext) -> ToolOutput:
        path = resolve_workspace_path(ctx.workspace, args.path)
        path.mkdir(parents=True, exist_ok=True)
        return ToolOutput(content=f"Directory ready: {args.path}")


class EditFileArgs(BaseModel):
    path: str
    old_text: str
    new_text: str
    expected_hash: str | None = None


class EditFileTool(BaseTool):
    name = "edit_file"
    description = "Replace exact unique old_text with new_text in a file."
    args_schema = EditFileArgs
    permission = PermissionCategory.WRITE
    read_only = False

    async def run(self, args: EditFileArgs, ctx: ToolContext) -> ToolOutput:
        diff, new_hash = edit_file_targeted(
            ctx.workspace, args.path, args.old_text, args.new_text, args.expected_hash
        )
        return ToolOutput(content=f"Edited {args.path} (sha256={new_hash[:12]}):\n{diff}")


class EditFileLinesArgs(BaseModel):
    path: str
    start_line: int = Field(..., ge=1)
    end_line: int = Field(..., ge=1)
    new_content: str
    expected_hash: str | None = None


class EditFileLinesTool(BaseTool):
    name = "edit_file_lines"
    description = "Replace 1-indexed inclusive line range [start_line, end_line] in a file."
    args_schema = EditFileLinesArgs
    permission = PermissionCategory.WRITE
    read_only = False

    async def run(self, args: EditFileLinesArgs, ctx: ToolContext) -> ToolOutput:
        diff, new_hash = edit_file_lines(
            ctx.workspace,
            args.path,
            args.start_line,
            args.end_line,
            args.new_content,
            args.expected_hash,
        )
        return ToolOutput(content=f"Edited {args.path} (sha256={new_hash[:12]}):\n{diff}")


class DeleteFileArgs(BaseModel):
    path: str


class DeleteFileTool(BaseTool):
    name = "delete_file"
    description = "Delete a file within the workspace."
    args_schema = DeleteFileArgs
    permission = PermissionCategory.WRITE
    read_only = False

    async def run(self, args: DeleteFileArgs, ctx: ToolContext) -> ToolOutput:
        p = resolve_workspace_path(ctx.workspace, args.path)
        if not p.is_file():
            return ToolOutput(content=f"File not found: {args.path}", is_error=True)
        p.unlink()
        return ToolOutput(content=f"Deleted {args.path}.")


class MoveFileArgs(BaseModel):
    source: str
    destination: str


class MoveFileTool(BaseTool):
    name = "move_file"
    description = "Move or rename a file within the workspace."
    args_schema = MoveFileArgs
    permission = PermissionCategory.WRITE
    read_only = False

    async def run(self, args: MoveFileArgs, ctx: ToolContext) -> ToolOutput:
        src = resolve_workspace_path(ctx.workspace, args.source)
        dst = resolve_workspace_path(ctx.workspace, args.destination)
        if not src.is_file():
            return ToolOutput(content=f"Source not found: {args.source}", is_error=True)
        if dst.is_dir():
            return ToolOutput(content="Destination must be a file path, not a directory.", is_error=True)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        return ToolOutput(content=f"Moved {args.source} -> {args.destination}.")


class ListDirArgs(BaseModel):
    path: str = "."


class ListDirectoryTool(BaseTool):
    name = "list_directory"
    description = "List files and directories at a workspace path. Always prefer this over shell ls/dir/Get-ChildItem."
    args_schema = ListDirArgs
    permission = PermissionCategory.READ
    read_only = True

    async def run(self, args: ListDirArgs, ctx: ToolContext) -> ToolOutput:
        p = resolve_workspace_path(ctx.workspace, args.path)
        if not p.is_dir():
            return ToolOutput(content=f"Not a directory: {args.path}", is_error=True)
        entries = sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
        lines = [f"{'[DIR] ' if e.is_dir() else '[FILE]'} {e.name}" for e in entries[:200]]
        return ToolOutput(content="\n".join(lines) if lines else "(empty directory)")


class SearchFilesArgs(BaseModel):
    pattern: str = Field(..., description="Glob pattern, e.g. '**/*.py'")
    path: str = "."


class SearchFilesTool(BaseTool):
    name = "search_files"
    description = "Search for files matching a glob pattern (ignores .git, .venv, node_modules). Always prefer this over shell find."
    args_schema = SearchFilesArgs
    permission = PermissionCategory.READ
    read_only = True

    async def run(self, args: SearchFilesArgs, ctx: ToolContext) -> ToolOutput:
        root = resolve_workspace_path(ctx.workspace, args.path)
        matches = []
        for p in root.glob(args.pattern):
            if ".git" in p.parts or ".venv" in p.parts or "node_modules" in p.parts:
                continue
            matches.append(str(p.relative_to(ctx.workspace.resolve())))
            if len(matches) >= 200:
                break
        return ToolOutput(content="\n".join(matches) if matches else "No matching files.")


class SearchContentArgs(BaseModel):
    query: str = Field(..., description="Regex or substring to search for.")
    path: str = "."
    file_glob: str = "*"


class SearchContentTool(BaseTool):
    name = "search_content"
    description = "Search file contents for a regex pattern (ignores .git, .venv, node_modules). Always prefer this over shell grep/Select-String."
    args_schema = SearchContentArgs
    permission = PermissionCategory.READ
    read_only = True

    async def run(self, args: SearchContentArgs, ctx: ToolContext) -> ToolOutput:
        root = resolve_workspace_path(ctx.workspace, args.path)
        regex = re.compile(args.query)
        hits: list[str] = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [
                d for d in dirnames if d not in {".git", ".venv", "node_modules", "__pycache__"}
            ]
            for fname in filenames:
                fp = Path(dirpath) / fname
                if fp.is_symlink():
                    continue
                if not fp.match(args.file_glob):
                    continue
                try:
                    text = fp.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                for idx, line in enumerate(text.splitlines(), start=1):
                    if regex.search(line):
                        rel = fp.relative_to(ctx.workspace.resolve())
                        hits.append(f"{rel}:{idx}: {line.strip()[:160]}")
                        if len(hits) >= 100:
                            return ToolOutput(content="\n".join(hits))
        return ToolOutput(content="\n".join(hits) if hits else "No matches found.")


class MetadataArgs(BaseModel):
    path: str


class GetFileMetadataTool(BaseTool):
    name = "get_file_metadata"
    description = "Get size, modified time, and type of a workspace path."
    args_schema = MetadataArgs
    permission = PermissionCategory.READ
    read_only = True

    async def run(self, args: MetadataArgs, ctx: ToolContext) -> ToolOutput:
        p = resolve_workspace_path(ctx.workspace, args.path)
        if not p.exists():
            return ToolOutput(content=f"Path not found: {args.path}", is_error=True)
        st = p.stat()
        kind = "directory" if p.is_dir() else "file"
        return ToolOutput(content=f"path={args.path} kind={kind} size={st.st_size} mtime={st.st_mtime}")
