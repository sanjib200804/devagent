"""Tests for Phase 4 tools: atomic multi-hunk patch, LSP diagnostics, browser session, trace eval."""

from pathlib import Path

from devagent.engine.tracer import ExecutionTracer
from devagent.providers.types import TokenUsage
from devagent.security.permissions import PermissionManager
from devagent.tools import ToolContext, build_default_registry
from devagent.tools.browser import BrowserSessionManager
from devagent.tools.lsp import LspDiagnosticsArgs, LspDiagnosticsTool
from devagent.tools.patch import ApplyPatchArgs, ApplyPatchTool, PatchHunk


def _ctx(tmp_path: Path) -> ToolContext:
    return ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))


async def test_apply_patch_applies_multiple_files_atomically(tmp_path: Path) -> None:
    f1 = tmp_path / "a.py"
    f2 = tmp_path / "b.py"
    f1.write_text("x = 1\ny = 2\n", encoding="utf-8")
    f2.write_text("name = 'old'\n", encoding="utf-8")

    tool = ApplyPatchTool()
    out = await tool.run(
        ApplyPatchArgs(
            hunks=[
                PatchHunk(path="a.py", old_text="x = 1", new_text="x = 10"),
                PatchHunk(path="a.py", old_text="y = 2", new_text="y = 20"),
                PatchHunk(path="b.py", old_text="name = 'old'", new_text="name = 'new'"),
            ]
        ),
        _ctx(tmp_path),
    )
    assert not out.is_error
    assert f1.read_text(encoding="utf-8") == "x = 10\ny = 20\n"
    assert f2.read_text(encoding="utf-8") == "name = 'new'\n"


async def test_apply_patch_rolls_back_all_when_any_hunk_fails(tmp_path: Path) -> None:
    f1 = tmp_path / "a.py"
    f2 = tmp_path / "b.py"
    f1.write_text("x = 1\n", encoding="utf-8")
    f2.write_text("dup\ndup\n", encoding="utf-8")

    tool = ApplyPatchTool()
    out = await tool.run(
        ApplyPatchArgs(
            hunks=[
                PatchHunk(path="a.py", old_text="x = 1", new_text="x = 999"),
                PatchHunk(path="b.py", old_text="dup", new_text="unique"),
            ]
        ),
        _ctx(tmp_path),
    )
    assert out.is_error
    assert "0 files modified" in out.content
    assert f1.read_text(encoding="utf-8") == "x = 1\n"
    assert f2.read_text(encoding="utf-8") == "dup\ndup\n"


def test_lsp_format_json_diagnostics_ruff_and_pyright() -> None:
    ruff_json = '[{"filename":"a.py","location":{"row":3,"column":1},"code":"F401","message":"unused"}]'
    formatted = LspDiagnosticsTool._format_json_diagnostics(ruff_json)
    assert "a.py:3:1 [F401] unused" in formatted

    pyright_json = (
        '{"generalDiagnostics":[{"file":"b.py","range":{"start":{"line":4,"character":2}},'
        '"severity":"error","message":"bad type"}]}'
    )
    formatted_py = LspDiagnosticsTool._format_json_diagnostics(pyright_json)
    assert "b.py:5:3 [error] bad type" in formatted_py


async def test_lsp_diagnostics_blocks_path_traversal(tmp_path: Path) -> None:
    tool = LspDiagnosticsTool()
    out = await tool.run(LspDiagnosticsArgs(path="../outside.py"), _ctx(tmp_path))
    assert out.is_error


def test_default_registry_includes_phase4_tools() -> None:
    reg = build_default_registry()
    assert reg.get("apply_patch") is not None
    assert reg.get("lsp_diagnostics") is not None
    mgr = BrowserSessionManager()
    assert mgr._page is None


def test_eval_traces_summarizes_jsonl(tmp_path: Path) -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "eval_traces", Path(__file__).resolve().parents[1] / "benchmarks" / "eval_traces.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    tracer = ExecutionTracer(tmp_path, session_id="t1")
    tracer.log_turn_start(1)
    tracer.log_llm_call(
        "main",
        "claude",
        TokenUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, estimated_cost_usd=0.01),
        latency_ms=100.0,
    )
    tracer.log_tool_call("apply_patch", is_error=False, duration_ms=12.0)
    tracer.log_tool_call("lsp_diagnostics", is_error=True, duration_ms=8.0)

    summary = mod.summarize_trace(tracer.trace_path)
    assert summary["session_id"] == "t1"
    assert summary["turns"] == 1
    assert summary["tool_error_rate"] == 0.5
    assert summary["total_cost_usd"] == 0.01
    assert summary["avg_llm_latency_ms"] == 100.0
