# Executive Summary: devagent-cli Competitive Feature Audit

## Overall Assessment
`devagent-cli` (`0.1.0`) is a well-structured Python autonomous coding CLI built on `typer`, `rich`, `prompt-toolkit`, `litellm`, `pydantic`, and `tree-sitter`. It has a solid foundational core: a multi-turn `AgentEngine` with Plan/Execution modes, a `ToolScheduler` that batches consecutive read-only tools concurrently, a `ToolRegistry` with Pydantic schema validation and timeouts, a DAG-based `Orchestrator` with file-ownership conflict detection, SQLite session persistence, `CheckpointManager` for file snapshots, `HookRunner` for lifecycle hooks, `MCPClient` for stdio MCP servers, and `tree-sitter`-backed code intelligence.

However, compared against **Anthropic Claude Code CLI**, **OpenAI Codex CLI**, and **Google Antigravity**, `devagent-cli` has critical gaps in **OS-level sandboxing on Windows**, **browser/computer automation** (completely absent), **semantic/vector memory**, **live end-to-end verification**, and **resilient multi-agent supervision**.

## Scores (Weighted, Evidence-Based)
- **Overall Implementation Coverage Score**: **61.8% / 100%**
- **Overall Verified Functional Reliability Score**: **48.4% / 100%**
  *(59 unit/integration tests pass, 2 skipped, 1 live network test failed in offline sandbox; 7/9 local Phase 3 probes passed, 2 failed due to schema/compaction behavior; 11/20 Phase 3 scenarios require live LLM execution and remain UNVERIFIED.)*

## Major Strengths
1. **Clean Modular Core**: Clear separation between `cli.py`, `engine/`, `tools/`, `providers/`, `context/`, `memory/`, and `security/`.
2. **Tool Execution & Scheduling**: `ToolRegistry` enforces Pydantic validation, `PermissionManager` checks, timeouts, and secret redaction; `ToolScheduler` groups consecutive read-only calls via `asyncio.gather` and deduplicates identical read-only calls.
3. **DAG Orchestration**: `Orchestrator` validates DAGs for cycles and rejects overlapping `owned_files` between independent subtasks.
4. **Code Intelligence**: `tree-sitter` integration for JS/TS/Go/Rust alongside Python AST/import/symbol inspection.
5. **Extensibility**: Supports `.devagent/agents/*.md` custom agents, `.devagent/hooks.yaml` lifecycle hooks (with exit-code 2 veto), stdio MCP servers, and `SKILL.md` skills.

## Major Weaknesses
1. **No Browser or Computer Automation**: 0% implemented (vs. Antigravity's built-in browser subagent & Chrome DevTools MCP, and Claude Code's MCP/computer-use ecosystem).
2. **Windows Sandbox Gap**: `os_sandbox.py` uses `bwrap` on Linux and `sandbox-exec` on macOS, but on Windows (`win32`) it falls back to raw `powershell -NoProfile -Command` with no filesystem or network isolation.
3. **No Vector/Semantic Memory**: `ProjectMemory` and `AutoMemory` are flat JSON/Markdown files without semantic search, relevance scoring, or automatic learning.
4. **Duplicate Tool Registration**: `BuildRepoMapTool` is registered twice in `src/devagent/tools/__init__.py` (lines 84 and 90).
5. **Context Compaction Edge Cases**: `ContextManager.compact_messages` did not reduce message count in a 10-message overflow probe (`max_context_tokens=200`).

## Competitive Position
- **vs. Claude Code CLI**: Competitive on basic file/terminal/git tools, hooks, custom agents, and `CLAUDE.md` discovery; behind on interactive TUI polish, native MCP HTTP/SSE + auth, and battle-tested compaction.
- **vs. OpenAI Codex CLI**: Competitive on provider abstraction and `AGENTS.md` discovery; behind on OS-level sandboxing (especially Windows) and cloud/remote execution.
- **vs. Google Antigravity**: Significantly behind on browser automation, rich artifact/UI rendering, native swarm/workflow orchestration, and integrated verification pipelines.

## Top Improvement Priorities
1. **Critical Fixes**: Remove duplicate `BuildRepoMapTool` registration; fix `ContextManager.compact_messages` threshold enforcement; add Windows sandbox/job-object isolation.
2. **Browser & Visual Verification**: Add Playwright/Chrome DevTools MCP integration for UI testing and screenshots.
3. **MCP HTTP/SSE & Auth**: Extend `MCPClient` beyond stdio.
4. **Semantic Memory & Indexing**: Add lightweight local embeddings/BM25 for code and memory retrieval.
5. **Live E2E Benchmark Suite**: Run and record live LLM verification for all 20 Phase 3 scenarios.
