from pathlib import Path

from devagent.engine.agent import AgentCallbacks, AgentEngine
from devagent.mcp.client import MCPClient, MCPToolWrapper
from devagent.providers.config import MCPServerConfig
from devagent.providers.litellm_adapter import MockProvider
from devagent.providers.types import LLMResponse
from devagent.security.permissions import PermissionManager
from devagent.tools import ToolContext, build_default_registry


def test_mcp_dynamic_schema() -> None:
    client = MCPClient("fs", MCPServerConfig(command="echo"))
    wrapper = MCPToolWrapper(
        "fs",
        {
            "name": "read_doc",
            "description": "Read a doc",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "doc_id": {"type": "string", "description": "Document ID"},
                    "limit": {"type": "integer"},
                },
                "required": ["doc_id"],
            },
        },
        client,
    )
    fields = wrapper.args_schema.model_fields
    assert "doc_id" in fields
    assert "limit" in fields
    assert fields["doc_id"].is_required()
    assert not fields["limit"].is_required()


async def test_agent_streaming_mode(tmp_path: Path) -> None:
    streamed: list[str] = []
    provider = MockProvider(responses=[LLMResponse(content="Hello streamed!", finish_reason="stop")])
    reg = build_default_registry()
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    engine = AgentEngine(
        provider=provider,
        registry=reg,
        ctx=ctx,
        callbacks=AgentCallbacks(on_text=streamed.append),
    )
    res = await engine.run("Say hi", stream=True)
    assert res.final_text == "Hello streamed!"
    assert "".join(streamed) == "Hello streamed!"


async def test_polyglot_intelligence_ts(tmp_path: Path) -> None:
    (tmp_path / "app.ts").write_text(
        "import { useState } from 'react';\nexport function App() { return null; }\n",
        encoding="utf-8",
    )
    reg = build_default_registry()
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    imp = await reg.execute("inspect_imports", {"path": "app.ts"}, ctx)
    sym = await reg.execute("inspect_symbols", {"path": "app.ts"}, ctx)
    assert "react" in imp.content
    assert "App" in sym.content
