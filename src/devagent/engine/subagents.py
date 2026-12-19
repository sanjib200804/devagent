"""Specialist subagent definitions with scoped tool permissions."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

import yaml

from devagent.engine.agent import AgentEngine, AgentResult
from devagent.providers.litellm_adapter import BaseProvider
from devagent.tools.base import BaseTool, ToolContext, ToolRegistry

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


def load_custom_agents(workspace: Path) -> dict[str, tuple[str, bool]]:
    """Load custom agent definitions from .devagent/agents/*.md."""
    agents: dict[str, tuple[str, bool]] = {}
    agents_dir = workspace / ".devagent" / "agents"
    if not agents_dir.is_dir():
        return agents
    for md_file in agents_dir.glob("*.md"):
        try:
            raw = md_file.read_text(encoding="utf-8")
            read_only = False
            prompt = raw.strip()
            if raw.startswith("---"):
                parts = raw.split("---", 2)
                if len(parts) == 3:
                    meta = yaml.safe_load(parts[1]) or {}
                    if isinstance(meta, dict):
                        read_only = bool(meta.get("read_only", False))
                    prompt = parts[2].strip()
            agents[md_file.stem] = (prompt, read_only)
        except OSError:
            continue
    return agents


async def run_specialist(
    role_name: str,
    task: str,
    provider: BaseProvider,
    registry: ToolRegistry,
    ctx: ToolContext,
    max_turns: int = 12,
    use_worktree: bool = False,
    extra_tools: list[BaseTool] | None = None,
) -> AgentResult:
    """Run a scoped specialist subagent (built-in or .devagent/agents/*.md) and return its result."""
    roles = {**SPECIALIST_ROLES, **load_custom_agents(ctx.workspace)}
    if role_name not in roles:
        raise ValueError(f"Unknown specialist role: {role_name}")
    prompt_prefix, read_only_only = roles[role_name]

    scoped_registry = ToolRegistry()
    for tool in registry.list_tools():
        if not read_only_only or tool.read_only:
            scoped_registry.register(tool)
    if extra_tools:
        for tool in extra_tools:
            scoped_registry.register(tool)

    worktree_dir: Path | None = None
    run_ctx = ctx
    if use_worktree and not read_only_only:
        wt_name = f"subagent-{uuid.uuid4().hex[:8]}"
        worktree_dir = ctx.workspace / ".devagent" / "worktrees" / wt_name
        worktree_dir.parent.mkdir(parents=True, exist_ok=True)
        proc = await asyncio.create_subprocess_exec(
            "git",
            "worktree",
            "add",
            "--detach",
            str(worktree_dir),
            cwd=str(ctx.workspace),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await proc.wait()
        if proc.returncode == 0:
            run_ctx = ToolContext(workspace=worktree_dir, permissions=ctx.permissions)
        else:
            worktree_dir = None

    try:
        engine = AgentEngine(
            provider=provider,
            registry=scoped_registry,
            ctx=run_ctx,
            max_turns=max_turns,
        )
        return await engine.run(f"[{role_name.upper()} TASK]\n{prompt_prefix}\n\n{task}")
    finally:
        if worktree_dir is not None and worktree_dir.exists():
            cleanup = await asyncio.create_subprocess_exec(
                "git",
                "worktree",
                "remove",
                "--force",
                str(worktree_dir),
                cwd=str(ctx.workspace),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await cleanup.wait()


async def run_parallel_specialists(
    tasks: list[tuple[str, str]],
    provider: BaseProvider,
    registry: ToolRegistry,
    ctx: ToolContext,
    max_turns: int = 12,
    use_worktree: bool = True,
) -> list[AgentResult]:
    """Run multiple (role_name, task) specialists concurrently via asyncio.gather."""
    coros = [
        run_specialist(
            role_name=role,
            task=task,
            provider=provider,
            registry=registry,
            ctx=ctx,
            max_turns=max_turns,
            use_worktree=use_worktree,
        )
        for role, task in tasks
    ]
    return list(await asyncio.gather(*coros))


async def race_specialists(
    role_name: str,
    task: str,
    provider: BaseProvider,
    registry: ToolRegistry,
    ctx: ToolContext,
    n: int = 2,
    max_turns: int = 12,
    use_worktree: bool = True,
) -> AgentResult:
    """Run `n` specialist subagents concurrently and return the first completed non-cancelled result."""
    tasks = [
        asyncio.create_task(
            run_specialist(
                role_name=role_name,
                task=task,
                provider=provider,
                registry=registry,
                ctx=ctx,
                max_turns=max_turns,
                use_worktree=use_worktree,
            )
        )
        for _ in range(max(1, n))
    ]
    winner: AgentResult | None = None
    try:
        for coro in asyncio.as_completed(tasks):
            res = await coro
            if not res.cancelled:
                winner = res
                break
    finally:
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    if winner is not None:
        return winner
    return AgentResult(final_text="All racing specialists were cancelled.", turns=0, cancelled=True)
