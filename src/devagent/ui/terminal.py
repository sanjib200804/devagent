"""Rich terminal rendering and interactive permission prompts."""

from __future__ import annotations

import re
import sys
from pathlib import Path

from prompt_toolkit.application import Application
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import Layout
from prompt_toolkit.layout.containers import Window
from prompt_toolkit.layout.controls import FormattedTextControl
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel

from devagent.providers.types import TokenUsage, ToolCall
from devagent.security.permissions import PermissionCategory, suggest_allow_rule

console = Console()


def render_banner(model_alias: str, provider: str, workspace: Path) -> None:
    body = (
        f"[bold cyan]devagent CLI[/bold cyan]\n"
        f"[dim]Autonomous Coding Agent[/dim]\n"
        f"─────────────────────────\n"
        f"Model: [green]{model_alias}[/green]\n"
        f"Provider: [yellow]{provider}[/yellow]\n"
        f"Workspace: [blue]{workspace}[/blue]"
    )
    console.print(Panel(body, border_style="cyan", expand=False))


_TOOL_LABELS: dict[str, str] = {
    "read_file": "Reading",
    "create_file": "Creating",
    "write_file": "Writing",
    "edit_file": "Editing",
    "edit_file_lines": "Editing",
    "delete_file": "Deleting",
    "move_file": "Moving",
    "list_directory": "Listing",
    "search_files": "Searching files",
    "search_content": "Searching code",
    "execute_command": "Running command",
    "execute_tests": "Running tests",
    "execute_linter": "Linting",
    "start_background_process": "Starting background process",
    "inspect_project_structure": "Inspecting project",
    "build_repo_map": "Building repo map",
    "delegate_subagent": "Delegating subagent",
    "todo_write": "Updating checklist",
}


def _friendly_tool_name(name: str) -> str:
    return _TOOL_LABELS.get(name, name.replace("_", " ").capitalize())


def _format_tool_call(tc: ToolCall) -> str:
    args = tc.arguments or {}
    if tc.name == "execute_command":
        cmd = str(args.get("command", "")).strip()
        preview = cmd if len(cmd) <= 100 else cmd[:97] + "..."
        return f"Bash({preview})"
    if tc.name in ("read_file", "create_file", "write_file", "edit_file", "edit_file_lines", "delete_file"):
        return f"{_friendly_tool_name(tc.name)}({args.get('path', '')})"
    if tc.name == "list_directory":
        return f"List({args.get('path', '.')})"
    if tc.name == "search_files":
        return f"Glob({args.get('pattern', '')})"
    if tc.name == "search_content":
        return f"Grep({args.get('query', '')})"
    if tc.name == "todo_write":
        todos = args.get("todos")
        count = len(todos) if isinstance(todos, list) else 0
        return f"Todos({count} item(s))"
    if args:
        compact = ", ".join(f"{k}={str(v)[:40]}" for k, v in list(args.items())[:3])
        return f"{_friendly_tool_name(tc.name)}({compact})"
    return _friendly_tool_name(tc.name)


def on_tool_start(tc: ToolCall) -> None:
    console.print(f"[cyan]●[/cyan] [bold]{_format_tool_call(tc)}[/bold]")


def on_tool_end(tc: ToolCall, output: str, is_error: bool) -> None:
    mark = "[red]✗[/red]" if is_error else "[green]✓[/green]"
    label = _friendly_tool_name(tc.name)
    console.print(f"  {mark} [bold]{label}[/bold]")
    if is_error and output:
        err_lines = [line.strip() for line in output.splitlines() if line.strip()][:4]
        for line in err_lines:
            snippet = line if len(line) <= 160 else line[:157] + "..."
            console.print(f"    [dim red]{snippet}[/dim red]")
        return
    if not is_error and tc.name == "todo_write" and output:
        for line in output.splitlines()[:12]:
            console.print(f"    [dim]{line}[/dim]")
        return
    if not is_error and tc.name in ("edit_file", "edit_file_lines") and "@@" in output:
        for line in output.splitlines()[:25]:
            if line.startswith("+") and not line.startswith("+++"):
                console.print(f"    [green]{line}[/green]")
            elif line.startswith("-") and not line.startswith("---"):
                console.print(f"    [red]{line}[/red]")


