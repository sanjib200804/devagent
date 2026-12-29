"""Terminal presentation, streamed responses, and keyboard permission prompts."""

from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path

from prompt_toolkit.application import Application
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import Layout
from prompt_toolkit.layout.containers import Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.styles import Style
from rich import box
from rich.console import Console
from rich.live import Live
from rich.markdown import Markdown
from rich.panel import Panel
from rich.status import Status
from rich.table import Table
from rich.text import Text
from rich.theme import Theme

from devagent import __version__
from devagent.providers.types import TokenUsage, ToolCall
from devagent.security.boundaries import redact_secrets
from devagent.security.permissions import PermissionCategory, suggest_allow_rule

THEME = Theme({
    "accent": "#5eead4", "muted": "dim", "success": "green",
    "warning": "yellow", "failure": "red", "heading": "bold cyan",
})
console = Console(stderr=True, theme=THEME)
response_console = Console(theme=THEME)
PROMPT_STYLE = Style.from_dict({
    "prompt": "bold #5eead4",
    "continuation": "#64748b",
    "bottom-toolbar": "bg:#17212b #b8c4d1",
    "bottom-toolbar.mode": "bg:#17212b #5eead4 bold",
    "completion-menu.completion": "bg:#17212b #cbd5e1",
    "completion-menu.completion.current": "bg:#28454a #5eead4 bold",
    "completion-menu.meta.completion": "bg:#17212b #94a3b8",
    "completion-menu.meta.completion.current": "bg:#28454a #cbd5e1",
    "auto-suggestion": "#64748b",
})
if "NO_COLOR" in os.environ or os.environ.get("TERM") == "dumb":
    PROMPT_STYLE = Style.from_dict({})
COMMAND_DESCRIPTIONS = {
    "/help": "Commands and keyboard shortcuts", "/init": "Create project configuration",
    "/model": "Switch or configure a model", "/models": "List configured models",
    "/provider": "Inspect the current provider", "/config": "View configuration",
    "/plan": "Analyze without making changes", "/execute": "Enable coding tools",
    "/compact": "Reduce conversation context", "/context": "Show context usage",
    "/doctor": "Check the local environment", "/vim": "Toggle Vim editing",
    "/clear": "Start a fresh conversation", "/resume": "Resume a saved session",
    "/permissions": "View active permissions", "/agents": "List specialist roles",
    "/skills": "List reusable skills", "/install": "Install a skill from a URL",
    "/mcp": "Manage connected tools", "/swarm": "Run independent specialist tasks",
    "/memory": "View or update project memory", "/cost": "Show session token usage",
    "/diff": "Review current Git changes", "/undo": "Undo the last file checkpoint",
    "/rewind": "Undo files and the last request", "/exit": "Exit DevAgent",
}
_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")
_CONTROLS = dict.fromkeys([*range(9), *range(11, 32), 127])


def _safe(value: object) -> str:
    return _ANSI.sub("", redact_secrets(str(value))).translate(_CONTROLS)


def _compact_number(value: int) -> str:
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f}m"
    return f"{value / 1000:.1f}k" if value >= 1000 else str(value)


def render_banner(
    model_alias: str, provider: str, workspace: Path, *,
    sandbox: str = "workspace-write", session_id: str = "",
) -> None:
    body = Text()
    body.append("DEVAGENT", style="bold accent")
    body.append(f"  v{__version__}\n", style="muted")
    body.append("Your coding workspace\n\n", style="muted")
    body.append("Model      ", style="muted")
    body.append(_safe(model_alias), style="bold")
    body.append(f"  /  {_safe(provider)}\n", style="muted")
    body.append("Workspace  ", style="muted")
    body.append(_safe(workspace) + "\n")
    body.append("Access     ", style="muted")
    body.append(_safe(sandbox))
    if session_id:
        body.append(f"  /  session {_safe(session_id[:12])}", style="muted")
    body.append("\n\nAsk for a change, attach @files, or type /help.", style="muted")
    console.print()
    console.print(Panel(body, border_style="accent", box=box.ROUNDED,
                        padding=(1, 2), width=min(console.width, 96)))
    console.print("  Enter send   Ctrl+J / Alt+Enter newline   Tab complete   Ctrl+D exit", style="muted")
    console.print()


