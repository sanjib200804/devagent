"""Offline comparison of request overhead against a local Git revision.

Run with: python benchmarks/token_efficiency.py --baseline-ref HEAD
This estimates tokens; it does not measure provider billing or model quality.
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import json
import subprocess
import sys
import tempfile
import types
from pathlib import Path

from devagent.context.manager import ContextManager, estimate_tokens
from devagent.engine.agent import AgentEngine
from devagent.providers.litellm_adapter import MockProvider
from devagent.security.permissions import PermissionManager
from devagent.tools import ToolContext, build_default_registry
from devagent.tools.base import ToolRegistry, select_tools_for_prompt
from devagent.tools.filesystem import ReadFileArgs, ReadFileTool
from devagent.tools.subagent_tool import DelegateSubagentTool, OrchestrateTasksTool


def source(ref: str, path: str) -> str:
    return subprocess.check_output(["git", "show", f"{ref}:{path}"], text=True, encoding="utf-8")


def old_module(name: str, text: str):
    module = types.ModuleType(name)
    sys.modules[name] = module
    exec(compile(text, name, "exec"), module.__dict__)
    return module


def registry():
    reg = build_default_registry()
    provider = MockProvider()
    reg.register(DelegateSubagentTool(provider, reg))
    reg.register(OrchestrateTasksTool(provider, reg))
    return reg


async def compare(ref: str):
    old_agent = old_module("baseline_agent", source(ref, "src/devagent/engine/agent.py"))
    old_files = old_module("baseline_files", source(ref, "src/devagent/tools/filesystem.py"))
    old_base = ast.parse(source(ref, "src/devagent/tools/base.py"))
    names = {"CORE_TOOL_NAMES", "_TOOL_GROUPS", "_ALL_GROUPED_TOOLS", "select_tools_for_prompt"}
    nodes = [node for node in old_base.body if
             (isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id in names)
             or (isinstance(node, ast.FunctionDef) and node.name in names)]
    namespace = {"ToolRegistry": ToolRegistry}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "baseline_selection", "exec"), namespace)
    with tempfile.TemporaryDirectory() as directory:
        workspace = Path(directory)
        (workspace / "large.py").write_text("\n".join(f"VALUE_{i} = {i}" for i in range(1000)))
        ctx = ToolContext(workspace, PermissionManager(auto_approve_all=True))
        before_registry = registry()
        for name in {"discover_tools", "read_tool_output", "search_code", "load_skill"}:
            before_registry._tools.pop(name, None)
        # Use baseline schemas as well as the baseline selection policy.
        for path in ("filesystem", "terminal", "todo", "patch", "subagent_tool"):
            module = old_module(f"baseline_{path}", source(ref, f"src/devagent/tools/{path}.py"))
            for candidate in vars(module).values():
                if (isinstance(candidate, type) and candidate.__module__ == module.__name__
                        and getattr(candidate, "name", None) in before_registry._tools):
                    tool = candidate(MockProvider(), before_registry) if candidate.name in {
                        "delegate_subagent", "orchestrate_tasks"} else candidate()
                    before_registry.register(tool)
        after_registry = registry()
        before_prompt = old_agent.AgentEngine(MockProvider(), before_registry, ctx)._build_system_prompt()
        after_prompt = AgentEngine(MockProvider(), after_registry, ctx)._build_system_prompt()
        prompt = "Fix a bug in the application"
        before_schemas = before_registry.to_openai_tools(namespace["select_tools_for_prompt"](prompt, before_registry))
        after_schemas = after_registry.to_openai_tools(select_tools_for_prompt(prompt, after_registry))
        before_read = await old_files.ReadFileTool().run(old_files.ReadFileArgs(path="large.py"), ctx)
        after_read = await ReadFileTool().run(ReadFileArgs(path="large.py"), ctx)
        manager = ContextManager(max_tool_output_chars=8000)
        result = {}
        for label, before, after in (
            ("system_prompt", before_prompt, after_prompt),
            ("tool_schemas", json.dumps(before_schemas), json.dumps(after_schemas)),
            ("default_large_file_read", manager.truncate_tool_output("before", before_read.content),
             manager.truncate_tool_output("after", after_read.content)),
        ):
            old_tokens, new_tokens = estimate_tokens(before), estimate_tokens(after)
            result[label] = {"before_estimated_tokens": old_tokens, "after_estimated_tokens": new_tokens,
                             "reduction_percent": round((1 - new_tokens / old_tokens) * 100, 1)}
        print(json.dumps({"baseline_ref": ref, "measure": "offline heuristic; not billed tokens", "results": result}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline-ref", default="HEAD")
    asyncio.run(compare(parser.parse_args().baseline_ref))
