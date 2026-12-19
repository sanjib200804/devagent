"""Tests for dynamic prompt-based and role-scoped tool loading."""

from pathlib import Path

from devagent.engine.subagents import ROLE_TOOL_ALLOWLISTS
from devagent.tools import build_default_registry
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
