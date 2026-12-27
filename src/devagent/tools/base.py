"""Modular tool registry, base tool contract, and validated execution."""

from __future__ import annotations

import asyncio
import subprocess
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from devagent.security.boundaries import redact_secrets
from devagent.security.permissions import PermissionCategory, PermissionManager


@dataclass
class ToolContext:
    """Runtime context passed to every tool execution."""

    workspace: Path
    permissions: PermissionManager
    processes: dict[int, subprocess.Popen[str]] = field(default_factory=dict)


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
    timeout_seconds: float = 60.0
    read_only: bool = True

    @abstractmethod
    async def run(self, args: Any, ctx: ToolContext) -> ToolOutput: ...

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
            return ToolOutput(content=f"Unknown tool: {name}", is_error=True)

        try:
            validated = tool.args_schema.model_validate(raw_args)
        except ValidationError as exc:
            return ToolOutput(content=f"Invalid arguments for {name}: {exc}", is_error=True)

        target_val = (
            raw_args.get("command")
            or raw_args.get("path")
            or raw_args.get("file_path")
            or raw_args.get("url")
            or ""
        )
        summary = str(target_val) if target_val else f"{name}({raw_args})"
        allowed, reason = await ctx.permissions.check_with_reason(tool.permission, name, summary)
        if not allowed:
            msg = f"Permission denied for {name} ({tool.permission.value})."
            if reason:
                msg += f" User/policy feedback: {reason}"
            return ToolOutput(content=msg, is_error=True)

        try:
            result = await asyncio.wait_for(
                tool.run(validated, ctx),
                timeout=tool.timeout_seconds,
            )
            result.content = redact_secrets(result.content)
            return result
        except TimeoutError:
            return ToolOutput(
                content=f"Tool {name} timed out after {tool.timeout_seconds}s.",
                is_error=True,
            )
        except Exception as exc:
            return ToolOutput(
                content=redact_secrets(f"Tool {name} failed: {exc}"),
                is_error=True,
            )


CORE_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "read_file",
        "write_file",
        "create_file",
        "edit_file",
        "edit_file_lines",
        "apply_patch",
        "list_directory",
        "search_files",
        "search_content",
        "execute_command",
        "execute_tests",
        "todo_write",
        "delegate_subagent",
        "orchestrate_tasks",
        "post_message",
        "read_messages",
    }
)

_TOOL_GROUPS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "git": (
        frozenset({"git", "commit", "branch", "diff", "merge", "stash", "push", "pull", "restore", "log"}),
        frozenset({"git_status", "git_diff", "git_log", "git_branch", "git_show", "git_commit", "git_restore"}),
    ),
    "browser": (
        frozenset({"browser", "playwright", "screenshot", "click", "localhost", "webpage", "dom"}),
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
        frozenset({"delete", "remove", "rename", "move", "metadata", "skill", "install"}),
        frozenset({"delete_file", "move_file", "get_file_metadata", "install_skill"}),
    ),
}

_ALL_GROUPED_TOOLS: frozenset[str] = frozenset().union(*(tools for _, tools in _TOOL_GROUPS.values()))


def select_tools_for_prompt(prompt: str, registry: ToolRegistry) -> set[str]:
    """Select a token-efficient tool subset matching the prompt plus core & custom/MCP tools."""
    words = {w.strip(".,:;!?()[]{}'\"`/\\").lower() for w in prompt.split()}
    selected: set[str] = set(CORE_TOOL_NAMES)
    for keywords, tools in _TOOL_GROUPS.values():
        if words & keywords:
            selected.update(tools)

    # Always keep custom/MCP/board tools not belonging to built-in grouped sets
    for tool in registry.list_tools():
        if tool.name not in _ALL_GROUPED_TOOLS:
            selected.add(tool.name)
    return {name for name in selected if registry.get(name) is not None}
