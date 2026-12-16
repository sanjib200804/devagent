"""Tool for delegating scoped tasks to specialist subagents."""

from __future__ import annotations

from pydantic import BaseModel, Field

from devagent.engine.subagents import SPECIALIST_ROLES, run_specialist
from devagent.providers.litellm_adapter import BaseProvider
from devagent.security.permissions import PermissionCategory
from devagent.tools.base import BaseTool, ToolContext, ToolOutput, ToolRegistry


class DelegateSubagentArgs(BaseModel):
    role: str = Field(..., description=f"Specialist role: {', '.join(SPECIALIST_ROLES.keys())}")
    task: str = Field(..., description="Clear task description for the specialist.")


class DelegateSubagentTool(BaseTool):
    name = "delegate_subagent"
    description = "Delegate a focused subtask to an isolated specialist subagent."
    args_schema = DelegateSubagentArgs
    permission = PermissionCategory.READ
    read_only = False
    timeout_seconds = 180.0

    def __init__(self, provider: BaseProvider, registry: ToolRegistry) -> None:
        self._provider = provider
        self._registry = registry

    async def run(self, args: DelegateSubagentArgs, ctx: ToolContext) -> ToolOutput:
        res = await run_specialist(
            role_name=args.role,
            task=args.task,
            provider=self._provider,
            registry=self._registry,
            ctx=ctx,
        )
        return ToolOutput(content=res.final_text)
