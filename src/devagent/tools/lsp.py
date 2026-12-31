"""Optional LSP / static-diagnostics bridge for compiler-accurate feedback."""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path

from pydantic import BaseModel, Field

from devagent.security.boundaries import SecurityError, resolve_workspace_path
from devagent.security.permissions import PermissionCategory
from devagent.security.processes import process_options, terminate_process_tree
from devagent.tools.base import BaseTool, ToolContext, ToolOutput

KNOWN_LANGUAGE_SERVERS: dict[str, tuple[str, ...]] = {
    "python": ("pyright-langserver", "pyright", "ruff"),
    "typescript": ("typescript-language-server", "tsc"),
    "go": ("gopls",),
    "rust": ("rust-analyzer",),
}


def detect_available_servers() -> dict[str, list[str]]:
    """Return installed language-server / diagnostic binaries grouped by language."""
    found: dict[str, list[str]] = {}
    for lang, bins in KNOWN_LANGUAGE_SERVERS.items():
        present = [b for b in bins if shutil.which(b) is not None]
        if present:
            found[lang] = present
    return found


class LspDiagnosticsArgs(BaseModel):
    path: str = Field(
        default=".",
        description="Workspace-relative file or directory path to check for diagnostics.",
    )
    language: str = Field(
        default="python",
        description="Language backend to query (python, typescript, go, rust).",
    )


class LspDiagnosticsTool(BaseTool):
    """Run static diagnostics via installed language servers (pyright/ruff/tsc/gopls)."""

    name = "lsp_diagnostics"
    description = (
        "Run compiler/LSP diagnostics on a file or directory using installed backends "
        "(pyright, ruff, tsc, gopls) and return structured issues."
    )
    args_schema = LspDiagnosticsArgs
    permission = PermissionCategory.EXECUTION
    read_only = False
    timeout_seconds = 30.0

    @staticmethod
    def _build_command(language: str, target: Path) -> list[str] | None:
        if language == "python":
            if shutil.which("pyright"):
                return ["pyright", "--outputjson", str(target)]
            if shutil.which("ruff"):
                return ["ruff", "check", "--output-format", "json", str(target)]
            return None
        if language == "typescript" and shutil.which("tsc"):
            return ["tsc", "--noEmit", "--pretty", "false"]
        if language == "go" and shutil.which("gopls"):
            return ["gopls", "check", str(target)]
        return None

    @staticmethod
    def _format_json_diagnostics(raw: str) -> str:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return raw.strip()[:4000]

        lines: list[str] = []
        # Ruff JSON list format
        if isinstance(data, list):
            for item in data[:40]:
                loc = item.get("location", {})
                lines.append(
                    f"{item.get('filename', '?')}:{loc.get('row', '?')}:{loc.get('column', '?')} "
                    f"[{item.get('code', '')}] {item.get('message', '')}"
                )
            return "\n".join(lines) if lines else "No diagnostics."

        # Pyright JSON object format
        if isinstance(data, dict) and "generalDiagnostics" in data:
            for item in data.get("generalDiagnostics", [])[:40]:
                start = item.get("range", {}).get("start", {})
                lines.append(
                    f"{item.get('file', '?')}:{start.get('line', 0) + 1}:{start.get('character', 0) + 1} "
                    f"[{item.get('severity', 'error')}] {item.get('message', '')}"
                )
            return "\n".join(lines) if lines else "No diagnostics."

        return json.dumps(data)[:4000]

    async def run(self, args: LspDiagnosticsArgs, ctx: ToolContext) -> ToolOutput:
        try:
            target = resolve_workspace_path(ctx.workspace, args.path)
        except SecurityError as exc:
            return ToolOutput(content=str(exc), is_error=True)

        cmd = self._build_command(args.language.lower(), target)
        if not cmd:
            avail = detect_available_servers()
            return ToolOutput(
                content=(
                    f"No diagnostic backend installed for '{args.language}'. "
                    f"Detected servers: {avail or 'none'}."
                ),
                is_error=True,
            )

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(ctx.workspace),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            stdin=asyncio.subprocess.DEVNULL,
            **process_options(),
        )
        try:
            stdout, stderr = await proc.communicate()
        except asyncio.CancelledError:
            await terminate_process_tree(proc)
            raise
        raw_out = stdout.decode("utf-8", errors="replace").strip()
        raw_err = stderr.decode("utf-8", errors="replace").strip()

        if raw_out:
            formatted = self._format_json_diagnostics(raw_out)
            return ToolOutput(content=formatted, is_error=proc.returncode != 0)
        if raw_err:
            return ToolOutput(content=raw_err[:4000], is_error=proc.returncode != 0)
        return ToolOutput(content="No diagnostics.")
