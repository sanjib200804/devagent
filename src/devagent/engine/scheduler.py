"""Dependency-aware parallel tool scheduler."""

from __future__ import annotations

import asyncio
import json

from devagent.providers.types import ToolCall, ToolResult
from devagent.tools.base import ToolContext, ToolRegistry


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

        results: list[ToolResult | None] = [None] * len(tool_calls)
        seen_signatures: dict[str, int] = {}
        i = 0
        while i < len(tool_calls):
            tc = tool_calls[i]
            tool = self.registry.get(tc.name)
            is_read_only = tool.read_only if tool is not None else False

            if is_read_only:
                # Group consecutive read-only calls for concurrent execution
                group_indices: list[int] = []
                while i < len(tool_calls):
                    curr = tool_calls[i]
                    curr_tool = self.registry.get(curr.name)
                    if curr_tool is not None and curr_tool.read_only:
                        group_indices.append(i)
                        i += 1
                    else:
                        break

                to_run: list[tuple[int, ToolCall]] = []
                for idx in group_indices:
                    c = tool_calls[idx]
                    sig = f"{c.name}:{json.dumps(c.arguments, sort_keys=True)}"
                    if sig in seen_signatures:
                        # Reuse result from identical read-only call in the same turn
                        prev_idx = seen_signatures[sig]
                        prev = results[prev_idx]
                        if prev is not None:
                            results[idx] = ToolResult(
                                tool_call_id=c.id,
                                name=c.name,
                                content=prev.content,
                                is_error=prev.is_error,
                            )
                            continue
                    seen_signatures[sig] = idx
                    to_run.append((idx, c))

                if to_run:
                    outputs = await asyncio.gather(
                        *(self.registry.execute(c.name, c.arguments, ctx) for _, c in to_run),
                        return_exceptions=True,
                    )
                    for (idx, c), out in zip(to_run, outputs, strict=True):
                        if isinstance(out, BaseException):
                            results[idx] = ToolResult(
                                tool_call_id=c.id,
                                name=c.name,
                                content=f"Tool {c.name} failed: {out}",
                                is_error=True,
                            )
                        else:
                            results[idx] = ToolResult(
                                tool_call_id=c.id,
                                name=c.name,
                                content=out.content,
                                is_error=out.is_error,
                            )
            else:
                out = await self.registry.execute(tc.name, tc.arguments, ctx)
                results[i] = ToolResult(
                    tool_call_id=tc.id,
                    name=tc.name,
                    content=out.content,
                    is_error=out.is_error,
                )
                i += 1

        return [r for r in results if r is not None]
