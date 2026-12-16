# `devagent` CLI

Production-grade autonomous coding CLI agent built with Python 3.11+, Typer, Rich, Prompt Toolkit, LiteLLM, Pydantic v2, Tree-sitter, and SQLite.

---

## 1. Installation

### Option A: Install with `pipx` (Recommended for end users)
```powershell
pipx install git+<YOUR_REPO_URL>
```

### Option B: Install with `pip`
```powershell
pip install git+<YOUR_REPO_URL>
```

### Option C: Local Development Setup
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
```

---

## 2. Quick Start

1. **Set an API key** for your preferred provider:
   ```powershell
   $env:ANTHROPIC_API_KEY="sk-ant-..."
   # or
   $env:GEMINI_API_KEY="AIza..."
   # or
   $env:OPENAI_API_KEY="sk-..."
   ```
2. **Launch `devagent`** inside any project directory:
   ```powershell
   devagent
   ```
3. Run `/init` inside the prompt (or create `.devagent/config.yaml`) to configure your default model.

---

## 3. Configuration (`.devagent/config.yaml`)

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

---

## 4. CLI Usage & Flags

```powershell
# Interactive mode
devagent

# Run a single task and exit
devagent "Fix the login bug" --yes

# Headless print mode (great for scripts)
devagent --print "Explain this repository"

# Structured JSON output for CI/CD
devagent --print "Summarize recent changes" --output-format json --yes

# Sandbox modes: read-only | workspace-write (default) | danger-full-access
devagent --sandbox read-only "Audit this codebase"

# Run in an isolated git worktree branch
devagent --worktree feature-auth

# Switch model or resume a previous session
devagent --model gemini
devagent --continue
devagent --resume <SESSION_ID>
```

---

## 5. Interactive Commands & Shortcuts

### Shortcuts
- **`@path/to/file`**: Attach file contents directly into your prompt.
- **`!command`**: Run a shell command directly in your workspace without invoking the LLM.
- **`Tab` (on permission prompt)**: Add a custom comment/instruction when denying a tool call.

### Slash Commands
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

---

## 6. Advanced Features

- **Granular Permissions:** Supports `allow_rules`, `deny_rules`, and `ask_rules` with `ToolName(pattern)` matching (e.g., `execute_command(pytest *)`, `edit_file(.env*)`).
- **Lifecycle Hooks:** Configure shell hooks in `.devagent/hooks.yaml` or `~/.devagent/hooks.yaml` for `session_start`, `session_end`, `user_prompt_submit`, `pre_tool`, `post_edit`, `stop`, and `on_complete` with regex `matcher` filtering and exit-code `2` veto support.
- **MCP Support:** Connects to both `stdio` and HTTP JSON-RPC MCP servers, with optional deferred schema loading.
- **Custom Subagents:** Add `.devagent/agents/<name>.md` files with YAML frontmatter (`read_only: true/false`) to define project-specific specialist agents, or run specialists in parallel with git worktree isolation.
- **Background Processes:** Start, inspect, and terminate long-running processes (e.g., dev servers) using `start_background_process`, `inspect_process`, and `terminate_process`.
