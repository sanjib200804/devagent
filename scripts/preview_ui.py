"""Export an example CLI session without model calls or shell execution."""

from __future__ import annotations

import argparse
from io import StringIO
from pathlib import Path

from rich.console import Console
from rich.text import Text

from devagent.providers.types import TokenUsage, ToolCall
from devagent.ui import terminal


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("docs"))
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    preview = Console(file=StringIO(), record=True, width=96, force_terminal=True,
                      theme=terminal.THEME)
    terminal.console = preview
    terminal.response_console = preview

    class StaticPreview(terminal.TerminalUI):
        def _progress(self, message: str) -> None:
            pass  # Export the durable transcript, without animation frames.

    terminal.render_banner("main", "configured provider", Path("E:/Projects/storefront"),
                           session_id="example", sandbox="workspace-write")
    preview.print(Text("dev > Fix the login redirect and run the tests.\n", style="bold accent"))
    ui = StaticPreview(interactive=True)
    for call, output in (
        (ToolCall(id="read", name="read_file", arguments={"path": "src/auth.py", "start_line": 20, "end_line": 60}), "source"),
        (ToolCall(id="edit", name="edit_file", arguments={"path": "src/auth.py"}), "@@ redirect @@\n-    return redirect('/')\n+    return redirect(next_url)"),
        (ToolCall(id="test", name="execute_tests", arguments={}), "[exit_code=0]\n12 passed in 0.83s"),
    ):
        ui.on_tool_start(call)
        ui.on_tool_end(call, output, False)
    preview.print()
    terminal.render_markdown("### Login redirect fixed\n\nThe login handler now preserves the requested destination.\n\n"
                             "```python\nreturn redirect(next_url)\n```\n\n"
                             "All **12 tests passed**. Use `/diff` to review the change.")
    terminal.render_usage(TokenUsage(total_tokens=6240, cached_tokens=3200, estimated_cost_usd=.0184),
                          status="completed", elapsed=4.2, tools=3)
    preview.print(Text(" EXECUTION   main   |   context 8%   |   6.2k tokens   $0.0184   |   /help ",
                       style="on #17212b #b8c4d1"))
    for extension, content in (
        ("svg", preview.export_svg(title="DevAgent / example session", clear=False)),
        ("html", preview.export_html(inline_styles=True, clear=False)),
    ):
        normalized = "\n".join(line.rstrip() for line in content.splitlines()) + "\n"
        (args.output_dir / f"cli-preview.{extension}").write_text(normalized, encoding="utf-8", newline="\n")
    print(f"Example previews saved to {args.output_dir.resolve()}")


if __name__ == "__main__":
    main()