def render_help() -> None:
    table = Table(box=box.SIMPLE, show_header=True, padding=(0, 2), expand=False)
    table.add_column("Command", style="accent", no_wrap=True)
    table.add_column("What it does")
    for command, description in COMMAND_DESCRIPTIONS.items():
        table.add_row(command, description)
    console.print(table)
    console.print("  Ctrl+J / Alt+Enter newline  |  Up/Down history  |  Ctrl+L clear  |  Ctrl+G editor", style="muted")


def prompt_message(mode: str) -> FormattedText:
    return FormattedText([("class:prompt", "plan > " if mode == "plan" else "dev > ")])


def prompt_toolbar(mode: str, model: str, used: int, limit: int, usage: TokenUsage) -> FormattedText:
    percent = used / limit * 100 if limit else 0
    return FormattedText([
        ("class:bottom-toolbar.mode", f"  {mode.upper()}  "),
        ("class:bottom-toolbar", f" {_safe(model)[:24]}  |  context {percent:.0f}%  |  "
         f"{_compact_number(usage.total_tokens)} tokens  ${usage.estimated_cost_usd:.4f}  |  /help "),
    ])


_TOOL_LABELS = {
    "read_file": "Read", "create_file": "Create", "write_file": "Write",
    "edit_file": "Edit", "edit_file_lines": "Edit lines", "apply_patch": "Patch",
    "delete_file": "Delete", "move_file": "Move", "list_directory": "List",
    "search_files": "Find files", "search_content": "Search", "search_code": "Search code",
    "execute_command": "Run", "execute_tests": "Tests", "execute_linter": "Lint",
    "execute_typecheck": "Type check", "execute_build": "Build", "execute_python": "Python",
    "start_background_process": "Start process", "inspect_process": "Process output",
    "inspect_project_structure": "Inspect project", "build_repo_map": "Map repository",
    "delegate_subagent": "Delegate", "orchestrate_tasks": "Orchestrate",
    "todo_write": "Checklist", "discover_tools": "Find tools", "load_skill": "Load skill",
    "read_tool_output": "Read output",
}


def _friendly_tool_name(name: str) -> str:
    return _TOOL_LABELS.get(name, name.replace("_", " ").capitalize())


def _format_tool_call(tc: ToolCall) -> str:
    args = tc.arguments or {}
    detail = args.get("command") or args.get("path") or args.get("query") or args.get("url") or args.get("name") or ""
    if tc.name == "move_file":
        detail = f"{args.get('source', '')} -> {args.get('destination', '')}"
    elif tc.name == "apply_patch":
        hunks = args.get("hunks", [])
        detail = ", ".join(dict.fromkeys(str(h.get("path", "")) for h in hunks if isinstance(h, dict)))
    elif tc.name == "search_files":
        detail = args.get("pattern", "")
    elif tc.name == "read_file" and args.get("start_line"):
        detail = f"{detail}:{args['start_line']}" + (f"-{args['end_line']}" if args.get("end_line") else "")
    elif tc.name == "todo_write":
        detail = f"{len(args.get('todos') or [])} steps"
    elif tc.name == "delegate_subagent":
        detail = args.get("role", "")
    safe_detail = " ".join(_safe(detail).split())
    if len(safe_detail) > 120:
        safe_detail = safe_detail[:117] + "..."
    return f"{_friendly_tool_name(tc.name)}  {safe_detail}".rstrip()


