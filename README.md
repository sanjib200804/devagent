# devagent CLI

Production-grade autonomous coding CLI agent built with Python 3.11+, Typer, Rich, Prompt Toolkit, LiteLLM, Pydantic v2, and SQLite.

## Installation

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
```

## Configuration

Create `.devagent/config.yaml` (or run `/init` inside `devagent`):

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

## Usage

```powershell
# Interactive mode
devagent

# Non-interactive single task
devagent "Fix the login bug" --yes

# Switch model or resume session
devagent --model gemini
devagent --continue
devagent --resume <SESSION_ID>
devagent --print "Explain this repository"
```

## Features

- **Granular Permissions:** Supports `allow_rules`, `deny_rules`, and `ask_rules` with `ToolName(pattern)` matching (e.g., `execute_command(pytest *)`, `edit_file(.env*)`).
- **Lifecycle Hooks:** Configure shell hooks in `.devagent/hooks.yaml` or `~/.devagent/hooks.yaml` for `session_start`, `session_end`, `user_prompt_submit`, `pre_tool`, `post_edit`, `stop`, and `on_complete` with regex `matcher` filtering and exit-code `2` veto support.
- **MCP Support:** Connects to both `stdio` and HTTP JSON-RPC MCP servers, with optional deferred schema loading.
- **Custom Subagents:** Add `.devagent/agents/<name>.md` files with YAML frontmatter (`read_only: true/false`) to define project-specific specialist agents.
- **Interactive Shortcuts:** Use `@path` for file context expansion and `!command` to run shell commands directly from the prompt.
