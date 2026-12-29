"""Dependency-aware multi-agent DAG orchestrator with file-ownership conflict detection."""

from __future__ import annotations

import asyncio
import fnmatch
import random
from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath
from typing import Literal

from pydantic import BaseModel, Field

from devagent.engine.subagents import run_specialist
from devagent.providers.litellm_adapter import BaseProvider
from devagent.providers.types import TokenUsage
from devagent.tools.base import BaseTool, ToolContext, ToolOutput, ToolRegistry


@dataclass
class SubtaskNode:
    """A single node in the multi-agent task DAG."""

    id: str
    role: str
    task: str
    depends_on: list[str] = field(default_factory=list)
    owned_files: list[str] = field(default_factory=list)
    max_retries: int = 1
    on_failure: Literal["skip_dependents", "continue", "abort"] = "skip_dependents"


@dataclass
class SubtaskResult:
    """Result of executing a SubtaskNode."""

    id: str
    role: str
    output: str
    success: bool
    attempts: int
    skipped: bool = False


class MessageBoard:
    """Thread-safe/async-safe shared message board for agent-to-agent communication."""

    def __init__(self) -> None:
        self._messages: list[tuple[str, str, str]] = []
        self._lock = asyncio.Lock()

    async def post(self, sender: str, recipient: str, content: str) -> None:
        async with self._lock:
            self._messages.append((sender, recipient, content))

    async def read_for(self, recipient: str) -> list[tuple[str, str]]:
        async with self._lock:
            return [(s, c) for s, r, c in self._messages if r in (recipient, "*")]


class _PostMessageInput(BaseModel):
    recipient: str = Field(..., description="Target subtask ID or '*' to broadcast to all.")
    content: str = Field(..., description="Concise message to share with sibling agents.")


class _ReadMessagesInput(BaseModel):
    pass


class _PostMessageTool(BaseTool):
    name = "post_message"
    description = "Post a message to another subtask agent or broadcast ('*') on the shared board."
    args_schema = _PostMessageInput
    read_only = True

    def __init__(self, board: MessageBoard, sender_id: str) -> None:
        self._board = board
        self._sender_id = sender_id

    async def run(self, args: BaseModel, ctx: ToolContext) -> ToolOutput:
        data: _PostMessageInput = args  # type: ignore[assignment]
        await self._board.post(self._sender_id, data.recipient, data.content)
        return ToolOutput(content=f"Posted message to '{data.recipient}'.")


class _ReadMessagesTool(BaseTool):
    name = "read_messages"
    description = "Read messages addressed to this subtask or broadcast ('*') from the shared board."
    args_schema = _ReadMessagesInput
    read_only = True

    def __init__(self, board: MessageBoard, recipient_id: str) -> None:
        self._board = board
        self._recipient_id = recipient_id

    async def run(self, args: BaseModel, ctx: ToolContext) -> ToolOutput:
        msgs = await self._board.read_for(self._recipient_id)
        if not msgs:
            return ToolOutput(content="No messages on board.")
        lines = [f"[{sender}]: {content}" for sender, content in msgs]
        return ToolOutput(content="\n".join(lines))


def _normalize_pattern(raw: str) -> str:
    return str(PurePosixPath(raw.replace("\\", "/").lstrip("./")))


def _patterns_overlap(a: str, b: str) -> bool:
    na = _normalize_pattern(a)
    nb = _normalize_pattern(b)
    if na == nb:
        return True
    if na.endswith("/") or nb.endswith("/"):
        pa = na.rstrip("/") + "/"
        pb = nb.rstrip("/") + "/"
        if nb.startswith(pa) or na.startswith(pb):
            return True
    if nb.startswith(na.rstrip("/") + "/") or na.startswith(nb.rstrip("/") + "/"):
        return True
    return fnmatch.fnmatchcase(na, nb) or fnmatch.fnmatchcase(nb, na)


