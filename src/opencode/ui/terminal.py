"""Rich terminal rendering and interactive permission prompts."""

from __future__ import annotations

from pathlib import Path

from rich.console import Console
from rich.panel import Panel

from opencode.providers.types import TokenUsage, ToolCall
from opencode.security.permissions import PermissionCategory

console = Console()


def render_banner(model_alias: str, provider: str, workspace: Path) -> None:
    body = (
        f"[bold cyan]OPENCODE CLI[/bold cyan]\n"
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


def on_text(text: str) -> None:
    console.print(text)


def render_usage(usage: TokenUsage) -> None:
    console.print(
        f"[dim]Tokens: {usage.total_tokens} "
        f"(prompt={usage.prompt_tokens}, completion={usage.completion_tokens}) "
        f"| Est. Cost: ${usage.estimated_cost_usd:.5f}[/dim]"
    )


async def prompt_permission(category: PermissionCategory, tool_name: str, summary: str) -> bool:
    console.print(
        f"\n[yellow][PERMISSION REQUIRED][/yellow] "
        f"Category=[bold]{category.value}[/bold] Tool=[cyan]{tool_name}[/cyan]\n"
        f"  {summary[:200]}"
    )
    ans = console.input("[bold]Allow? [y/N]: [/bold]").strip().lower()
    return ans in ("y", "yes")
