"""Tools for delegating scoped tasks and orchestrating parallel multi-subagent DAGs."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from devagent.engine.orchestrator import Orchestrator, SubtaskNode
from devagent.engine.subagents import SPECIALIST_ROLES, run_specialist
from devagent.providers.litellm_adapter import BaseProvider
from devagent.security.permissions import PermissionCategory
from devagent.tools.base import BaseTool, ToolContext, ToolOutput, ToolRegistry


class DelegateSubagentArgs(BaseModel):
    role: str = Field(..., description=f"Specialist role: {', '.join(SPECIALIST_ROLES.keys())}")
    task: str = Field(..., description="Clear task description for the specialist.")


class DelegateSubagentTool(BaseTool):
    name = "delegate_subagent"
    description = (
        "Delegate a focused subtask to an isolated specialist subagent "
        "(own context window; returns only its summary)."
    )
    args_schema = DelegateSubagentArgs
    permission = PermissionCategory.READ
    read_only = False
    timeout_seconds = 180.0

    def __init__(self, provider: BaseProvider, registry: ToolRegistry) -> None:
        self._provider = provider
        self._registry = registry

    def set_provider(self, provider: BaseProvider) -> None:
        self._provider = provider

    async def run(self, args: DelegateSubagentArgs, ctx: ToolContext) -> ToolOutput:
        res = await run_specialist(
            role_name=args.role,
            task=args.task,
            provider=self._provider,
            registry=self._registry,
            ctx=ctx,
            max_turns=ctx.max_turns,
        )
        return ToolOutput(
            content=res.final_text,
            is_error=res.cancelled or res.status != "completed",
            metadata={"usage": res.usage.model_dump(), "component": f"subagent:{args.role}"},
        )


class OrchestratedSubtask(BaseModel):
    """Single subtask specification inside an orchestrated multi-agent DAG."""

    id: str = Field(..., description="Unique subtask ID (e.g. 'backend', 'frontend', 'tests').")
    role: str = Field(..., description=f"Specialist role: {', '.join(SPECIALIST_ROLES.keys())}")
    task: str = Field(..., description="Self-contained instructions for this specialist.")
    depends_on: list[str] = Field(
        default_factory=list,
        description="IDs of subtasks that must finish before this one starts.",
    )
    owned_files: list[str] = Field(
        default_factory=list,
        description="Disjoint file paths/directories owned by this subtask to prevent conflicts.",
    )
    max_retries: int = Field(default=1, ge=0, le=3)
    on_failure: Literal["skip_dependents", "continue", "abort"] = Field(default="skip_dependents")


class OrchestrateTasksArgs(BaseModel):
    tasks: list[OrchestratedSubtask] = Field(
        ...,
        min_length=1,
        description=(
            "DAG of independent and dependent subtasks. Each subagent runs in its own isolated "
            "context window, communicates via shared board tools, and returns only a summary."
        ),
    )
    max_parallel_agents: int = Field(
        default=4,
        ge=1,
        le=8,
        description="Maximum number of specialist subagents allowed to run concurrently.",
    )


class OrchestrateTasksTool(BaseTool):
    """Divide a large project into a parallel multi-subagent DAG and return compact summaries."""

    name = "orchestrate_tasks"
    description = (
        "Split a large multi-part project (e.g. full-stack backend + frontend + tests) into a "
        "parallel DAG of specialist subagents. Each subagent has its own isolated context window, "
        "cannot clobber another subagent's owned_files, and returns only a compact summary."
    )
    args_schema = OrchestrateTasksArgs
    permission = PermissionCategory.WRITE
    read_only = False
    timeout_seconds = 600.0

    def __init__(self, provider: BaseProvider, registry: ToolRegistry) -> None:
        self._provider = provider
        self._registry = registry

    def set_provider(self, provider: BaseProvider) -> None:
        self._provider = provider

    async def run(self, args: OrchestrateTasksArgs, ctx: ToolContext) -> ToolOutput:
        nodes = [
            SubtaskNode(
                id=t.id,
                role=t.role,
                task=t.task,
                depends_on=list(t.depends_on),
                owned_files=list(t.owned_files),
                max_retries=t.max_retries,
                on_failure=t.on_failure,
            )
            for t in args.tasks
        ]
        orch = Orchestrator(
            provider=self._provider,
            registry=self._registry,
            ctx=ctx,
            max_parallel_agents=args.max_parallel_agents,
        )
        try:
            results = await orch.run_dag(nodes)
        except (ValueError, RuntimeError) as exc:
            return ToolOutput(content=f"Orchestration failed: {exc}", is_error=True)

        lines: list[str] = [f"Orchestrated {len(results)} subtask(s) (isolated contexts):"]
        any_failed = False
        for t in args.tasks:
            res = results.get(t.id)
            if res is None:
                continue
            if res.skipped:
                status = "SKIPPED"
                any_failed = True
            elif res.success:
                status = "OK"
            else:
                status = "FAILED"
                any_failed = True
            summary = res.output.strip().replace("\n", " ")[:400]
            lines.append(f"- [{status}] {res.id} ({res.role}, attempts={res.attempts}): {summary}")
        return ToolOutput(
            content="\n".join(lines),
            is_error=any_failed,
            metadata={"usage": orch.total_usage.model_dump(), "component": "orchestrator"},
        )
