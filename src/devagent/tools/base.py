"""Modular tool registry, base tool contract, and validated execution."""

from __future__ import annotations

import asyncio
import fnmatch
import os
import re
import subprocess
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from devagent.memory.checkpoints import TurnCheckpoint
from devagent.security.boundaries import redact_secrets, resolve_workspace_path
from devagent.security.permissions import PermissionCategory, PermissionManager


@dataclass
class ToolContext:
    """Runtime context passed to every tool execution."""

    workspace: Path
    permissions: PermissionManager
    processes: dict[int, subprocess.Popen[str]] = field(default_factory=dict)
    process_logs: dict[int, Path] = field(default_factory=dict)
    checkpoint: TurnCheckpoint | None = None
    owned_files: tuple[str, ...] | None = None
    max_turns: int = 0
    max_budget_usd: float | None = None
    test_command: str | None = None
    lint_command: str | None = None
    typecheck_command: str | None = None
    max_total_tokens: int | None = None
    failed_commands: dict[tuple[str, float], ToolOutput] = field(default_factory=dict)
    edited_files: set[Path] = field(default_factory=set)
    failed_tests: dict[tuple[str, ...], ToolOutput] = field(default_factory=dict)
    root_folder: str | None = None


FILE_EDIT_TOOLS = frozenset({"write_file", "create_file", "edit_file", "edit_file_lines",
                             "apply_patch", "move_file", "delete_file", "git_restore"})
WORKSPACE_WRITE_TOOLS = FILE_EDIT_TOOLS | {"create_directory"}
LOCAL_PATH_TOOLS = WORKSPACE_WRITE_TOOLS | {"read_file", "list_directory", "search_files", "search_content",
                                     "get_file_metadata", "inspect_imports", "inspect_symbols", "lsp_diagnostics", "browser_inspect"}


def tool_paths(args: dict[str, Any]) -> list[str]:
    paths = [args[key] for key in ("path", "file_path", "source", "destination", "screenshot_path")
             if isinstance(args.get(key), str) and args[key]]
    hunks = args.get("hunks")
    files = args.get("files")
    paths.extend(h["path"] for h in (hunks if isinstance(hunks, list) else [])
                 if isinstance(h, dict) and isinstance(h.get("path"), str))
    paths.extend(p for p in (files if isinstance(files, list) else []) if isinstance(p, str))
    return list(dict.fromkeys(paths))


def owns_path(ctx: ToolContext, target: str) -> bool:
    rel = os.path.normcase(resolve_workspace_path(ctx.workspace, target).relative_to(ctx.workspace.resolve()).as_posix())
    for pattern in ctx.owned_files or ():
        normalized = os.path.normcase(pattern.replace("\\", "/").removeprefix("./").rstrip("/"))
        if rel == normalized or rel.startswith(normalized + "/") or fnmatch.fnmatchcase(rel, normalized):
            return True
    return False


class ToolOutput(BaseModel):
    """Structured result from a tool execution."""

    content: str
    is_error: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)


class BaseTool(ABC):
    """Abstract base class for all agent tools."""

    name: str
    description: str
    args_schema: type[BaseModel]
    permission: PermissionCategory = PermissionCategory.READ
    timeout_seconds: float | None = 60.0
    read_only: bool = True

    def available_in(self, ctx: ToolContext) -> bool:
        return not ctx.permissions.read_only or (self.read_only and self.permission == PermissionCategory.READ)

    @abstractmethod
    async def run(self, args: Any, ctx: ToolContext) -> ToolOutput: ...

    def preflight(self, args: Any, ctx: ToolContext) -> ToolOutput | None:
        """Reject invalid operations without side effects or permission prompts."""
        return None

    def to_openai_schema(self) -> dict[str, Any]:
        schema = self.args_schema.model_json_schema()
        schema.pop("title", None)
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": schema,
            },
        }


