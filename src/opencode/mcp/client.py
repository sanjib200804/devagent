"""Lightweight MCP stdio client and tool adapter."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from pydantic import BaseModel, Field, create_model

from opencode.providers.config import MCPServerConfig
from opencode.security.permissions import PermissionCategory
from opencode.tools.base import BaseTool, ToolContext, ToolOutput, ToolRegistry


class MCPToolWrapper(BaseTool):
    """Wraps a discovered MCP tool so it participates in ToolRegistry & permissions."""

    permission = PermissionCategory.EXTERNAL
    read_only = False

    def __init__(self, server_name: str, tool_def: dict[str, Any], client: MCPClient) -> None:
        self.name = f"mcp_{server_name}_{tool_def['name']}"
        self.description = tool_def.get("description", f"MCP tool {tool_def['name']}")
        self._raw_name = tool_def["name"]
        self._client = client
        self.args_schema: type[BaseModel] = self._build_schema(
            f"{self.name}_Args", tool_def.get("inputSchema", {})
        )

    @staticmethod
    def _build_schema(model_name: str, input_schema: dict[str, Any]) -> type[BaseModel]:
        props = input_schema.get("properties", {})
        required = set(input_schema.get("required", []))
        type_map: dict[str, type[Any]] = {
            "string": str,
            "integer": int,
            "number": float,
            "boolean": bool,
            "array": list,
            "object": dict,
        }
        fields: dict[str, Any] = {}
        for fname, fspec in props.items():
            py_type = type_map.get(fspec.get("type", "string"), Any)
            desc = fspec.get("description", "")
            if fname in required:
                fields[fname] = (py_type, Field(..., description=desc))
            else:
                fields[fname] = (py_type | None, Field(default=None, description=desc))
        return create_model(model_name, **fields)

    async def run(self, args: BaseModel, ctx: ToolContext) -> ToolOutput:
        res = await self._client.call_tool(self._raw_name, args.model_dump())
        return ToolOutput(content=json.dumps(res))


class MCPClient:
    """Minimal JSON-RPC stdio client for MCP servers."""

    def __init__(self, name: str, config: MCPServerConfig) -> None:
        self.name = name
        self.config = config
        self._proc: asyncio.subprocess.Process | None = None
        self._req_id = 0

    async def connect(self) -> None:
        self._proc = await asyncio.create_subprocess_exec(
            self.config.command,
            *self.config.args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await self._rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}})

    async def _rpc(self, method: str, params: dict[str, Any]) -> Any:
        if not self._proc or not self._proc.stdin or not self._proc.stdout:
            raise RuntimeError(f"MCP server '{self.name}' is not connected.")
        self._req_id += 1
        payload = json.dumps({"jsonrpc": "2.0", "id": self._req_id, "method": method, "params": params})
        self._proc.stdin.write((payload + "\n").encode("utf-8"))
        await self._proc.stdin.drain()
        line = await asyncio.wait_for(self._proc.stdout.readline(), timeout=15.0)
        if not line:
            raise RuntimeError(f"MCP server '{self.name}' closed stdout.")
        data = json.loads(line.decode("utf-8"))
        if "error" in data:
            raise RuntimeError(f"MCP error: {data['error']}")
        return data.get("result", {})

    async def list_tools(self) -> list[dict[str, Any]]:
        res = await self._rpc("tools/list", {})
        return list(res.get("tools", []))

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        return await self._rpc("tools/call", {"name": name, "arguments": arguments})

    async def register_into(self, registry: ToolRegistry) -> int:
        tools = await self.list_tools()
        for t in tools:
            registry.register(MCPToolWrapper(self.name, t, self))
        return len(tools)

    async def close(self) -> None:
        if self._proc and self._proc.returncode is None:
            self._proc.terminate()
            await self._proc.wait()
