"""Optional Playwright-backed browser inspection and screenshot tool."""

from __future__ import annotations

from pydantic import BaseModel, Field

from devagent.security.boundaries import resolve_workspace_path
from devagent.security.permissions import PermissionCategory
from devagent.tools.base import BaseTool, ToolContext, ToolOutput


class BrowserInspectArgs(BaseModel):
    url: str = Field(..., description="URL to navigate to and inspect.")
    screenshot_path: str | None = Field(
        default=None, description="Optional workspace-relative path to save a PNG screenshot."
    )


class BrowserInspectTool(BaseTool):
    """Navigate to a URL with Playwright, capture title/text/console errors and optional screenshot."""

    name = "browser_inspect"
    description = "Open a URL in a headless browser (requires playwright) to inspect text, console errors, and optionally save a screenshot."
    args_schema = BrowserInspectArgs
    permission = PermissionCategory.EXTERNAL
    read_only = True
    timeout_seconds = 30.0

    async def run(self, args: BrowserInspectArgs, ctx: ToolContext) -> ToolOutput:
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            return ToolOutput(
                content="Playwright is not installed. Run `pip install playwright && playwright install chromium` to enable browser_inspect.",
                is_error=True,
            )

        console_errors: list[str] = []
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            try:
                page = await browser.new_page()
                page.on(
                    "console",
                    lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
                )
                await page.goto(args.url, wait_until="domcontentloaded", timeout=20_000)
                title = await page.title()
                text = (await page.inner_text("body"))[:4000]
                if args.screenshot_path:
                    out_path = resolve_workspace_path(ctx.workspace, args.screenshot_path)
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    await page.screenshot(path=str(out_path))
            finally:
                await browser.close()

        err_block = "\n".join(console_errors[:10]) if console_errors else "None"
        return ToolOutput(
            content=f"Title: {title}\nConsole Errors:\n{err_block}\n\nBody Preview:\n{text}"
        )