class ToolRegistry:
    """Registry of available tools with validation, permission checks, and timeouts."""

    def __init__(self) -> None:
        self._tools: dict[str, BaseTool] = {}

    def register(self, tool: BaseTool) -> None:
        self._tools[tool.name] = tool

    def get(self, name: str) -> BaseTool | None:
        return self._tools.get(name)

    def list_tools(self) -> list[BaseTool]:
        return list(self._tools.values())

    def to_openai_tools(self, allowed_names: set[str] | None = None) -> list[dict[str, Any]]:
        if allowed_names is None:
            return [t.to_openai_schema() for t in self._tools.values()]
        return [t.to_openai_schema() for name, t in self._tools.items() if name in allowed_names]

    async def execute(self, name: str, raw_args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        tool = self._tools.get(name)
        if tool is None:
            directory_alias = name in {"mkdir", "make_directory", "create_folder"}
            hint = ("Use create_directory(path=...) to create a folder. write_file creates parent directories automatically."
                    if directory_alias else "Call discover_tools to find the correct registered tool; do not invent tool names.")
            return ToolOutput(content=f"Unknown tool: {name}. {hint}", is_error=True,
                              metadata={"retry_with": "create_directory" if directory_alias else "discover_tools"})

        if not tool.available_in(ctx):
            return ToolOutput(content=f"Blocked by read-only sandbox mode: {name}.", is_error=True)
        if name == "create_directory" and ctx.root_folder and raw_args.get("path") == f"/{ctx.root_folder}":
            # Only the exact folder requested at the workspace root can use this shorthand.
            raw_args = {**raw_args, "path": ctx.root_folder}
        try:
            validated = tool.args_schema.model_validate(raw_args)
        except ValidationError as exc:
            return ToolOutput(content=f"Invalid arguments for {name}: {exc}", is_error=True)

        rejected = tool.preflight(validated, ctx)
        if rejected is not None:
            rejected.content = redact_secrets(rejected.content)
            return rejected
        command_key = None
        if name == "execute_command":
            command_args = validated.model_dump()
            command_key = (str(command_args["command"]).strip(), float(command_args["timeout"]))
            if command_key in ctx.failed_commands:
                previous = ctx.failed_commands[command_key]
                return ToolOutput(content="Not rerun: this command already failed without intervening file changes. "
                                  "Fix the cause or use a different tool instead of repeating it.\n" + previous.content,
                                  is_error=True, metadata={"repeat_blocked": True})

        paths = tool_paths(validated.model_dump())
        try:
            if ctx.root_folder and name in WORKSPACE_WRITE_TOOLS:
                folder = os.path.normcase(ctx.root_folder)
                for target in paths:
                    relative = resolve_workspace_path(ctx.workspace, target).relative_to(ctx.workspace.resolve())
                    parts = [os.path.normcase(part) for part in relative.parts]
                    if folder in parts[1:] and parts[0] != folder:
                        correction = (
                            f"Use create_directory(path='{ctx.root_folder}')."
                            if name == "create_directory"
                            else f"Start this path with '{ctx.root_folder}/'."
                        )
                        return ToolOutput(
                            content=f"The requested folder '{ctx.root_folder}' belongs at the workspace root. "
                            f"{correction}",
                            is_error=True, metadata={"retry_with": name},
                        )
            if (ctx.owned_files is not None and not tool.read_only
                    and (name not in WORKSPACE_WRITE_TOOLS or not paths or not all(owns_path(ctx, p) for p in paths))):
                return ToolOutput(content="Blocked: tool writes outside this worker's owned_files. Run verification in the parent agent.", is_error=True)
        except (ValueError, PermissionError) as exc:
            return ToolOutput(content=str(exc), is_error=True)
        target_val = (
            raw_args.get("command")
            or raw_args.get("path")
            or raw_args.get("file_path")
            or raw_args.get("url")
            or ""
        )
        summaries = list(paths)
        test_commands: dict[str, str] = {}
        if name == "execute_tests":
            from devagent.tools.terminal import TestArgs

            if isinstance(validated, TestArgs):
                for project, cmd in validated.checks(ctx):
                    label = project.relative_to(ctx.workspace.resolve()).as_posix()
                    summary = cmd if label == "." else f"{cmd} (cwd {label})"
                    test_commands[summary] = cmd
                summaries.extend(test_commands)
                target_val = ""
        if name in {"execute_tests", "execute_linter", "execute_typecheck"} and not target_val and not summaries:
            from devagent.tools.terminal import default_check_command

            kind = {"execute_tests": "test", "execute_linter": "lint", "execute_typecheck": "typecheck"}[name]
            try:
                target_val = default_check_command(ctx, kind)
            except (OSError, ValueError) as exc:
                return ToolOutput(content=str(exc), is_error=True)
        if target_val and str(target_val) not in summaries:
            summaries.append(str(target_val))
        if not summaries:
            summaries = [f"{name}({redact_secrets(str(raw_args))})"]
        test_key = tuple(summaries) if name == "execute_tests" else ()
        if test_key in ctx.failed_tests:
            previous = ctx.failed_tests[test_key]
            return ToolOutput(
                content="Verification stopped because the same tests already failed without intervening changes.\n"
                + previous.content,
                is_error=True, metadata={"repeat_blocked": True},
            )
        for summary in summaries:
            aliases = [test_commands[summary]] if summary in test_commands else []
            if name in LOCAL_PATH_TOOLS and summary in paths:
                try:
                    resolved = resolve_workspace_path(ctx.workspace, summary)
                    aliases = [str(resolved), resolved.relative_to(ctx.workspace.resolve()).as_posix()]
                except (ValueError, PermissionError) as exc:
                    return ToolOutput(content=str(exc), is_error=True)
            allowed, reason = await ctx.permissions.check_with_reason(tool.permission, name, summary, aliases)
            if not allowed:
                msg = f"Permission denied for {name} ({tool.permission.value})."
                if reason:
                    msg += f" User/policy feedback: {reason}"
                return ToolOutput(content=msg, is_error=True, metadata={"permission_denied": True})

        timeout = tool.timeout_seconds
        if test_commands and timeout is not None:
            timeout *= len(test_commands)
        snapshots: dict[Path, bytes | None] = {}
        try:
            if ctx.checkpoint is not None and name in FILE_EDIT_TOOLS:
                for target in paths:
                    path = resolve_workspace_path(ctx.workspace, target)
                    ctx.checkpoint.snapshot(path)
                    snapshots[path] = ctx.checkpoint.expected.get(path, ctx.checkpoint.originals[path])
            result = await asyncio.wait_for(
                tool.run(validated, ctx),
                timeout=timeout,
            )
            result.content = redact_secrets(result.content)
            if name in FILE_EDIT_TOOLS and not result.is_error:
                ctx.edited_files.update(resolve_workspace_path(ctx.workspace, path) for path in paths)
                if ctx.checkpoint is None:
                    ctx.failed_tests.clear()
            if command_key is not None:
                if result.is_error:
                    ctx.failed_commands[command_key] = result.model_copy(update={"content": result.content[:4000]}, deep=True)
                else:
                    ctx.failed_commands.pop(command_key, None)
            if not tool.read_only and not result.is_error:
                ctx.failed_commands.clear()
        except TimeoutError:
            result = ToolOutput(
                content=f"Tool {name} timed out after {timeout}s.",
                is_error=True,
            )
        except Exception as exc:
            result = ToolOutput(
                content=redact_secrets(f"Tool {name} failed: {exc}"),
                is_error=True,
            )
        finally:
            if ctx.checkpoint is not None:
                for path, before in snapshots.items():
                    ctx.checkpoint.seal(path)
                    if ctx.checkpoint.expected.get(path, ctx.checkpoint.originals.get(path)) != before:
                        ctx.failed_tests.clear()
        if test_key and result.is_error:
            ctx.failed_tests[test_key] = result.model_copy(update={"content": result.content[:4000]})
        return result


CORE_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "read_file",
        "write_file",
        "edit_file",
        "apply_patch",
        "list_directory",
        "create_directory",
        "search_files",
        "search_content",
        "execute_command",
        "execute_tests",
        "todo_write",
        "discover_tools",
        "read_tool_output",
        "search_code",
        "post_message",
        "read_messages",
    }
)

