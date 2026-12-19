"""Conflict-aware parallel tool scheduler."""

from __future__ import annotations

import asyncio
import json
from pathlib import PurePosixPath

from devagent.providers.types import ToolCall, ToolResult
from devagent.tools.base import ToolContext, ToolRegistry

_FILE_WRITE_TOOLS = frozenset(
    {
        "write_file",
        "create_file",
        "edit_file",
        "edit_file_lines",
        "delete_file",
        "move_file",
        "apply_patch",
    }
)


def _norm_path(raw: str) -> str:
    return str(PurePosixPath(raw.replace("\\", "/").lstrip("./")))


def _extract_keys(tc: ToolCall, is_read_only: bool) -> tuple[set[str], set[str], bool]:
    """Return (read_keys, write_keys, is_barrier) for a tool call."""
    args = tc.arguments or {}
    if is_read_only:
        reads: set[str] = set()
        for key in ("path", "file_path", "directory"):
            val = args.get(key)
            if isinstance(val, str) and val:
                reads.add(_norm_path(val))
        return reads, set(), False

    if tc.name in _FILE_WRITE_TOOLS:
        writes: set[str] = set()
        if tc.name == "apply_patch" and isinstance(args.get("hunks"), list):
            for hunk in args["hunks"]:
                if isinstance(hunk, dict) and isinstance(hunk.get("path"), str):
                    writes.add(_norm_path(hunk["path"]))
        else:
            for key in ("path", "file_path", "source", "destination", "src", "dst"):
                val = args.get(key)
                if isinstance(val, str) and val:
                    writes.add(_norm_path(val))
        if writes:
            return set(), writes, False

    # Unknown or shell/git mutating tools act as full barriers
    return set(), set(), True


class ToolScheduler:
    """Executes independent read-only and disjoint file-write tool calls concurrently."""

    def __init__(self, registry: ToolRegistry, max_concurrency: int = 8) -> None:
        self.registry = registry
        self.max_concurrency = max(1, max_concurrency)

    def plan_waves(self, tool_calls: list[ToolCall]) -> list[list[int]]:
        """Partition tool-call indices into parallel waves preserving conflict order."""
        waves: list[list[int]] = []
        current_wave: list[int] = []
        wave_reads: set[str] = set()
        wave_writes: set[str] = set()

        for idx, tc in enumerate(tool_calls):
            tool = self.registry.get(tc.name)
            is_read_only = tool.read_only if tool is not None else False
            reads, writes, is_barrier = _extract_keys(tc, is_read_only)

            if is_barrier:
                if current_wave:
                    waves.append(current_wave)
                    current_wave = []
                    wave_reads = set()
                    wave_writes = set()
                waves.append([idx])
                continue

            conflict = bool(
                (writes & wave_writes) or (writes & wave_reads) or (reads & wave_writes)
            )
            if conflict and current_wave:
                waves.append(current_wave)
                current_wave = []
                wave_reads = set()
                wave_writes = set()

            current_wave.append(idx)
            wave_reads.update(reads)
            wave_writes.update(writes)

        if current_wave:
            waves.append(current_wave)
        return waves

    async def execute_batch(
        self,
        tool_calls: list[ToolCall],
        ctx: ToolContext,
    ) -> list[ToolResult]:
        if not tool_calls:
            return []

        results: list[ToolResult | None] = [None] * len(tool_calls)
        semaphore = asyncio.Semaphore(self.max_concurrency)
        waves = self.plan_waves(tool_calls)

        async def _run_one(tc: ToolCall) -> ToolResult:
            async with semaphore:
                try:
                    out = await self.registry.execute(tc.name, tc.arguments, ctx)
                    return ToolResult(
                        tool_call_id=tc.id,
                        name=tc.name,
                        content=out.content,
                        is_error=out.is_error,
                    )
                except BaseException as exc:
                    return ToolResult(
                        tool_call_id=tc.id,
                        name=tc.name,
                        content=f"Tool {tc.name} failed: {exc}",
                        is_error=True,
                    )

        for wave in waves:
            seen_signatures: dict[str, int] = {}
            to_run: list[tuple[int, ToolCall]] = []

            for idx in wave:
                c = tool_calls[idx]
                tool = self.registry.get(c.name)
                is_read_only = tool.read_only if tool is not None else False
                if is_read_only:
                    sig = f"{c.name}:{json.dumps(c.arguments, sort_keys=True)}"
                    if sig in seen_signatures:
                        prev_idx = seen_signatures[sig]
                        to_run_dup = prev_idx
                        # Will copy result right after wave completes
                        results[idx] = ToolResult(
                            tool_call_id=c.id,
                            name=c.name,
                            content=f"__DUP__:{to_run_dup}",
                            is_error=False,
                        )
                        continue
                    seen_signatures[sig] = idx
                to_run.append((idx, c))

            if len(to_run) == 1:
                idx, c = to_run[0]
                results[idx] = await _run_one(c)
            elif to_run:
                outputs = await asyncio.gather(*(_run_one(c) for _, c in to_run))
                for (idx, _), res in zip(to_run, outputs, strict=True):
                    results[idx] = res

            # Resolve deduplicated read-only placeholders within the wave
            for idx in wave:
                res = results[idx]
                if res is not None and res.content.startswith("__DUP__:"):
                    prev_idx = int(res.content.split(":", 1)[1])
                    prev = results[prev_idx]
                    if prev is not None:
                        results[idx] = ToolResult(
                            tool_call_id=res.tool_call_id,
                            name=res.name,
                            content=prev.content,
                            is_error=prev.is_error,
                        )

        return [r for r in results if r is not None]
