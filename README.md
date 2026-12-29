<div align="center">

# ⚡ `devagent` CLI

[![Typing SVG](https://readme-typing-svg.demolab.com?font=JetBrains+Mono&weight=600&size=22&pause=1000&color=38BDF8&center=true&vCenter=true&width=650&lines=Autonomous+Coding+CLI+Agent;Multi-Provider+via+LiteLLM+(Claude+%7C+Gemini+%7C+Local);Granular+Permissions+%2B+Hooks+%2B+MCP+%2B+Subagents)](https://github.com/sanjib200804/devagent)

[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![Tests](https://img.shields.io/badge/Tests-102%2B%20Passed-10B981?style=for-the-badge&logo=pytest&logoColor=white)](#)
[![Ruff](https://img.shields.io/badge/Linter-Ruff-D7FF64?style=for-the-badge&logo=ruff&logoColor=black)](#)
[![Docs](https://img.shields.io/badge/Interactive%20Docs-Open%20HTML-A78BFA?style=for-the-badge)](docs/index.html)

**Supervised coding CLI agent** built with Python 3.11+, Typer, Rich, Prompt Toolkit, LiteLLM, Pydantic v2, Tree-sitter, and SQLite.

</div>

---

## 🧠 Architecture & Capabilities

For setup, permission boundaries, lower-token settings, verification commands and recovery limitations, read the [daily coding guide](docs/DAILY_USE.md).

Daily defaults use one agent with no local turn, total-token, or spending cap, plus verification after edits. Temporary API failures reconnect with backoff and a visible status; provider quota and configuration errors remain actionable failures. Targeted indexed search, bounded file reads, on-demand tools and retrievable tool output reduce repeated context. Project provider settings, hooks and MCP servers require `--trust-workspace`; a repository cannot grant itself trust or approval rules.

- **Engine & Orchestration**: Multi-turn `AgentEngine` (Plan/Execution modes, loop detection), `ToolScheduler` (concurrent read-only batching + sequential writes), event-driven DAG `Orchestrator` with normalized/glob file-ownership conflict detection, failure propagation (`skip_dependents`/`continue`/`abort`), retry error feedback, and scoped `MessageBoard` tools (`post_message`, `read_messages`).
- **Context & Memory**: `ContextManager` with call-arg/hash-based `read_file` deduplication, tool-aware token estimation, LLM-backed `compact_messages_async()`, persistent incremental SQLite FTS5 `IncrementalCodeIndex`, WAL-mode SQLite `SessionStore` (incremental `append_messages()`), `ProjectMemory`, and `CheckpointManager`.
- **Resilience & Observability**: `FallbackProvider` with per-provider circuit breaker failover, expanded Anthropic/Gemini prompt-cache breakpoints, `ExecutionTracer` (JSONL traces under `.devagent/traces/`), `CostTracker` component breakdown, and `benchmarks/eval_traces.py`.
- **Tools & Browser**: Filesystem, atomic multi-hunk `apply_patch`, Git, PowerShell/sh Terminal (non-interactive defaults), `todo_write` checklist tracking, Tree-sitter + `lsp_diagnostics` (`pyright`/`ruff`/`tsc`/`gopls`), `MCPClient` (stdio + HTTP/SSE + OAuth2), and `browser_inspect` (optional Playwright navigation, click, fill, console errors, screenshots, accessibility snapshots, `BrowserSessionManager`).
- **Security**: `PermissionManager` allow/deny/ask rules, safe read-only command defaults (`auto_approve_safe_commands`), prefix allow rules (`execute_command(npm install*)`), denial feedback forwarded to the agent, workspace path/symlink boundary checks, secret redaction, and OS sandboxing (`bwrap` with `--die-with-parent`/`--unshare-pid`/`--proc`/`--dev` on Linux, workspace-scoped `sandbox-exec` on macOS).

---

## 🚀 Quick Start

```powershell
# 1. Install
pipx install git+https://github.com/sanjib200804/devagent.git

# 2. Set your API key
$env:ANTHROPIC_API_KEY="sk-ant-..."

# 3. Launch in any project
devagent
```

---

## 📦 Installation Options

<details>
<summary><b>Click to expand Installation Methods (pipx / pip / Local Dev)</b></summary>

### `pipx` (Recommended)
```powershell
pipx install git+https://github.com/sanjib200804/devagent.git
```

### `pip`
```powershell
pip install git+https://github.com/sanjib200804/devagent.git
```

### Local Development
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
```

</details>

---

## ⚙️ Configuration (`.devagent/config.yaml`)

<details>
<summary><b>Click to expand Multi-Provider YAML Config</b></summary>

Run `/init` inside `devagent` or create `.devagent/config.yaml`:

```yaml
default_model: claude
models:
  claude:
    provider: anthropic
    model: claude-3-5-sonnet-20241022
    api_key: ${ANTHROPIC_API_KEY}
  gemini:
    provider: gemini
    model: gemini-2.5-flash
    api_key: ${GEMINI_API_KEY}
  local:
    provider: vllm
    model: qwen2.5-coder
    base_url: http://localhost:8000/v1
```

</details>

---

## 💻 CLI Usage & Flags

```powershell
# Interactive TUI
devagent

# Single task with auto-approve
devagent "Fix the login bug" --yes

# Structured JSON output for CI/CD
devagent --print "Summarize recent changes" --output-format json --yes

# Sandbox modes: read-only | workspace-write (default) | danger-full-access
devagent --sandbox read-only "Audit this codebase"

# Run in an isolated git worktree branch
devagent --worktree feature-auth

# Switch model or resume session
devagent --model gemini
devagent --continue
devagent --resume <SESSION_ID>
```

---

## ⌨️ Interactive Shortcuts & Slash Commands

- **`@path/to/file`** — Attach file contents directly into your prompt
- **`!command`** — Run a shell command directly without invoking the LLM
- **`Tab`** *(on permission prompt)* — Add a custom comment/instruction sent back to the agent when denying a tool call

<details>
<summary><b>Click to view all Slash Commands</b></summary>

| Command | Description |
| :--- | :--- |
| `/help` | Show available commands |
| `/init` | Create a default `.devagent/config.yaml` |
| `/model <alias>` / `/models` | Switch or list configured models |
| `/plan` / `/execute` | Toggle between planning mode and execution mode |
| `/mcp` | List configured MCP servers |
| `/mcp add <name> <url_or_cmd> [args...]` | Add an HTTP or stdio MCP server |
| `/mcp remove <name>` | Remove an MCP server |
| `/diff` | Show current `git diff` |
| `/undo` | Revert the last file checkpoint |
| `/rewind` | Revert the last file checkpoint **and** last conversation turn |
| `/compact` / `/clear` | Compact or clear conversation history |
| `/resume <id>` | Resume a saved SQLite session |
| `/cost` | Show token usage and estimated cost |
| `/exit` | Exit `devagent` |

</details>

---

## 🧠 Advanced Capabilities

- **Granular Permissions:** `allow_rules`, `deny_rules`, and `ask_rules` with `ToolName(pattern)` matching (`execute_command(pytest *)`, `edit_file(.env*)`).
- **Lifecycle Hooks:** Shell hooks in `.devagent/hooks.yaml` for `session_start`, `session_end`, `user_prompt_submit`, `pre_tool`, `post_edit`, `stop`, and `on_complete` with regex matchers and exit-code `2` veto.
- **MCP Support:** Both `stdio` and HTTP JSON-RPC MCP servers, with optional deferred schema loading.
- **Custom Subagents & Parallel Fan-Out:** Add `.devagent/agents/<name>.md` with YAML frontmatter (`read_only: true/false`) and run specialists concurrently with git worktree isolation.
- **Background Processes:** Start, inspect, and terminate dev servers via `start_background_process`, `inspect_process`, and `terminate_process`.
- **OS Keyring:** Optional secure secret storage via `keyring` with automatic environment-variable fallback.
