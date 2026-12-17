# Competitive Gap Analysis

| Feature | devagent-cli | Gap | Impact | Recommendation |
|---|---|---|---|---|
| **Windows OS Sandbox** | `PARTIAL` | `os_sandbox.py` falls back to raw `powershell` on `win32` with no filesystem/network isolation. | **CRITICAL** | Implement Windows Job Objects / restricted token or AppContainer wrapper, or document Docker/WSL2 sandbox requirement. |
| **Browser & Computer Automation** | `MISSING` | No Playwright, CDP, or screenshot-based UI verification. | **HIGH** | Add optional Playwright / Chrome DevTools MCP integration for web/UI testing. |
| **MCP HTTP/SSE & Auth** | `MISSING` | `mcp/client.py` only implements stdio JSON-RPC. | **HIGH** | Add Streamable HTTP / SSE transport and OAuth/bearer header support in `MCPClient`. |
| **Context Compaction Reliability** | `PARTIAL` | `ContextManager.compact_messages` did not compact 10x300-char messages under `max_context_tokens=200`. | **HIGH** | Fix compaction threshold logic and add LLM-backed conversation summarization. |
| **Prompt Caching** | `MISSING` | No Anthropic/Gemini prompt-cache breakpoints on system/tool prompts. | **MEDIUM** | Pass cache-control metadata through `LiteLLMAdapter` for supported providers. |
| **Agent-to-Agent Messaging** | `MISSING` | `Orchestrator` only passes upstream text; no live peer messaging or shared board. | **MEDIUM** | Add an async message bus or shared blackboard for collaborative subagents. |
| **Semantic / Vector Memory** | `MISSING` | `ProjectMemory` is flat JSON; `retrieve_relevant_files` is keyword-only. | **MEDIUM** | Add optional local BM25 / SQLite FTS5 indexing for memory and code search. |
| **Remote / Scheduled Execution** | `MISSING` | No SSH remote runner, cloud execution, or cron/scheduled tasks. | **LOW** | Defer until core local reliability and browser automation are complete. |
| **Duplicate Tool Registration** | `BROKEN` | `BuildRepoMapTool` is registered twice in `tools/__init__.py`. | **LOW** | Remove duplicate entry at line 90 of `src/devagent/tools/__init__.py`. |
