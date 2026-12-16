"""Web fetch and search tools with EXTERNAL permission checks."""

from __future__ import annotations

import httpx
from pydantic import BaseModel, Field

from opencode.security.permissions import PermissionCategory
from opencode.tools.base import BaseTool, ToolContext, ToolOutput


class FetchUrlArgs(BaseModel):
    url: str
    max_chars: int = Field(default=10_000, gt=0, le=50_000)


class FetchUrlTool(BaseTool):
    name = "fetch_url"
    description = "Fetch text content from an HTTP/HTTPS URL."
    args_schema = FetchUrlArgs
    permission = PermissionCategory.EXTERNAL
    read_only = True

    async def run(self, args: FetchUrlArgs, ctx: ToolContext) -> ToolOutput:
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
            resp = await client.get(args.url)
            resp.raise_for_status()
            return ToolOutput(content=resp.text[: args.max_chars])


class WebSearchArgs(BaseModel):
    query: str


class WebSearchTool(BaseTool):
    name = "web_search"
    description = "Search the web via DuckDuckGo Instant Answer API."
    args_schema = WebSearchArgs
    permission = PermissionCategory.EXTERNAL
    read_only = True

    async def run(self, args: WebSearchArgs, ctx: ToolContext) -> ToolOutput:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                "https://api.duckduckgo.com/",
                params={"q": args.query, "format": "json", "no_html": "1"},
            )
            resp.raise_for_status()
            data = resp.json()
            abstract = data.get("AbstractText") or ""
            topics = [
                t.get("Text", "")
                for t in data.get("RelatedTopics", [])[:5]
                if isinstance(t, dict) and t.get("Text")
            ]
            out = "\n".join([x for x in [abstract, *topics] if x])
            return ToolOutput(content=out or "No instant results found.")
