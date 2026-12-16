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