_TOOL_GROUPS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "delegation": (
        frozenset({"delegate", "explore", "parallel", "subagent", "subagents", "orchestrate", "swarm"}),
        frozenset({"delegate_subagent", "orchestrate_tasks"}),
    ),
    "git": (
        frozenset({"git", "commit", "commits", "branch", "diff", "merge", "stash", "push", "pull", "restore", "log"}),
        frozenset({"git_status", "git_diff", "git_log", "git_branch", "git_show", "git_commit", "git_restore"}),
    ),
    "browser": (
        frozenset({"browser", "playwright", "screenshot", "screenshots", "click", "localhost", "webpage", "page", "dom"}),
        frozenset({"browser_inspect"}),
    ),
    "web": (
        frozenset({"url", "web", "online", "fetch", "http", "https", "docs", "browse"}),
        frozenset({"fetch_url", "web_search"}),
    ),
    "intelligence": (
        frozenset({"lint", "type", "lsp", "pyright", "ruff", "symbol", "reference", "map", "architecture", "structure", "dependency", "dependencies", "import", "overview", "audit", "framework"}),
        frozenset({"lsp_diagnostics", "build_repo_map", "detect_project_type", "detect_framework", "inspect_dependencies", "inspect_imports", "inspect_symbols", "inspect_project_structure", "inspect_configuration", "find_references"}),
    ),
    "process": (
        frozenset({"server", "background", "process", "build", "lint", "typecheck", "python", "daemon", "port"}),
        frozenset({"start_background_process", "inspect_process", "terminate_process", "execute_build", "execute_linter", "execute_typecheck", "execute_python"}),
    ),
    "fileops": (
        frozenset({"delete", "remove", "rename", "move", "metadata", "skill", "skills", "install", "create", "lines"}),
        frozenset({"create_file", "edit_file_lines", "delete_file", "move_file", "get_file_metadata", "install_skill", "load_skill"}),
    ),
}

