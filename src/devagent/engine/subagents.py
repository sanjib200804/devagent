"""Specialist subagent definitions with scoped tool permissions."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import replace
from pathlib import Path

import yaml

from devagent.engine.agent import AgentEngine, AgentResult
from devagent.providers.litellm_adapter import BaseProvider
from devagent.security.boundaries import resolve_workspace_path
from devagent.tools.base import BaseTool, DiscoverToolsTool, ToolContext, ToolRegistry
from devagent.tools.git_tools import run_git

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

ROLE_TOOL_ALLOWLISTS: dict[str, frozenset[str]] = {
    "explorer": frozenset(
        {
            "read_file",
            "list_directory",
            "search_files",
            "search_content",
            "build_repo_map",
            "inspect_project_structure",
            "inspect_symbols",
            "inspect_imports",
            "find_references",
            "detect_project_type",
            "detect_framework",
            "post_message",
            "read_messages",
        }
    ),
    "planner": frozenset(
        {
            "read_file",
            "list_directory",
            "search_files",
            "search_content",
            "build_repo_map",
            "inspect_project_structure",
            "inspect_dependencies",
            "inspect_configuration",
            "detect_project_type",
            "detect_framework",
            "post_message",
            "read_messages",
        }
    ),
    "reviewer": frozenset(
        {
            "read_file",
            "list_directory",
            "search_files",
            "search_content",
            "git_status",
            "git_diff",
            "git_log",
            "git_show",
            "lsp_diagnostics",
            "find_references",
            "post_message",
            "read_messages",
        }
    ),
    "coder": frozenset(
        {
            "read_file",
            "write_file",
            "create_file",
            "create_directory",
            "edit_file",
            "edit_file_lines",
            "apply_patch",
            "delete_file",
            "move_file",
            "list_directory",
            "search_files",
            "search_content",
            "execute_tests",
            "execute_command",
            "execute_linter",
            "execute_typecheck",
            "execute_build",
            "lsp_diagnostics",
            "git_status",
            "git_diff",
            "post_message",
            "read_messages",
        }
    ),
    "debugger": frozenset(
        {
            "read_file",
            "write_file",
            "create_directory",
            "edit_file",
            "edit_file_lines",
            "apply_patch",
            "list_directory",
            "search_files",
            "search_content",
            "execute_tests",
            "execute_command",
            "execute_python",
            "execute_linter",
            "execute_typecheck",
            "lsp_diagnostics",
            "git_status",
            "git_diff",
            "git_log",
            "find_references",
            "inspect_symbols",
            "post_message",
            "read_messages",
        }
    ),
    "tester": frozenset(
        {
            "read_file",
            "write_file",
            "create_directory",
            "create_file",
            "edit_file",
            "edit_file_lines",
            "apply_patch",
            "list_directory",
            "search_files",
            "search_content",
            "execute_tests",
            "execute_command",
            "execute_linter",
            "execute_typecheck",
            "lsp_diagnostics",
            "post_message",
            "read_messages",
        }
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
    max_turns: int = 0,
    use_worktree: bool = False,
    extra_tools: list[BaseTool] | None = None,
) -> AgentResult:
    """Run a scoped specialist subagent (built-in or .devagent/agents/*.md) and return its result."""
    # Custom agents must not replace the safety properties of built-in roles.
    roles = {**load_custom_agents(ctx.workspace), **SPECIALIST_ROLES}
    if role_name not in roles:
        raise ValueError(f"Unknown specialist role: {role_name}")
    prompt_prefix, read_only_only = roles[role_name]

    scoped_registry = ToolRegistry()
    allowlist = ROLE_TOOL_ALLOWLISTS.get(role_name)
    for tool in registry.list_tools():
        if isinstance(tool, DiscoverToolsTool):
            # Discovery must only inspect the tools available to this specialist.
            scoped_registry.register(DiscoverToolsTool(scoped_registry))
            continue
        if read_only_only and not tool.read_only:
            continue
        if allowlist is not None and tool.name not in allowlist:
            continue
        scoped_registry.register(tool)
    if extra_tools:
        for tool in extra_tools:
            scoped_registry.register(tool)

    worktree_dir: Path | None = None
    initial_revision = ""
    run_ctx = replace(ctx, failed_commands={})
    if use_worktree and not read_only_only and not ctx.permissions.read_only:
        wt_name = f"subagent-{uuid.uuid4().hex[:8]}"
        worktree_dir = resolve_workspace_path(ctx.workspace, f".devagent/worktrees/{wt_name}")
        worktree_dir.parent.mkdir(parents=True, exist_ok=True)
        code, output = await run_git(["worktree", "add", "--detach", str(worktree_dir)], ctx.workspace)
        if code:
            raise RuntimeError(f"Could not create isolated worktree: {output}")
        run_ctx = replace(ctx, workspace=worktree_dir, checkpoint=None, failed_commands={})
        code, initial_revision = await run_git(["rev-parse", "HEAD"], worktree_dir)
        if code:
            raise RuntimeError(f"Cannot inspect worktree revision; preserved at {worktree_dir}")

    preserve_worktree = True
    try:
        engine = AgentEngine(
            provider=provider,
            registry=scoped_registry,
            ctx=run_ctx,
            max_turns=max_turns,
            max_budget_usd=ctx.max_budget_usd,
            shared_checkpoint=run_ctx.checkpoint is not None,
            max_total_tokens=ctx.max_total_tokens,
        )
        result = await engine.run(f"[{role_name.upper()} TASK]\n{prompt_prefix}\n\n{task}")
        if worktree_dir is not None and worktree_dir.exists():
            status_code, status = await run_git(["status", "--porcelain"], worktree_dir)
            head_code, revision = await run_git(["rev-parse", "HEAD"], worktree_dir)
            preserve_worktree = bool(status_code or head_code or status or revision != initial_revision)
            if preserve_worktree:
                result.final_text = (
                    f"{result.final_text}\n\n[Worktree preserved with changes at {worktree_dir}]"
                ).strip()

        return result
    finally:
        if worktree_dir is not None and worktree_dir.exists() and not preserve_worktree:
            await run_git(["worktree", "remove", str(worktree_dir)], ctx.workspace)



async def run_parallel_specialists(
    tasks: list[tuple[str, str]],
    provider: BaseProvider,
    registry: ToolRegistry,
    ctx: ToolContext,
    max_turns: int = 0,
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
    max_turns: int = 0,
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
