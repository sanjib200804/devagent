"""Modular tool registry, base tool contract, and validated execution."""

from __future__ import annotations

import asyncio
import subprocess
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from opencode.security.boundaries import redact_secrets
from opencode.security.permissions import PermissionCategory, PermissionManager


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
    metadata: dict[str, Any] = field(default_factory=dict) if False else {}


class BaseTool(ABC):
    """Abstract base class for all agent tools."""

    name: str
    description: str
    args_schema: type[BaseModel]
    permission: PermissionCategory = PermissionCategory.READ
    timeout_seconds: float = 60.0
    read_only: bool = True

    @abstractmethod
    async def run(self, args: BaseModel, ctx: ToolContext) -> ToolOutput: ...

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

    def to_openai_tools(self) -> list[dict[str, Any]]:
        return [t.to_openai_schema() for t in self._tools.values()]

    async def execute(self, name: str, raw_args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        tool = self._tools.get(name)
        if tool is None:
            return ToolOutput(content=f"Unknown tool: {name}", is_error=True)

        try:
            validated = tool.args_schema.model_validate(raw_args)
        except ValidationError as exc:
            return ToolOutput(content=f"Invalid arguments for {name}: {exc}", is_error=True)

        summary = f"{name}({raw_args})"
        allowed = await ctx.permissions.check(tool.permission, name, summary)
        if not allowed:
            return ToolOutput(
                content=f"Permission denied for {name} ({tool.permission.value}).",
                is_error=True,
            )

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
