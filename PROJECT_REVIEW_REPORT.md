# `devagent` CLI — Honest Project Review & Competitive Comparison

**Date:** 2026-12-16  
**Workspace:** `d:\OPENCODE CLI` (`devagent-cli` v0.1.0)  
**Benchmarked Against:** **Claude Code CLI** (Anthropic), **Codex CLI** (OpenAI), and **Antigravity CLI (`agy`)** (Google)

---

## 1. Executive Summary & Current Health

`devagent-cli` is a **well-structured, modular Python 3.11+ coding agent** built on Typer, Rich, Prompt Toolkit, LiteLLM, Pydantic v2, Tree-sitter, and SQLite. Every source module in `src/devagent/` is concise (under 380 lines), concerns are cleanly separated (`engine/`, `tools/`, `security/`, `providers/`, `memory/`, `mcp/`, `hooks/`, `ui/`), and code hygiene is strong:

- **Tests:** `50 passed, 3 skipped` (`pytest -q` in 18.42s)
- **Linter:** `ruff check src tests` — **All checks passed**

**The honest verdict:**  
You have built a **solid v0.1 foundation** that already covers the core loop (multi-provider LLM calls, tool execution, SQLite session persistence, checkpoints/undo, Tree-sitter repo mapping, basic hooks, basic stdio MCP, and specialist subagents). However, compared to production-grade CLI agents like **Claude Code**, **Codex CLI**, and **Antigravity (`agy`)**, `devagent` is currently **too coarse in security/permissions**, **too minimal in hooks and MCP**, **missing true subagent isolation/parallelism**, and **under-polished in TUI rendering and interactive ergonomics**.

---

## 2. Feature-by-Feature Comparison Matrix

| Capability | `devagent` (Current) | Claude Code CLI | OpenAI Codex CLI | Google Antigravity (`agy`) |
| :--- | :--- | :--- | :--- | :--- |
| **Model / Provider Support** | **Multi-provider** via LiteLLM (Anthropic, Gemini, vLLM/local) | Anthropic Claude models | OpenAI models | Google Gemini models |
| **Permission Granularity** | **Coarse:** 4 categories (`READ`, `WRITE`, `EXECUTION`, `EXTERNAL`) | **Fine-grained:** `ToolName(specifier)` with `allow` / `deny` / `ask` + MCP namespacing | **Dual-pillar:** OS Sandbox (`read-only`, `workspace-write`, `danger-full-access`) + Approval (`on-request`, `never`, `granular`) | Configurable safety permissions + `--sandbox` / `--dangerously-skip-permissions` |
| **OS-Level Sandboxing** | Path-resolution check (`resolve_workspace_path`) + regex command blocklist | OS-level sandboxing + permission rules | **OS-level isolation** (filesystem, process, network) + `codex sandbox` test cmd | `--sandbox` runtime isolation |
| **Lifecycle Hooks** | 3 shell events (`pre_tool`, `post_edit`, `on_complete`) in `hooks.yaml` | `SessionStart`, `SessionEnd`, `UserPromptSubmit`, `Stop`, `PreToolUse`, `PostToolUse`; shell + HTTP; exit code `2` veto | Granular approval & skill/escalation hooks | Harness-level lifecycle & tool hooks |
| **MCP Support** | **Stdio-only** JSON-RPC (`MCPClient`), eager schema loading | **Stdio + HTTP/OAuth** remote servers, `claude mcp add`, **deferred tool schemas** | MCP support | Native MCP server integration (e.g. Cloud Assist) |
| **Subagents** | 6 roles (`explorer`, `planner`, `coder`, `tester`, `debugger`, `reviewer`) sharing parent workspace | Isolated context windows, custom `.claude/agents/*.md`, parallel research | Subagent / task execution | `/swarm` multi-agent team + built-in verifier |
| **TUI & UX** | Rich banner, `prompt_toolkit` prompt, strips markdown (`re.sub`) | Rich terminal UI, `Tab` to add comment on permission prompt | Interactive TUI + `/permissions`, `/status` | Rich TUI, `@` path autocomplete, `!` shell escape, `Esc` rewind/transcript, `/diff` inline comments, voice (`F6`) |
| **Headless / CI Mode** | `--print`, `--yes` | `-p` / headless mode | `codex exec` (defaults to `read-only`) | `agy -p "..."` |
| **Codebase Intelligence** | **Tree-sitter** (`js`, `ts`, `go`, `rust`) + repo map | Built-in search/grep/glob | Repo inspection | Workspace-aware `@` & search |

---

## 3. What `devagent` Already Does Well

1. **Multi-Provider Freedom:** Using `litellm` with alias-based YAML config (`.devagent/config.yaml`) gives you an immediate advantage over single-vendor CLIs (Claude Code, Codex, `agy`) for users who want Anthropic, Gemini, and local vLLM/Ollama models in one tool.
2. **Clean Architecture:** `src/devagent/` is genuinely modular—no god-files, clear `BaseTool` / `ToolRegistry` / `ToolContext` abstractions, and `PermissionCategory` wired into every tool.
3. **Tree-sitter Repo Mapping:** `tools/intelligence.py` and `tools/parser.py` give `devagent` structural code awareness out of the box.
4. **Session & Checkpoint Persistence:** SQLite-backed sessions (`memory/sessions.py`), project memory (`memory/project_memory.py`), and checkpoints (`memory/checkpoints.py`) with `/resume` and `/undo` are already in place.
5. **Secret Redaction:** `security/boundaries.py` already redacts common API keys/tokens (`sk-`, `sk-ant-`, `AIza`, `ghp_`, `xox`, Bearer tokens).

