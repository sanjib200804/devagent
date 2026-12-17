# Implementation Roadmap

## Phase 1: Critical Fixes
1. **Remove duplicate `BuildRepoMapTool` registration** in `src/devagent/tools/__init__.py` (Priority: High, Complexity: Low).
2. **Fix `ContextManager.compact_messages()`** so it enforces `max_context_tokens` reliably (Priority: Critical, Complexity: Medium).
3. **Close SQLite connections cleanly** in `SessionStore` to prevent Windows file-lock errors (Priority: Medium, Complexity: Low).

## Phase 2: Core Coding-Agent Improvements
4. **LLM-backed conversation summarization** during compaction (Priority: High, Complexity: Medium).
5. **Windows OS-level sandboxing** (Job Objects / restricted token / WSL2) in `os_sandbox.py` (Priority: Critical, Complexity: High).

## Phase 3: Advanced Tool Execution
6. **Hardened `ToolScheduler`** with `return_exceptions=True` and per-file write locking (Priority: Medium, Complexity: Low).

## Phase 4: Multi-Agent Orchestration
7. **Agent-to-agent message bus / shared blackboard** for `Orchestrator` (Priority: Medium, Complexity: Medium).

## Phase 5: Context & Memory
8. **Local BM25 / SQLite FTS5 indexing** for `retrieve_relevant_files` and `ProjectMemory` (Priority: Medium, Complexity: Medium).
9. **Prompt caching** support in `LiteLLMAdapter` for Anthropic/Gemini (Priority: Medium, Complexity: Low).

## Phase 6: Browser & Computer Automation
10. **Playwright / Chrome DevTools MCP integration** for browser launch, DOM inspection, and screenshots (Priority: High, Complexity: High).

## Phase 7: Security & Production Readiness
11. **MCP HTTP/SSE transport & OAuth/bearer auth** in `mcp/client.py` (Priority: High, Complexity: Medium).

## Phase 8: Competitive Advanced Features
12. **Live E2E Benchmark Suite** covering all 20 Phase 3 scenarios (Priority: High, Complexity: Medium).
