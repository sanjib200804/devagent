"""Web fetch and search tools with EXTERNAL permission checks."""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, Field

from devagent.security.permissions import PermissionCategory
from devagent.tools.base import BaseTool, ToolContext, ToolOutput


def _is_safe_public_url(url: str) -> tuple[bool, str]:
    """Block non-HTTP(S) schemes and loopback/private/link-local SSRF targets."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False, f"Blocked unsupported URL scheme: {parsed.scheme!r}"
    host = parsed.hostname
    if not host:
        return False, "Invalid URL: missing hostname."
    if host.lower() in ("localhost", "ip6-localhost"):
        return False, f"Blocked local/loopback URL host: {host}"
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return True, ""  # Let httpx report DNS errors naturally
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            continue
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved:
            return False, f"Blocked SSRF target IP ({addr}) for host {host}."
    return True, ""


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
        ok, reason = _is_safe_public_url(args.url)
        if not ok:
            return ToolOutput(content=reason, is_error=True)
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=False) as client:
            resp = await client.get(args.url)
            if resp.is_redirect and resp.headers.get("location"):
                next_url = str(resp.url.join(resp.headers["location"]))
                ok_redir, reason_redir = _is_safe_public_url(next_url)
                if not ok_redir:
                    return ToolOutput(content=f"Redirect blocked: {reason_redir}", is_error=True)
                resp = await client.get(next_url)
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
