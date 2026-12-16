"""Specialist subagent definitions with scoped tool permissions."""

from __future__ import annotations

from devagent.engine.agent import AgentEngine, AgentResult
from devagent.providers.litellm_adapter import BaseProvider
from devagent.tools.base import ToolContext, ToolRegistry

SPECIALIST_ROLES: dict[str, tuple[str, bool]] = {
    "explorer": (
        "You are an Explorer specialist. Inspect the codebase and report findings concisely.",
        True,
    ),
    "planner": (
        "You are a Planner specialist. Design a step-by-step implementation plan with risks.",
        True,
    ),
    "coder": (
        "You are a Coder specialist. Implement the requested changes cleanly and minimally.",
        False,
    ),
    "tester": (
        "You are a Tester specialist. Write and run tests to verify behavior.",
        False,
    ),
    "debugger": (
        "You are a Debugger specialist. Diagnose root causes of failures and propose/apply fixes.",
        False,
    ),
    "reviewer": (
        "You are a Reviewer specialist. Review diffs and code for bugs, security, and quality.",
        True,
    ),
}


async def run_specialist(
    role_name: str,
    task: str,
    provider: BaseProvider,
    registry: ToolRegistry,
    ctx: ToolContext,
    max_turns: int = 12,
) -> AgentResult:
    """Run a scoped specialist subagent and return its result."""
    if role_name not in SPECIALIST_ROLES:
        raise ValueError(f"Unknown specialist role: {role_name}")
    prompt_prefix, read_only_only = SPECIALIST_ROLES[role_name]

    scoped_registry = ToolRegistry()
    for tool in registry.list_tools():
        if not read_only_only or tool.read_only:
            scoped_registry.register(tool)

    engine = AgentEngine(
        provider=provider,
        registry=scoped_registry,
        ctx=ctx,
        max_turns=max_turns,
    )
    return await engine.run(f"[{role_name.upper()} TASK]\n{prompt_prefix}\n\n{task}")
