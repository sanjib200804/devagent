"""Dependency-aware multi-agent DAG orchestrator with file-ownership conflict detection."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from devagent.engine.subagents import run_specialist
from devagent.providers.litellm_adapter import BaseProvider
from devagent.tools.base import ToolContext, ToolRegistry


@dataclass
class SubtaskNode:
    """A single node in the multi-agent task DAG."""

    id: str
    role: str
    task: str
    depends_on: list[str] = field(default_factory=list)
    owned_files: list[str] = field(default_factory=list)
    max_retries: int = 1


@dataclass
class SubtaskResult:
    """Result of executing a SubtaskNode."""

    id: str
    role: str
    output: str
    success: bool
    attempts: int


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


class Orchestrator:
    """Supervisor that executes a DAG of specialist subagents safely."""

    def __init__(self, provider: BaseProvider, registry: ToolRegistry, ctx: ToolContext) -> None:
        self.provider = provider
        self.registry = registry
        self.ctx = ctx
        self.board = MessageBoard()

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
    def check_file_conflicts(nodes: list[SubtaskNode]) -> None:
        """Reject overlapping owned_files between tasks that do not depend on each other."""
        for i, a in enumerate(nodes):
            if not a.owned_files:
                continue
            for b in nodes[i + 1 :]:
                if not b.owned_files:
                    continue
                if b.id in a.depends_on or a.id in b.depends_on:
                    continue
                overlap = set(a.owned_files) & set(b.owned_files)
                if overlap:
                    raise ValueError(
                        f"File ownership conflict between '{a.id}' and '{b.id}': {sorted(overlap)}"
                    )

    async def _run_node(
        self,
        node: SubtaskNode,
        completed: dict[str, SubtaskResult],
    ) -> SubtaskResult:
        dep_context = "\n".join(
            f"[{dep_id} ({completed[dep_id].role})]: {completed[dep_id].output[:1000]}"
            for dep_id in node.depends_on
            if dep_id in completed
        )
        full_task = f"{node.task}\n\nUpstream context:\n{dep_context}" if dep_context else node.task
        last_err = ""
        for attempt in range(1, node.max_retries + 2):
            try:
                res = await run_specialist(
                    role_name=node.role,
                    task=full_task,
                    provider=self.provider,
                    registry=self.registry,
                    ctx=self.ctx,
                )
                return SubtaskResult(
                    id=node.id,
                    role=node.role,
                    output=res.final_text,
                    success=not res.cancelled,
                    attempts=attempt,
                )
            except Exception as exc:
                last_err = str(exc)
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

        pending = {n.id: n for n in nodes}
        completed: dict[str, SubtaskResult] = {}

        while pending:
            ready = [
                n for n in pending.values() if all(dep in completed for dep in n.depends_on)
            ]
            if not ready:
                raise RuntimeError("Deadlock: no ready subtasks remaining.")
            results = await asyncio.gather(*(self._run_node(n, completed) for n in ready))
            for r in results:
                completed[r.id] = r
                pending.pop(r.id, None)

        return completed