---

## 4. Honest Gaps & Where Changes Are Needed

### P0 — Critical Architectural Gaps

1. **Permissions Are Too Coarse (`src/devagent/security/permissions.py`)**
   - *Current state:* `PermissionManager` only tracks 4 broad categories (`READ`, `WRITE`, `EXECUTION`, `EXTERNAL`). Granting `"always"` on `EXECUTION` once allows *every* shell command for the rest of the session.
   - *What's missing:*
     - **Rule-based matching** like Claude Code's `ToolName(specifier)` (e.g., `allow: ["execute_command(pytest *)"]`, `deny: ["edit_file(.env*)"]`, `ask: ["execute_command(git push *)"]`).
     - **Read-only default for headless mode** (like `codex exec` defaulting to `read-only` unless explicitly elevated).
     - **Protected paths** (like Codex's `.git`, `.agents`, `.devagent` being read-only by default so the agent cannot rewrite its own config/hooks).

2. **Hooks System Is Too Basic (`src/devagent/hooks/runner.py`)**
   - *Current state:* `HookRunner` only loads `pre_tool`, `post_edit`, and `on_complete` as flat lists of shell strings, with no context passed to the hook and no way for a hook to block an action cleanly.
   - *What's missing:*
     - **Event coverage:** `SessionStart`, `SessionEnd`, `UserPromptSubmit`, `Stop`.
     - **Tool matchers & payload:** Hooks should receive JSON context (tool name, arguments, file path) on stdin/env and support tool-name filtering.
     - **Veto semantics:** Exit code `2` (or structured JSON output) in `pre_tool` should veto the tool call before execution, just like Claude Code.

3. **MCP Client Is Minimal (`src/devagent/mcp/client.py`)**
   - *Current state:* `MCPClient` only supports `stdio` subprocesses (`asyncio.create_subprocess_exec`) and eagerly converts every tool into a Pydantic model at startup.
   - *What's missing:*
     - **HTTP / SSE / OAuth** transport for remote MCP servers (GitHub, Linear, Sentry, etc.).
     - **CLI management:** `/mcp add`, `/mcp remove`, `/mcp status` commands (like `claude mcp add`).
     - **Deferred schema loading:** Loading full JSON schemas for dozens of MCP tools bloats the system prompt. Deferring full schemas until a tool is needed (like Claude Code) saves significant context window.

---

### P1 — High-Value UX & Agentic Gaps

4. **Subagents Lack Isolation & Parallelism (`src/devagent/engine/subagents.py`)**
   - *Current state:* `run_specialist` creates a new `AgentEngine` with a filtered `ToolRegistry`, but passes the **same `ToolContext`** (same working directory) and runs sequentially.
   - *What's missing:*
     - **Workspace isolation** (e.g., git worktree or temp branch per writer subagent, like `agy /swarm` or Claude Code worktrees) so parallel coders don't clobber each other's files.
     - **Custom user-defined subagents** via Markdown/YAML files (`.devagent/agents/*.md`, like Claude Code's `.claude/agents/`).
     - **Parallel fan-out** for read-only `explorer` / `reviewer` tasks.

5. **Terminal UI & Interactive Ergonomics (`src/devagent/ui/terminal.py`, `src/devagent/cli.py`)**
   - *Current state:* `on_text()` strips markdown headers and bold markers (`re.sub(r"(?m)^#{1,6}\s+", "", text).replace("**", "")`) instead of rendering them.
   - *What's missing:*
     - **Rich Markdown & syntax-highlighted code blocks** (`rich.markdown.Markdown`).
     - **`@` file-path autocomplete** in the `prompt_toolkit` input box (like `agy`).
     - **`!` direct shell escape** to run a quick terminal command without invoking the LLM (like `agy`).
     - **`Tab` to add an instruction** when denying/responding to a permission prompt (like Claude Code).
     - **Interactive `/diff` & `/rewind`:** Line-by-line diff review and conversation/file rollback picker.

---

### P2 — Ecosystem & Polish

6. **Structured Headless Output:** Add `--output-format json` / `--stream-json` for CI/CD pipelines.
7. **OS Keyring Integration:** Optional keyring storage for API keys instead of relying solely on environment variables in `config.yaml`.
8. **Pytest Asyncio Config:** `pyproject.toml` triggers a `PytestDeprecationWarning` because `asyncio_default_fixture_loop_scope` is unset.

---

## 5. Recommended Action Plan (In Order)

1. **Upgrade `PermissionManager`** to support `ToolName(pattern)` `allow` / `deny` / `ask` rules and protect `.git/` and `.devagent/` by default.
2. **Upgrade `HookRunner`** to pass JSON event payloads, support tool matchers, and honor exit-code `2` vetoes.
3. **Enhance `terminal.py` & `cli.py`** with Rich Markdown rendering, `@` path completion, and `!` shell escape.
4. **Expand `MCPClient`** with HTTP/SSE transport and deferred tool schema loading.
5. **Add git-worktree isolation & `.devagent/agents/` custom definitions** to `subagents.py`.
