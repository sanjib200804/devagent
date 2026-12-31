"""Deterministic lifecycle hooks (.devagent/hooks.yaml and ~/.devagent/hooks.yaml)."""

from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path
from typing import Any

import yaml

from devagent.security.processes import process_options, terminate_process_tree

HOOK_EVENTS = (
    "session_start",
    "session_end",
    "user_prompt_submit",
    "pre_tool",
    "post_edit",
    "stop",
    "on_complete",
)


class HookRunner:
    """Runs configured shell hooks on lifecycle events with optional tool matchers and veto (exit 2)."""

    def __init__(self, workspace: Path, trust_workspace: bool = False, *, enabled: bool = True) -> None:
        self.workspace = workspace
        self.trust_workspace = trust_workspace
        self.hooks: dict[str, list[dict[str, str]]] = {e: [] for e in HOOK_EVENTS}
        if enabled:
            self._load()

    def _load(self) -> None:
        paths = [Path.home() / ".devagent" / "hooks.yaml"]
        if self.trust_workspace:
            paths.append(self.workspace / ".devagent" / "hooks.yaml")
        for path in paths:
            try:
                if not path.is_file():
                    continue
                data = yaml.safe_load(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    for key in self.hooks:
                        cmds = data.get(key, [])
                        if isinstance(cmds, list):
                            for item in cmds:
                                if isinstance(item, dict) and "command" in item:
                                    self.hooks[key].append(
                                        {
                                            "command": str(item["command"]),
                                            "matcher": str(item.get("matcher", "")),
                                        }
                                    )
                                else:
                                    self.hooks[key].append({"command": str(item), "matcher": ""})
            except (OSError, yaml.YAMLError):
                continue

    @staticmethod
    def is_vetoed(results: list[tuple[int, str]]) -> bool:
        """Return True if any hook returned exit code 2 (veto)."""
        return any(code == 2 for code, _ in results)

    async def run_event(
        self,
        event: str,
        payload: dict[str, Any] | None = None,
        tool_name: str = "",
        timeout: float = 30.0,
    ) -> list[tuple[int, str]]:
        """Execute all matching commands registered for event, returning [(exit_code, output)]."""
        results: list[tuple[int, str]] = []
        env = os.environ.copy()
        env["DEVAGENT_HOOK_EVENT"] = event
        if tool_name:
            env["DEVAGENT_TOOL_NAME"] = tool_name
        if payload is not None:
            env["DEVAGENT_HOOK_PAYLOAD"] = json.dumps(payload, default=str)

        for entry in self.hooks.get(event, []):
            matcher = entry.get("matcher", "")
            if matcher:
                if not tool_name:
                    continue
                try:
                    if not re.search(matcher, tool_name):
                        continue
                except re.error:
                    continue
            proc = await asyncio.create_subprocess_shell(
                entry["command"],
                cwd=str(self.workspace),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=env,
                stdin=asyncio.subprocess.DEVNULL,
                **process_options(),
            )
            try:
                out_bytes, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            except TimeoutError:
                await terminate_process_tree(proc)
                results.append((124, f"Hook timed out after {timeout}s."))
                continue
            except asyncio.CancelledError:
                await terminate_process_tree(proc)
                raise
            out = out_bytes.decode("utf-8", errors="replace") if out_bytes else ""
            results.append((proc.returncode or 0, out.strip()))
        return results
