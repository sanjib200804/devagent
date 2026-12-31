"""Targeted indexed retrieval and access to retained tool output."""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing, nullcontext

from pydantic import BaseModel, Field

from devagent.context.manager import ContextManager, IncrementalCodeIndex
from devagent.tools.base import BaseTool, ToolContext, ToolOutput


class SearchCodeArgs(BaseModel):
    query: str = Field(description="Identifiers or words to locate in source code")
    limit: int = Field(default=5, ge=1, le=10)


class SearchCodeTool(BaseTool):
    name = "search_code"
    description = "Search the incremental code index; return ranked paths, line ranges and short snippets."
    args_schema = SearchCodeArgs

    async def run(self, args: SearchCodeArgs, ctx: ToolContext) -> ToolOutput:
        def search():
            database = closing(sqlite3.connect(":memory:")) if ctx.permissions.read_only else nullcontext()
            with database as connection:
                index = IncrementalCodeIndex(ctx.workspace, connection=connection)
                index.refresh()
                return index.search_chunks(args.query, limit=args.limit)

        hits = await asyncio.to_thread(search)
        return ToolOutput(content="\n\n".join(
            f"{path}:{start}-{end}\n{snippet[:800]}" for path, start, end, snippet in hits
        ) or "No indexed matches. Try search_content with a narrower query.")


class ReadToolOutputArgs(BaseModel):
    tool_call_id: str
    start_line: int = Field(default=1, ge=1)
    max_lines: int = Field(default=80, ge=1, le=200)


class ReadToolOutputTool(BaseTool):
    name = "read_tool_output"
    description = "Read selected lines of a previously truncated tool result by its full_id."
    args_schema = ReadToolOutputArgs

    def __init__(self, manager: ContextManager) -> None:
        self.manager = manager

    async def run(self, args: ReadToolOutputArgs, ctx: ToolContext) -> ToolOutput:
        output = self.manager.truncated_outputs.get(args.tool_call_id)
        if output is None:
            return ToolOutput(content="Output unavailable or expired; rerun the relevant check.", is_error=True)
        lines = output.splitlines()
        start = args.start_line - 1
        return ToolOutput(content="\n".join(f"{i}: {line}" for i, line in
                          enumerate(lines[start:start + args.max_lines], args.start_line))[:8000])