class Orchestrator:
    """Supervisor that executes a DAG of specialist subagents safely."""

    def __init__(
        self,
        provider: BaseProvider,
        registry: ToolRegistry,
        ctx: ToolContext,
        max_parallel_agents: int = 4,
    ) -> None:
        self.provider = provider
        self.registry = registry
        self.ctx = ctx
        self.board = MessageBoard()
        self.max_parallel_agents = max(1, max_parallel_agents)
        self.total_usage = TokenUsage()
        self._node_count = 1

    @staticmethod
    def validate_dag(nodes: list[SubtaskNode]) -> None:
        by_id = {n.id: n for n in nodes}
        if len(by_id) != len(nodes):
            raise ValueError("Duplicate subtask IDs detected.")
        for n in nodes:
            for dep in n.depends_on:
                if dep not in by_id:
                    raise ValueError(f"Subtask '{n.id}' depends on unknown task '{dep}'.")

        visiting: set[str] = set()
        visited: set[str] = set()

        def dfs(nid: str) -> None:
            if nid in visited:
                return
            if nid in visiting:
                raise ValueError(f"Circular dependency detected involving '{nid}'.")
            visiting.add(nid)
            for dep in by_id[nid].depends_on:
                dfs(dep)
            visiting.remove(nid)
            visited.add(nid)

        for n in nodes:
            dfs(n.id)

    @staticmethod
    def _transitive_deps(nodes: list[SubtaskNode]) -> dict[str, set[str]]:
        by_id = {n.id: n for n in nodes}
        cache: dict[str, set[str]] = {}

        def _collect(nid: str) -> set[str]:
            if nid in cache:
                return cache[nid]
            deps: set[str] = set()
            node = by_id.get(nid)
            if node is not None:
                for d in node.depends_on:
                    deps.add(d)
                    deps.update(_collect(d))
            cache[nid] = deps
            return deps

        for n in nodes:
            _collect(n.id)
        return cache

    @staticmethod
    def check_file_conflicts(nodes: list[SubtaskNode]) -> None:
        """Reject overlapping owned_files between tasks that are not ordered by (transitive) dependency."""
        ancestors = Orchestrator._transitive_deps(nodes)
        for i, a in enumerate(nodes):
            if not a.owned_files:
                continue
            for b in nodes[i + 1 :]:
                if not b.owned_files:
                    continue
                if b.id in ancestors.get(a.id, set()) or a.id in ancestors.get(b.id, set()):
                    continue
                overlaps = sorted(
                    {
                        f"{_normalize_pattern(fa)} <-> {_normalize_pattern(fb)}"
                        for fa in a.owned_files
                        for fb in b.owned_files
                        if _patterns_overlap(fa, fb)
                    }
                )
                if overlaps:
                    raise ValueError(
                        f"File ownership conflict between '{a.id}' and '{b.id}': {overlaps}"
                    )

    async def _run_node(
        self,
        node: SubtaskNode,
        completed: dict[str, SubtaskResult],
        semaphore: asyncio.Semaphore,
    ) -> SubtaskResult:
        dep_context = "\n".join(
            f"[{dep_id} ({completed[dep_id].role})]: {completed[dep_id].output[:1000]}"
            for dep_id in node.depends_on
            if dep_id in completed
        )
        base_task = f"{node.task}\n\nUpstream context:\n{dep_context}" if dep_context else node.task
        board_tools: list[BaseTool] = [
            _PostMessageTool(self.board, node.id),
            _ReadMessagesTool(self.board, node.id),
        ]
        last_err = ""
        async with semaphore:
            for attempt in range(1, node.max_retries + 2):
                attempt_task = (
                    f"{base_task}\n\nPrevious attempt failed with error: {last_err}\nFix the issue and retry."
                    if last_err
                    else base_task
                )
                try:
                    res = await run_specialist(
                        role_name=node.role,
                        task=attempt_task,
                        provider=self.provider,
                        registry=self.registry,
                        ctx=replace(self.ctx, owned_files=tuple(node.owned_files),
                                    max_budget_usd=(self.ctx.max_budget_usd / self._node_count
                                                    if self.ctx.max_budget_usd is not None else None),
                                    max_total_tokens=(self.ctx.max_total_tokens // self._node_count
                                                      if self.ctx.max_total_tokens is not None else None)),
                        max_turns=self.ctx.max_turns,
                        extra_tools=board_tools,
                    )
                    self.total_usage.prompt_tokens += res.usage.prompt_tokens
                    self.total_usage.completion_tokens += res.usage.completion_tokens
                    self.total_usage.total_tokens += res.usage.total_tokens
                    self.total_usage.cached_tokens += res.usage.cached_tokens
                    self.total_usage.estimated_cost_usd += res.usage.estimated_cost_usd
                    return SubtaskResult(
                        id=node.id,
                        role=node.role,
                        output=res.final_text,
                        success=not res.cancelled and res.status == "completed",
                        attempts=attempt,
                    )
                except Exception as exc:
                    last_err = str(exc)
                    if attempt <= node.max_retries:
                        delay = (0.25 * (2 ** (attempt - 1))) + random.uniform(0.0, 0.1)
                        await asyncio.sleep(delay)
        return SubtaskResult(
            id=node.id,
            role=node.role,
            output=f"Failed after {node.max_retries + 1} attempts: {last_err}",
            success=False,
            attempts=node.max_retries + 1,
        )

    async def run_dag(self, nodes: list[SubtaskNode]) -> dict[str, SubtaskResult]:
        self.validate_dag(nodes)
        self.check_file_conflicts(nodes)
        self._node_count = max(1, len(nodes))

        pending = {n.id: n for n in nodes}
        running: dict[asyncio.Task[SubtaskResult], str] = {}
        completed: dict[str, SubtaskResult] = {}
        semaphore = asyncio.Semaphore(self.max_parallel_agents)
        aborted = False

        try:
            return await self._execute_dag(nodes, pending, running, completed, semaphore, aborted)
        finally:
            for task in running:
                if not task.done():
                    task.cancel()
            if running:
                await asyncio.gather(*running, return_exceptions=True)

    async def _execute_dag(self, nodes, pending, running, completed, semaphore, aborted):
        while pending or running:
            # Resolve any nodes blocked by failed upstream dependencies
            for nid in list(pending.keys()):
                node = pending[nid]
                if not all(dep in completed for dep in node.depends_on):
                    continue
                failed_deps = [
                    dep
                    for dep in node.depends_on
                    if not completed[dep].success
                ]
                if aborted or (failed_deps and node.on_failure == "skip_dependents"):
                    reason = "DAG aborted" if aborted else f"Skipped due to failed deps: {failed_deps}"
                    completed[nid] = SubtaskResult(
                        id=nid,
                        role=node.role,
                        output=reason,
                        success=False,
                        attempts=0,
                        skipped=True,
                    )
                    pending.pop(nid, None)
                    continue
                if failed_deps and node.on_failure == "abort":
                    aborted = True
                    completed[nid] = SubtaskResult(
                        id=nid,
                        role=node.role,
                        output=f"Aborted due to failed deps: {failed_deps}",
                        success=False,
                        attempts=0,
                        skipped=True,
                    )
                    pending.pop(nid, None)
                    continue
                task = asyncio.create_task(self._run_node(node, completed, semaphore))
                running[task] = nid
                pending.pop(nid, None)

            if not running:
                if pending:
                    raise RuntimeError("Deadlock: no ready subtasks remaining.")
                break

            done, _ = await asyncio.wait(running.keys(), return_when=asyncio.FIRST_COMPLETED)
            for finished in done:
                nid = running.pop(finished)
                res = finished.result()
                completed[nid] = res
                if not res.success and any(n.id == nid for n in nodes if n.on_failure == "abort"):
                    aborted = True
            if aborted and running:
                for task, r_nid in list(running.items()):
                    if not task.done():
                        task.cancel()
                    completed[r_nid] = SubtaskResult(
                        id=r_nid,
                        role=next((n.role for n in nodes if n.id == r_nid), ""),
                        output="Cancelled due to DAG abort.",
                        success=False,
                        attempts=0,
                        skipped=True,
                    )
                await asyncio.gather(*running.keys(), return_exceptions=True)
                running.clear()

        return completed