_ALL_GROUPED_TOOLS: frozenset[str] = frozenset().union(*(tools for _, tools in _TOOL_GROUPS.values()))


def _matching_tools(prompt: str, registry: ToolRegistry) -> set[str]:
    text = prompt.casefold()
    words = set(re.findall(r"\w+", text))
    matches: set[str] = set()
    for group, (keywords, tools) in _TOOL_GROUPS.items():
        if group in words or words & keywords:
            matches.update(tools)
    if re.search(r"\b(?:show|review|inspect|compare)\s+(?:the\s+)?changes\b", text):
        matches.add("git_diff")
    for tool in registry.list_tools():
        name = tool.name.casefold()
        if name in words:
            matches.add(tool.name)
        elif name.startswith("mcp_"):
            # Match a server or capability name without loading every MCP schema.
            parts = set(re.split(r"[_-]+", name.removeprefix("mcp_")))
            if words & (parts - {"get", "list", "read", "write", "search", "create", "update", "delete"}):
                matches.add(tool.name)
    return matches


def select_tools_for_prompt(prompt: str, registry: ToolRegistry) -> set[str]:
    """Keep core and custom tools available and select optional schemas per request."""
    selected = CORE_TOOL_NAMES | _matching_tools(prompt, registry)
    return {
        tool.name for tool in registry.list_tools()
        if tool.name in selected
        or (tool.name not in _ALL_GROUPED_TOOLS and not tool.name.startswith("mcp_"))
    }


class DiscoverToolsArgs(BaseModel):
    query: str = Field(description="Capability needed, e.g. browser, git, lint, or delegate")


class DiscoverToolsTool(BaseTool):
    name = "discover_tools"
    description = "Find optional tools and make their schemas available on the next turn."
    args_schema = DiscoverToolsArgs

    def __init__(self, registry: ToolRegistry) -> None:
        self.registry = registry

    async def run(self, args: DiscoverToolsArgs, ctx: ToolContext) -> ToolOutput:
        query = args.query.strip().casefold()
        matches = _matching_tools(query, self.registry) - CORE_TOOL_NAMES
        candidates = [
            tool for tool in self.registry.list_tools()
            if tool.available_in(ctx) and query and (tool.name in matches or query in tool.name.casefold()
                          or query in tool.description.casefold())
        ]
        candidates.sort(key=lambda tool: (
            tool.name.casefold() != query, query not in tool.name.casefold(), tool.name
        ))
        found = candidates[:10]
        return ToolOutput(
            content="\n".join(f"{tool.name}: {tool.description}" for tool in found)
            or "No matching tools. Try a capability or tool name.",
            metadata={"load_tools": [tool.name for tool in found]},
        )