class TerminalUI:
    """Keep transient progress separate from the durable response and tool history."""

    def __init__(self, *, interactive: bool = False) -> None:
        self.interactive = interactive
        self._status: Status | None = None
        self._live: Live | None = None
        self._buffer = ""
        self._last_response = ""
        self._rendered_text = ""
        self._tools: dict[str, tuple[float, str]] = {}
        self._started = time.monotonic()
        self._tool_count = 0

    def begin_task(self) -> None:
        self.finish_response()
        self._last_response = ""
        self._rendered_text = ""
        self._tools.clear()
        self._started = time.monotonic()
        self._tool_count = 0

    def stop_progress(self) -> None:
        if self._status is not None:
            self._status.stop()
            self._status = None

    def _progress(self, message: str) -> None:
        if not self.interactive or not console.is_terminal or console.is_dumb_terminal or console.no_color:
            return
        if self._status is None:
            self._status = console.status(Text(message, style="muted"), spinner="dots", spinner_style="accent")
            self._status.start()
        else:
            self._status.update(Text(message, style="muted"))

    def on_status(self, message: str) -> None:
        self.finish_response()
        match = re.search(r"Turn ([\d/]+)", message)
        label = f"Thinking  /  turn {match.group(1)}" if match else _safe(message)
        if self.interactive and console.is_terminal and not console.is_dumb_terminal and not console.no_color:
            self._progress(label)
        else:
            console.print(Text("  " + label, style="muted"))

    def on_text(self, text: str) -> None:
        self.stop_progress()
        self._buffer += text
        if self.can_retract_response:
            if self._live is None:
                self._live = Live(Markdown(self._buffer), console=response_console, transient=True,
                                  refresh_per_second=8, vertical_overflow="crop")
                self._live.start()
            else:
                self._live.update(Markdown(self._buffer))
        else:
            # Keep exact Markdown/code bytes when output is piped or redirected.
            response_console.file.write(text)
            response_console.file.flush()

    @property
    def can_retract_response(self) -> bool:
        return bool(self.interactive and response_console.is_terminal and not response_console.is_dumb_terminal
                    and not response_console.no_color)

    def reset_response(self) -> None:
        """Discard an interrupted live draft without committing it to the transcript."""
        self.stop_progress()
        if self._live is not None:
            self._live.stop()
            self._live = None
        self._buffer = ""
        self._last_response = ""

    def finish_response(self) -> None:
        self.stop_progress()
        if not self._buffer:
            return
        if self._live is not None:
            self._live.stop()
            self._live = None
            response_console.print(Markdown(self._buffer))
            response_console.print()
        elif not self._buffer.endswith("\n"):
            response_console.print()
        self._last_response = self._buffer
        self._rendered_text += self._buffer
        self._buffer = ""

    def on_tool_start(self, tc: ToolCall) -> None:
        self.finish_response()
        label = _format_tool_call(tc)
        self._tools[tc.id] = (time.monotonic(), label)
        self._tool_count += 1
        self._progress(f"{label}" + (f"  /  {len(self._tools)} active" if len(self._tools) > 1 else ""))
        if not self.interactive or not console.is_terminal or console.is_dumb_terminal or console.no_color:
            console.print(Text("  run  " + label, style="muted"))

    def on_tool_end(self, tc: ToolCall, output: str, is_error: bool) -> None:
        self.stop_progress()
        started, label = self._tools.pop(tc.id, (time.monotonic(), _format_tool_call(tc)))
        elapsed = max(0, time.monotonic() - started)
        row = Text("  FAIL  " if is_error else "  OK    ", style="failure" if is_error else "success")
        row.append(label, style="default")
        row.append(f"  {elapsed:.1f}s", style="muted")
        console.print(row)
        safe_output = _safe(output)
        if is_error:
            for line in [line.strip() for line in safe_output.splitlines() if line.strip()][:6]:
                console.print(Text("        " + line[:220], style="failure"))
        elif tc.name == "todo_write":
            for line in safe_output.splitlines()[:12]:
                console.print(Text("        " + line, style="muted"))
        elif tc.name in {"edit_file", "edit_file_lines"}:
            changes = [line for line in safe_output.splitlines()
                       if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))]
            for line in changes[:12]:
                console.print(Text("        " + line[:180], style="success" if line.startswith("+") else "failure"))
            if len(changes) > 12:
                console.print("        More changes available in /diff", style="muted")
        elif tc.name in {"execute_tests", "execute_linter", "execute_typecheck", "execute_build", "execute_command"}:
            lines = [line.strip() for line in safe_output.splitlines() if line.strip() and not line.startswith("[exit_code=")]
            for line in lines[-3:]:
                console.print(Text("        " + line[:180], style="muted"))
        if self._tools:
            self._progress(f"{len(self._tools)} tool(s) still running")

    async def permission(self, category: PermissionCategory, tool_name: str, summary: str) -> bool | str:
        self.finish_response()
        return await prompt_permission(category, tool_name, summary)

    def finish_task(self, final_text: str, status: str, usage: TokenUsage) -> None:
        self.finish_response()
        if final_text and not self._rendered_text.endswith(final_text):
            extra = final_text[len(self._last_response):] if self._last_response and final_text.startswith(self._last_response) else final_text
            render_markdown(extra.strip())
        render_usage(usage, status=status, elapsed=time.monotonic() - self._started, tools=self._tool_count)


_default_ui = TerminalUI()


def on_tool_start(tc: ToolCall) -> None:
    _default_ui.on_tool_start(tc)


