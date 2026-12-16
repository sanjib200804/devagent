"""Rich terminal rendering and interactive permission prompts."""

from __future__ import annotations

from pathlib import Path

from rich.console import Console
from rich.panel import Panel

from devagent.providers.types import TokenUsage, ToolCall
from devagent.security.permissions import PermissionCategory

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


def on_tool_start(tc: ToolCall) -> None:
    console.print(f"[dim]→ Running[/dim] [cyan]{tc.name}[/cyan] {tc.arguments}")


def on_tool_end(tc: ToolCall, output: str, is_error: bool) -> None:
    mark = "[red]✗[/red]" if is_error else "[green]✓[/green]"
    console.print(f"  {mark} [bold]{tc.name}[/bold]")
    if not is_error and tc.name in ("edit_file", "edit_file_lines") and "@@" in output:
        for line in output.splitlines()[:25]:
            if line.startswith("+") and not line.startswith("+++"):
                console.print(f"    [green]{line}[/green]")
            elif line.startswith("-") and not line.startswith("---"):
                console.print(f"    [red]{line}[/red]")


def on_text(text: str) -> None:
    console.print(text, end="", markup=False)


def render_usage(usage: TokenUsage) -> None:
    console.print(
        f"[dim]Tokens: {usage.total_tokens} "
        f"(prompt={usage.prompt_tokens}, completion={usage.completion_tokens}) "
        f"| Est. Cost: ${usage.estimated_cost_usd:.5f}[/dim]"
    )


async def prompt_permission(category: PermissionCategory, tool_name: str, summary: str) -> bool | str:
    console.print(
        f"\n[yellow][PERMISSION REQUIRED][/yellow] "
        f"Category=[bold]{category.value}[/bold] Tool=[cyan]{tool_name}[/cyan]\n"
        f"  {summary[:200]}"
    )
    ans = console.input("[bold]Allow? (y=yes / a=always / N=no): [/bold]").strip().lower()
    if ans in ("a", "always"):
        return "always"
    return ans in ("y", "yes")
