"""Optional Playwright-backed browser inspection and screenshot tool."""

from __future__ import annotations

from pydantic import BaseModel, Field

from devagent.security.boundaries import resolve_workspace_path
from devagent.security.permissions import PermissionCategory
from devagent.tools.base import BaseTool, ToolContext, ToolOutput


class BrowserInspectArgs(BaseModel):
    url: str = Field(..., description="URL to navigate to and inspect.")
    selector: str | None = Field(default=None, description="Optional CSS selector to inspect.")
    click_selector: str | None = Field(default=None, description="Optional CSS selector to click.")
    fill_selector: str | None = Field(default=None, description="Optional CSS selector to fill.")
    fill_value: str | None = Field(default=None, description="Value to fill into fill_selector.")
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
                if args.click_selector:
                    allowed = await ctx.permissions.check(
                        PermissionCategory.EXTERNAL, "browser_click", f"click({args.click_selector})"
                    )
                    if not allowed:
                        return ToolOutput(content="Permission denied for browser click.", is_error=True)
                    await page.click(args.click_selector)
                if args.fill_selector and args.fill_value is not None:
                    allowed = await ctx.permissions.check(
                        PermissionCategory.EXTERNAL, "browser_fill", f"fill({args.fill_selector})"
                    )
                    if not allowed:
                        return ToolOutput(content="Permission denied for browser fill.", is_error=True)
                    await page.fill(args.fill_selector, args.fill_value)
                title = await page.title()
                target_sel = args.selector or "body"
                text = (await page.inner_text(target_sel))[:4000]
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
