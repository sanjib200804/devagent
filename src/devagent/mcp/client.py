"""Lightweight MCP stdio client and tool adapter."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from typing import Any

import httpx
from pydantic import BaseModel, Field, create_model

from devagent.providers.config import MCPServerConfig
from devagent.security.permissions import PermissionCategory
from devagent.tools.base import BaseTool, ToolContext, ToolOutput, ToolRegistry


class MCPToolWrapper(BaseTool):
    """Wraps a discovered MCP tool so it participates in ToolRegistry & permissions."""

    permission = PermissionCategory.EXTERNAL

    def __init__(self, server_name: str, tool_def: dict[str, Any], client: MCPClient) -> None:
        self.name = f"mcp_{server_name}_{tool_def['name']}"
        self.description = tool_def.get("description", f"MCP tool {tool_def['name']}")
        self._raw_name = tool_def["name"]
        self._client = client
        annotations = tool_def.get("annotations") or {}
        self.read_only = bool(annotations.get("readOnlyHint", False))
        if self.read_only:
            self.permission = PermissionCategory.READ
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
        self._http: httpx.AsyncClient | None = None
        self._url: str | None = getattr(config, "url", None)
        self._req_id = 0
        self._io_lock = asyncio.Lock()

    async def connect(self) -> None:
        if self._url:
            headers: dict[str, str] = dict(getattr(self.config, "headers", {}) or {})
            token = getattr(self.config, "auth_token", None)
            if not token:
                token_url = getattr(self.config, "oauth_token_url", None)
                client_id = getattr(self.config, "oauth_client_id", None)
                client_secret = getattr(self.config, "oauth_client_secret", None)
                if token_url and client_id and client_secret:
                    async with httpx.AsyncClient(timeout=15.0) as auth_client:
                        tok_resp = await auth_client.post(
                            token_url,
                            data={
                                "grant_type": "client_credentials",
                                "client_id": client_id,
                                "client_secret": client_secret,
                            },
                        )
                        tok_resp.raise_for_status()
                        token = tok_resp.json().get("access_token")
            if token and "Authorization" not in headers:
                headers["Authorization"] = f"Bearer {token}"
            self._http = httpx.AsyncClient(timeout=15.0, headers=headers)
            await self._rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}})
            return
        self._proc = await asyncio.create_subprocess_exec(
            self.config.command,
            *self.config.args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={**os.environ, **self.config.env} if self.config.env else None,
        )
        await self._rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}})
        await self._notify("notifications/initialized", {})

    async def _notify(self, method: str, params: dict[str, Any]) -> None:
        """Send a JSON-RPC notification (no id, no response expected)."""
        notif_obj = {"jsonrpc": "2.0", "method": method, "params": params}
        if self._http and self._url:
            with contextlib.suppress(Exception):
                await self._http.post(self._url, json=notif_obj)
            return
        if not self._proc or not self._proc.stdin:
            return
        async with self._io_lock:
            self._proc.stdin.write((json.dumps(notif_obj) + "\n").encode("utf-8"))
            await self._proc.stdin.drain()

    async def _rpc(self, method: str, params: dict[str, Any]) -> Any:
        self._req_id += 1
        req_id = self._req_id
        req_obj = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
        if self._http and self._url:
            resp = await self._http.post(
                self._url,
                json=req_obj,
                headers={"Accept": "application/json, text/event-stream"},
            )
            resp.raise_for_status()
            ctype = resp.headers.get("content-type", "")
            data = self._parse_sse_json(resp.text) if "text/event-stream" in ctype else resp.json()
            if "error" in data:
                raise RuntimeError(f"MCP error: {data['error']}")
            return data.get("result", {})

        if not self._proc or not self._proc.stdin or not self._proc.stdout:
            raise RuntimeError(f"MCP server '{self.name}' is not connected.")
        payload = json.dumps(req_obj)
        async with self._io_lock:
            self._proc.stdin.write((payload + "\n").encode("utf-8"))
            await self._proc.stdin.drain()
            while True:
                line = await asyncio.wait_for(self._proc.stdout.readline(), timeout=15.0)
                if not line:
                    raise RuntimeError(f"MCP server '{self.name}' closed stdout.")
                data = json.loads(line.decode("utf-8"))
                # Skip server-initiated JSON-RPC notifications that have no matching id
                if "id" not in data or data.get("id") != req_id:
                    continue
                if "error" in data:
                    raise RuntimeError(f"MCP error: {data['error']}")
                return data.get("result", {})

    @staticmethod
    def _parse_sse_json(body: str) -> dict[str, Any]:
        """Extract the last JSON-RPC payload from an SSE text/event-stream response."""
        last_data: dict[str, Any] = {}
        for line in body.splitlines():
            if line.startswith("data:"):
                payload = line[5:].strip()
                if payload and payload != "[DONE]":
                    last_data = json.loads(payload)
        return last_data

    async def list_tools(self) -> list[dict[str, Any]]:
        res = await self._rpc("tools/list", {})
        return list(res.get("tools", []))

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        return await self._rpc("tools/call", {"name": name, "arguments": arguments})

    async def register_into(self, registry: ToolRegistry, defer_schemas: bool = False) -> int:
        tools = await self.list_tools()
        for t in tools:
            if defer_schemas:
                # Preserve parameter names/types while trimming verbose descriptions to save tokens
                raw_schema = t.get("inputSchema", {}) or {}
                slim_props = {
                    k: {"type": v.get("type", "string")}
                    for k, v in (raw_schema.get("properties") or {}).items()
                    if isinstance(v, dict)
                }
                tool_def = {
                    "name": t["name"],
                    "description": (t.get("description", "") or "")[:160],
                    "inputSchema": {
                        "type": "object",
                        "properties": slim_props,
                        "required": raw_schema.get("required", []),
                    },
                }
            else:
                tool_def = t
            registry.register(MCPToolWrapper(self.name, tool_def, self))
        return len(tools)

    async def close(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None
        if self._proc and self._proc.returncode is None:
            self._proc.terminate()
            try:
                await asyncio.wait_for(self._proc.wait(), timeout=5.0)
            except TimeoutError:
                self._proc.kill()
                await self._proc.wait()
