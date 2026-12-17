# Architecture Audit

## 1. Existing Architecture
`devagent-cli` follows a clean layered architecture:
- **CLI / UI Layer** (`src/devagent/cli.py`, `src/devagent/ui/terminal.py`): Typer CLI, `prompt_toolkit` REPL, slash commands, Rich rendering.
- **Engine Layer** (`src/devagent/engine/`): `AgentEngine` (main loop, Plan/Execution modes, loop detection), `ToolScheduler` (read-only batching + sequential writes), `Orchestrator` (DAG execution + file-ownership conflict checks), `subagents.py` (scoped `ToolRegistry` + optional git worktrees).
- **Tool Layer** (`src/devagent/tools/`): `BaseTool` + `ToolRegistry` with Pydantic validation, `PermissionManager` checks, timeouts, and secret redaction.
- **Provider Layer** (`src/devagent/providers/`): `LiteLLMAdapter` wrapping `litellm` with `ProviderCapabilities`, streaming, and token/cost tracking.
- **Context & Memory Layer** (`src/devagent/context/manager.py`, `src/devagent/memory/`): `ContextManager`, `SessionStore` (SQLite), `ProjectMemory` (JSON), `AutoMemory` (Markdown), `CheckpointManager`.
- **Security Layer** (`src/devagent/security/`): `PermissionManager`, `boundaries.py` (path/symlink/secret/command checks), `os_sandbox.py`.

## 2. Execution Flow
1. User enters prompt in `cli.py` -> `AgentEngine.run(user_prompt)`.
2. `ContextManager.compact_messages()` prunes history.
3. `provider.complete()` or `provider.stream()` returns `LLMResponse` with optional `ToolCall`s.
4. `AgentEngine` checks for 3x identical tool-call signatures (loop detection) and snapshots files via `CheckpointManager` before mutating calls.
5. `ToolScheduler.execute_batch()` groups consecutive `read_only=True` calls via `asyncio.gather` and runs mutating calls sequentially.
6. `HookRunner.run_event("post_edit")` fires after successful file edits.
7. Outputs are truncated via `ContextManager.truncate_tool_output()` and appended as `Role.TOOL` messages.

## 3. Technical Debt & Issues Found
- **Duplicate Registration**: `BuildRepoMapTool` is registered twice in `src/devagent/tools/__init__.py` (lines 84 and 90).
- **Windows Sandbox**: `os_sandbox.py` provides no isolation on Windows (`win32`).
- **SQLite Connection Lifecycle**: `SessionStore._connect()` opens connections per call without explicit close on Windows temp cleanup, causing `PermissionError` if not garbage-collected.
- **Token Estimation**: `estimate_tokens()` uses `len(text) // 4` heuristic rather than model-specific tokenizers.
- **ToolScheduler Exception Handling**: `asyncio.gather` in `scheduler.py` relies on `registry.execute()` catching all exceptions; adding `return_exceptions=True` would harden it.

## 4. Architectural Recommendations
1. Remove duplicate `BuildRepoMapTool` registration in `tools/__init__.py`.
2. Fix `ContextManager.compact_messages()` to strictly enforce `max_context_tokens` when history exceeds budget.
3. Add explicit connection closing / context manager cleanup in `SessionStore`.
4. Implement Windows sandboxing or container-based isolation for `os_sandbox.py`.
