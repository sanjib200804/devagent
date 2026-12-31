"""Tests for dynamic prompt-based and role-scoped tool loading."""

from pathlib import Path

from devagent.engine.agent import AgentEngine
from devagent.engine.subagents import ROLE_TOOL_ALLOWLISTS, run_specialist
from devagent.mcp.client import MCPClient, MCPToolWrapper
from devagent.providers.config import MCPServerConfig
from devagent.providers.litellm_adapter import MockProvider
from devagent.providers.types import LLMResponse, ToolCall
from devagent.security.permissions import PermissionManager
from devagent.tools import ToolContext, build_default_registry
from devagent.tools.base import select_tools_for_prompt


def test_dynamic_tool_selection_keeps_core_set_compact() -> None:
    reg = build_default_registry()
    all_tools = reg.to_openai_tools()
    selected = select_tools_for_prompt("Fix a bug in utils.py", reg)
    filtered = reg.to_openai_tools(allowed_names=selected)

    assert len(filtered) < len(all_tools)
    assert "read_file" in selected
    assert "apply_patch" in selected
    assert "browser_inspect" not in selected
    assert "git_commit" not in selected
    assert "web_search" not in selected


def test_dynamic_tool_selection_activates_matching_groups() -> None:
    reg = build_default_registry()
    git_sel = select_tools_for_prompt("Check git diff and commit changes", reg)
    assert "git_diff" in git_sel
    assert "git_commit" in git_sel
    assert "browser_inspect" not in git_sel

    web_browser_sel = select_tools_for_prompt("Open localhost in browser and take a screenshot", reg)
    assert "browser_inspect" in web_browser_sel

    lsp_sel = select_tools_for_prompt("Run lsp diagnostics and check symbol references", reg)
    assert "lsp_diagnostics" in lsp_sel
    assert "find_references" in lsp_sel


def test_role_allowlists_scope_specialists_tightly(tmp_path: Path) -> None:
    assert "browser_inspect" not in ROLE_TOOL_ALLOWLISTS["explorer"]
    assert "write_file" not in ROLE_TOOL_ALLOWLISTS["explorer"]
    assert "git_diff" in ROLE_TOOL_ALLOWLISTS["reviewer"]
    assert "execute_tests" in ROLE_TOOL_ALLOWLISTS["tester"]


async def test_mcp_selection_and_discovery_are_targeted(tmp_path: Path) -> None:
    registry = build_default_registry()
    client = MCPClient("tracker", MCPServerConfig(command="echo"))
    for index in range(12):
        registry.register(MCPToolWrapper("tracker", {"name": f"list_ticket_{index}"}, client))
    assert "mcp_tracker_list_ticket_11" in select_tools_for_prompt("Check tracker tickets", registry)
    assert "mcp_tracker_list_ticket_11" not in select_tools_for_prompt("Read a file", registry)
    assert "git_diff" in select_tools_for_prompt("Show the changes", registry)
    assert "browser_inspect" in select_tools_for_prompt("Check the page", registry)
    ctx = ToolContext(tmp_path, PermissionManager())
    result = await registry.execute("discover_tools", {"query": "browser"}, ctx)
    assert "browser_inspect" in result.metadata["load_tools"]
    assert not any(name.startswith("mcp_") for name in result.metadata["load_tools"])


async def test_hidden_tool_requires_retry_after_schema_is_shown(tmp_path: Path) -> None:
    target = tmp_path / "old.txt"
    target.write_text("old")

    class RecordingProvider(MockProvider):
        async def complete(self, messages, tools=None):
            names = {tool["function"]["name"] for tool in tools or []}
            if not self.calls:
                assert "delete_file" not in names
            elif len(self.calls) == 1:
                assert target.exists()
                assert "delete_file" in names
                assert "was not executed" in messages[-1].content
            return await super().complete(messages, tools)

    provider = RecordingProvider([
        LLMResponse(tool_calls=[ToolCall(id="first", name="delete_file", arguments={"path": "old.txt"})]),
        LLMResponse(tool_calls=[ToolCall(id="retry", name="delete_file", arguments={"path": "old.txt"})]),
        LLMResponse(content="Done"),
    ])
    ctx = ToolContext(tmp_path, PermissionManager(auto_approve_all=True))
    engine = AgentEngine(provider, build_default_registry(), ctx)
    result = await engine.run("Clean up old.txt")
    assert result.status == "completed"
    assert not target.exists()


async def test_specialist_discovery_respects_role_scope(tmp_path: Path) -> None:
    class RecordingProvider(MockProvider):
        async def complete(self, messages, tools=None):
            if messages[-1].name == "discover_tools":
                assert "git_diff" in messages[-1].content
                assert "git_commit" not in messages[-1].content
            return await super().complete(messages, tools)

    provider = RecordingProvider([
        LLMResponse(tool_calls=[ToolCall(id="discover", name="discover_tools", arguments={"query": "git"})]),
        LLMResponse(content="Done"),
    ])
    ctx = ToolContext(tmp_path, PermissionManager())
    result = await run_specialist("reviewer", "Review the code", provider, build_default_registry(), ctx)
    assert result.status == "completed"
