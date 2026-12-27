"""Structured task checklist tool for Claude Code-style progress tracking."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from devagent.security.permissions import PermissionCategory
from devagent.tools.base import BaseTool, ToolContext, ToolOutput

_STATUS_MARKS = {
    "pending": "[ ]",
    "in_progress": "[~]",
    "done": "[x]",
    "skipped": "[-]",
}


class TodoItem(BaseModel):
    """A single task step in the agent's live checklist."""

    title: str = Field(..., description="Short imperative step title (2-8 words).")
    status: Literal["pending", "in_progress", "done", "skipped"] = "pending"


class TodoWriteArgs(BaseModel):
    todos: list[TodoItem] = Field(..., description="Complete ordered task checklist.")


class TodoWriteTool(BaseTool):
    name = "todo_write"
    description = (
        "Create or replace the live task checklist for multi-step work. "
        "Send the full ordered list on each update; mark the active step 'in_progress' and completed steps 'done'."
    )
    args_schema = TodoWriteArgs
    permission = PermissionCategory.READ
    read_only = True

    async def run(self, args: TodoWriteArgs, ctx: ToolContext) -> ToolOutput:
        if not args.todos:
            return ToolOutput(content="(empty checklist)")
        lines = [f"{_STATUS_MARKS.get(item.status, '[ ]')} {item.title}" for item in args.todos]
        return ToolOutput(content="\n".join(lines))