def on_tool_end(tc: ToolCall, output: str, is_error: bool) -> None:
    _default_ui.on_tool_end(tc, output, is_error)


def on_status(message: str) -> None:
    _default_ui.on_status(message)


def on_text(text: str) -> None:
    _default_ui.on_text(text)


def render_markdown(text: str) -> None:
    response_console.print(Markdown(text))


def render_usage(usage: TokenUsage, *, status: str | None = None, elapsed: float | None = None, tools: int = 0) -> None:
    row = Text()
    if status is not None:
        labels = {"completed": "COMPLETED", "failed": "FAILED", "blocked": "BLOCKED",
                  "cancelled": "CANCELLED", "limit_reached": "LIMIT REACHED"}
        row.append(labels.get(status, status.upper()), style="success" if status == "completed" else "warning" if status != "failed" else "failure")
        row.append(f"  {tools} tool(s)  {elapsed or 0:.1f}s  |  ", style="muted")
    row.append(f"Session {_compact_number(usage.total_tokens)} tokens", style="muted")
    row.append(f"  /  ${usage.estimated_cost_usd:.4f} estimated", style="muted")
    if usage.cached_tokens:
        row.append(f"  /  {_compact_number(usage.cached_tokens)} cached", style="muted")
    console.print()
    console.print(row)
    console.print()


async def prompt_permission(category: PermissionCategory, tool_name: str, summary: str) -> bool | str:
    label = _friendly_tool_name(tool_name)
    suggested_rule = suggest_allow_rule(tool_name, summary)
    body = Text(f"{label}  /  {category.value}\n\n", style="bold")
    body.append(_safe(summary), style="default")
    console.print(Panel(body, title="[bold yellow]Permission required[/bold yellow]", border_style="yellow",
                        box=box.ROUNDED, padding=(1, 2), width=min(console.width, 96)))
    if sys.stdin.isatty():
        options = [("yes", "Allow once")]
        if suggested_rule:
            options.append((f"allow_rule:{suggested_rule}", f"Allow prefix this session: {_safe(suggested_rule)}"))
        options.append(("always", f"Allow ALL {category.value} tools this session"))
        options.append(("no", "Deny"))
        idx = len(options) - 1

        def get_text() -> FormattedText:
            lines: list[tuple[str, str]] = [("bold", "  Choose with Up/Down + Enter. Tab adds denial feedback. Esc cancels.\n")]
            for i, (_, text) in enumerate(options):
                lines.append(("class:prompt" if i == idx else "", f"  {'>' if i == idx else ' '} {text}\n"))
            return FormattedText(lines)

        kb = KeyBindings()

        @kb.add("up")
        def up(event):
            nonlocal idx
            idx = (idx - 1) % len(options)

        @kb.add("down")
        def down(event):
            nonlocal idx
            idx = (idx + 1) % len(options)

        @kb.add("enter")
        def enter(event):
            event.app.exit(result=options[idx][0])

        @kb.add("tab")
        def comment(event):
            event.app.exit(result="comment")

        @kb.add("escape")
        @kb.add("c-c")
        def cancel(event):
            event.app.exit(result="no")

        app: Application[str] = Application(
            layout=Layout(Window(FormattedTextControl(get_text))),
            key_bindings=kb, full_screen=False, style=PROMPT_STYLE,
        )
        try:
            choice = await app.run_async()
        except (EOFError, KeyboardInterrupt):
            return False
        if choice == "comment":
            try:
                from prompt_toolkit import PromptSession

                note = await PromptSession[str]().prompt_async("Feedback for agent: ")
            except (EOFError, KeyboardInterrupt):
                return False
            return f"deny:{note.strip()}" if note.strip() else False
        if choice.startswith("allow_rule:"):
            return choice
        return "always" if choice == "always" else choice == "yes"

    hint = f" / p=prefix ({_safe(suggested_rule)})" if suggested_rule else ""
    try:
        ans = console.input(f"Allow? y=once{hint} / a=all {category.value} / Enter=deny: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False
    if ans in ("p", "prefix") and suggested_rule:
        return f"allow_rule:{suggested_rule}"
    return "always" if ans in ("a", "always") else ans in ("y", "yes")


def render_diff_preview(diff_text: str) -> None:
    from rich.syntax import Syntax

    if not diff_text.strip():
        console.print("No changes to preview.", style="muted")
        return
    console.print(Syntax(_safe(diff_text), "diff", theme="ansi_dark", line_numbers=False))
