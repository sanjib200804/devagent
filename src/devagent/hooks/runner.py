"""Deterministic lifecycle hooks (.devagent/hooks.yaml and ~/.devagent/hooks.yaml)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import yaml


class HookRunner:
    """Runs configured shell hooks on pre_tool, post_edit, and on_complete."""

    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        self.hooks: dict[str, list[str]] = {"pre_tool": [], "post_edit": [], "on_complete": []}
        self._load()

    def _load(self) -> None:
        for path in (
            Path.home() / ".devagent" / "hooks.yaml",
            self.workspace / ".devagent" / "hooks.yaml",
        ):
            try:
                if not path.is_file():
                    continue
                data = yaml.safe_load(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    for key in self.hooks:
                        cmds = data.get(key, [])
                        if isinstance(cmds, list):
                            self.hooks[key].extend(str(c) for c in cmds)
            except OSError:
                continue

    async def run_event(self, event: str) -> list[tuple[int, str]]:
        """Execute all commands registered for event, returning [(exit_code, output)]."""
        results: list[tuple[int, str]] = []
        for cmd in self.hooks.get(event, []):
            proc = await asyncio.create_subprocess_shell(
                cmd,
                cwd=str(self.workspace),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            out_bytes, _ = await asyncio.wait_for(proc.communicate(), timeout=30.0)
            out = out_bytes.decode("utf-8", errors="replace") if out_bytes else ""
            results.append((proc.returncode or 0, out.strip()))
        return results
