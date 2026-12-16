"""Dependency-aware parallel tool scheduler."""

from __future__ import annotations

import asyncio

from opencode.providers.types import ToolCall, ToolResult
from opencode.tools.base import ToolContext, ToolRegistry


class ToolScheduler:
    """Executes independent read-only tool calls concurrently and mutating calls sequentially."""

    def __init__(self, registry: ToolRegistry) -> None:
        self.registry = registry

    async def execute_batch(
        self,
        tool_calls: list[ToolCall],
        ctx: ToolContext,
    ) -> list[ToolResult]:
        if not tool_calls:
            return []

        results: dict[str, ToolResult] = {}
        i = 0
        while i < len(tool_calls):
            tc = tool_calls[i]
            tool = self.registry.get(tc.name)
            is_read_only = tool.read_only if tool is not None else False

            if is_read_only:
                # Group consecutive read-only calls for concurrent execution
                group: list[ToolCall] = []
                while i < len(tool_calls):
                    curr = tool_calls[i]
                    curr_tool = self.registry.get(curr.name)
                    if curr_tool is not None and curr_tool.read_only:
                        group.append(curr)
                        i += 1
                    else:
                        break
                outputs = await asyncio.gather(
                    *(self.registry.execute(c.name, c.arguments, ctx) for c in group)
                )
                for c, out in zip(group, outputs, strict=True):
                    results[c.id] = ToolResult(
                        tool_call_id=c.id,
                        name=c.name,
                        content=out.content,
                        is_error=out.is_error,
                    )
            else:
                out = await self.registry.execute(tc.name, tc.arguments, ctx)
                results[tc.id] = ToolResult(
                    tool_call_id=tc.id,
                    name=tc.name,
                    content=out.content,
                    is_error=out.is_error,
                )
                i += 1

        return [results[tc.id] for tc in tool_calls]
