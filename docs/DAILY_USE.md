# Daily coding with DevAgent

DevAgent is designed for supervised coding: inspect, edit, run checks, review the diff.
Use a Git repository and review changes before committing.

## Start

```powershell
pip install -e ".[dev]"
devagent --setup
devagent "Fix the failing login test and verify the change"
```

The setup wizard saves provider settings in your user configuration at
`~/.devagent/config.yaml`. Use a model identifier supported by your provider.

On Windows, register the command for your user account from this checkout:

```powershell
.\scripts\install_global.ps1
```

Then open a new terminal and run `devagent` from any folder or drive. The current
folder becomes the workspace; `devagent --workspace "E:\My Project"` selects one
explicitly. The launcher uses this checkout's `.venv`, so keep the checkout in place.
Run the registration script again if you move it.

Project provider settings, hooks and MCP servers require explicit trust:

```powershell
devagent --trust-workspace "Implement the requested change"
```

A repository cannot set its own trust, permission rules, budget or verification policy.
Use the user configuration for those settings. `--yes` approves tools; it does not
establish repository trust.

## Terminal interface

The interactive CLI shows a compact session header, live thinking/tool indicators,
formatted Markdown responses, inline edit previews and verification summaries.
The input toolbar shows the current mode, model, estimated context usage, and
session token/cost totals.

- **Enter:** send the request.
- **Ctrl+J or Alt+Enter:** insert a newline for a longer request or pasted code.
- **Tab:** complete slash commands with descriptions.
- **Up/Down:** navigate this session's prompt history.
- **Ctrl+L:** clear the display.
- **Ctrl+G:** open the configured editor.
- **Ctrl+D:** exit at the prompt.

Permission prompts show the full action and default to denial. Use Up/Down and Enter
to choose, Tab to provide denial feedback, or Escape to cancel. Redirected responses
keep their original Markdown and code; interface messages stay on stderr. `NO_COLOR`
disables colored/animated interface elements.

An [example transcript](cli-preview.html) and [SVG preview](cli-preview.svg) show
the design using sample output. Regenerate them without API calls:

```powershell
python scripts/preview_ui.py
```

## Lower-token configuration

Add these fields beside your existing models in **user** configuration:

```yaml
max_turns: 0
max_total_tokens: null
max_budget_usd: null
verify_on_edit: true
llm_compaction: false
auto_memory: true
auto_approve_read: true
auto_approve_safe_commands: true
```

These defaults disable local turn, cumulative-token and spending ceilings. Optional
finite values still work if you explicitly configure them. Usage counts apply to
the current CLI process; resuming history does not restore earlier billing totals.

Temporary API rate limits (429), server failures, timeouts and connection failures
show **Connecting / retrying** and keep retrying. The agent honors `Retry-After`;
otherwise it uses increasing delays up to about a minute. Ctrl+C interrupts the wait.
Exhausted account quota, invalid credentials, invalid requests and unavailable models
surface as errors requiring action. An API outage cannot produce new text until the
connection recovers.

Interrupted streamed responses are retried before their tool calls execute. The
interactive UI replaces the interrupted draft; piped text is buffered per response
to avoid emitting duplicate partial code. `stream-json` emits `response_reset` and
`status` events so clients can replace a draft and display reconnect progress.
Per-response output limits trigger continuation rather than ending the whole task.
Provider context-window limits still require compaction; essential context that
cannot fit is reported clearly. Permissions and tool validation remain enforced.
Repeated tool calls receive corrective feedback without automatically ending the
request. Failed verification continues feeding errors back to the model until it
passes, you cancel, or another actionable failure prevents progress.

The normal path uses one agent. Optional tool schemas load when relevant or through
`discover_tools`; parallel delegation is available when explicitly useful. Worker
budgets inherit a portion of the parent's remaining allowance. Workers with declared
file ownership can edit only those files; run project-wide verification in the parent.

`search_code` returns indexed paths, line ranges and snippets. `read_file` returns
200 lines by default; use `start_line`, `end_line` and `max_lines` for more.
Common direct shell listings, file reads/searches and directory creation are rejected before
permission prompts with guidance to use the corresponding structured tools.
Use `list_directory(path="src")`, `create_directory(path="src/components")`, or
write the component directly: `write_file` creates missing parent directories.
These tools accept spaces and parentheses in paths literally.

An unchanged failed `execute_command` is not reapproved or executed again during
the same request. File edits or a successful mutating tool clear that guard; a new
user request also permits retrying. Windows commands referencing an unquoted
workspace path with spaces or parentheses receive quoting guidance before approval.
These checks prevent common model mistakes; they do not provide OS-level isolation.

Repeated reads are deduplicated in conversation history. Large tool results provide
a `full_id`; use `read_tool_output` for selected lines. Retained output is bounded
and lasts only for the current process.

Compaction preserves user requirements, modified files, checklist and verification
state, together with complete recent tool-call groups. If essential context cannot
fit, the agent stops instead of silently dropping requirements. `/clear` starts a
fresh conversation. Optional LLM compaction makes an additional paid request.

Skills load on demand with `load_skill`; an empty name lists available skills.
Use `/memory add ...` to save project conventions and `/memory` to inspect them.

## Verification

Default checks detect Python, Node package scripts, Rust and Go. Override commands
for your project when necessary:

```yaml
test_command: "npm run test -- --run"
lint_command: "npm run lint"
typecheck_command: "npm run typecheck"
```

Those example commands assume the corresponding scripts and runner options exist.
The permission prompt displays the selected command. Verification is enabled by
default; failed verification or unresolved mutating-tool errors prevent a successful
result. Commands must run non-interactively.

## Recovery and permissions

`/undo` reverses file-tool edits from the last request. `/rewind` also removes that
request's conversation. Undo refuses to overwrite files changed after the agent's
edit. Checkpoints are in memory and do not survive exit. Shell commands and external
services are not reversible through file checkpoints; use Git and backups for them.

On Windows, shell commands run with your account's permissions: there is no native
OS filesystem sandbox. Approve commands carefully. The same applies on hosts where
the optional OS sandbox is unavailable. Linux/macOS sandboxed shell commands have
network access disabled, which can prevent package installation.

Read-only mode blocks writes, execution and external tools. Permission rules for
patches and moves are evaluated against every affected path.

## Automation

```powershell
devagent --print "Inspect this project" --sandbox read-only --output-format json
```

JSON output is on stdout; diagnostics are on stderr. Results include `status`:
`completed`, `blocked`, `failed`, `cancelled`, or `limit_reached`. Incomplete runs
exit with a nonzero status. A completed result still requires human review.

## Verification commands for this repository

```powershell
python -m pytest -m "not live" -q
python -m ruff check src tests benchmarks
python -m mypy src --ignore-missing-imports
python benchmarks/run_benchmarks.py
python benchmarks/token_efficiency.py --baseline-ref HEAD
```

The token comparison uses a local Git revision and synthetic fixtures. It estimates
request overhead, not actual billed savings or coding quality. The offline task
benchmarks use scripted model responses and independent tests; live model quality
requires a separate evaluation with your configured provider.