def on_status(message: str) -> None:
    console.print(f"[dim cyan]{message}[/dim cyan]")


def on_text(text: str) -> None:
    cleaned = re.sub(r"(?m)^#{1,6}\s+", "", text).replace("**", "")
    console.print(cleaned, end="", markup=False)


def render_markdown(text: str) -> None:
    """Render full markdown with syntax-highlighted code blocks."""
    console.print(Markdown(text))


def render_usage(usage: TokenUsage) -> None:
    console.print(
        f"[dim]Tokens: {usage.total_tokens} "
        f"(prompt={usage.prompt_tokens}, completion={usage.completion_tokens}) "
        f"| Est. Cost: ${usage.estimated_cost_usd:.5f}[/dim]"
    )


async def prompt_permission(category: PermissionCategory, tool_name: str, summary: str) -> bool | str:
    label = _friendly_tool_name(tool_name)
    suggested_rule = suggest_allow_rule(tool_name, summary)
    console.print(
        f"\n[yellow][PERMISSION REQUIRED][/yellow] "
        f"Category=[bold]{category.value}[/bold] Action=[cyan]{label}[/cyan]\n"
        f"  {summary[:200]}"
    )
    if sys.stdin.isatty():
        options: list[tuple[str, str]] = [
            ("yes", "Yes — allow once"),
        ]
        if suggested_rule:
            options.append((f"allow_rule:{suggested_rule}", f"Always — allow {suggested_rule} this session"))
        options.append(("always", f"Always — allow all {category.value} this session"))
        options.append(("no", "No — deny (Tab to add feedback)"))
        idx = 0

        def _get_text() -> list[tuple[str, str]]:
            lines: list[tuple[str, str]] = [("bold yellow", "Need permission (↑/↓ + Enter):\n")]
            for i, (_, text) in enumerate(options):
                if i == idx:
                    lines.append(("bold cyan", f"  ● {text}\n"))
                else:
                    lines.append(("", f"  ○ {text}\n"))
            return lines

        kb = KeyBindings()

        @kb.add("up")
        def _up(event: object) -> None:
            nonlocal idx
            idx = (idx - 1) % len(options)

        @kb.add("down")
        def _down(event: object) -> None:
            nonlocal idx
            idx = (idx + 1) % len(options)

        @kb.add("enter")
        def _enter(event: object) -> None:
            event.app.exit(result=options[idx][0])  # type: ignore[attr-defined]

        @kb.add("tab")
        def _tab(event: object) -> None:
            event.app.exit(result="comment")  # type: ignore[attr-defined]

        from prompt_toolkit.formatted_text import FormattedText

        app: Application[str] = Application(
            layout=Layout(Window(FormattedTextControl(lambda: FormattedText(_get_text())))),
            key_bindings=kb,
            full_screen=False,
        )
        choice = await app.run_async()
        if choice == "comment":
            note = console.input("[dim]Comment/instruction for agent: [/dim]").strip()
            if note:
                console.print(f"[dim]Sent to agent: {note}[/dim]")
                return f"deny:{note}"
            return False
        if choice.startswith("allow_rule:"):
            return choice
        if choice == "always":
            return "always"
        return choice == "yes"

    hint = f" / p=prefix ({suggested_rule})" if suggested_rule else ""
    ans = console.input(f"[bold]Allow? (y=yes{hint} / a=always / N=no): [/bold]").strip().lower()
    if ans in ("p", "prefix") and suggested_rule:
        return f"allow_rule:{suggested_rule}"
    if ans in ("a", "always"):
        return "always"
    return ans in ("y", "yes")


def render_diff_preview(diff_text: str) -> None:
    """Render a syntax-highlighted unified diff preview in the terminal."""
    from rich.syntax import Syntax

    if not diff_text.strip():
        console.print("[dim]No changes to preview.[/dim]")
        return
    console.print(Syntax(diff_text, "diff", theme="monokai", line_numbers=False))
