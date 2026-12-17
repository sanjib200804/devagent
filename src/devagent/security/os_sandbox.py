"""OS-level sandbox command wrapper (bubblewrap on Linux, sandbox-exec on macOS)."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path


def is_sandbox_supported() -> bool:
    """Return True only when OS-level filesystem/network isolation is available."""
    if sys.platform.startswith("linux") and shutil.which("bwrap"):
        return True
    if sys.platform == "darwin" and shutil.which("sandbox-exec"):
        return True
    return False


def sandbox_status() -> str:
    """Describe the active OS sandbox guarantee."""
    if sys.platform.startswith("linux") and shutil.which("bwrap"):
        return "enforced:bwrap"
    if sys.platform == "darwin" and shutil.which("sandbox-exec"):
        return "enforced:sandbox-exec"
    if sys.platform == "win32":
        return "degraded:win32-no-os-sandbox"
    return "degraded:no-os-sandbox"


def wrap_sandboxed_command(command: str, workspace: Path, sandbox_mode: str = "workspace-write") -> list[str]:
    """Return an argv list wrapped with OS-level isolation when available."""
    if sandbox_mode == "danger-full-access":
        return ["sh", "-c", command] if sys.platform != "win32" else ["powershell", "-Command", command]

    ws = str(workspace.resolve())
    if sys.platform.startswith("linux") and shutil.which("bwrap"):
        ro_flag = "--ro-bind" if sandbox_mode == "read-only" else "--bind"
        return [
            "bwrap",
            "--ro-bind",
            "/usr",
            "/usr",
            "--ro-bind",
            "/bin",
            "/bin",
            ro_flag,
            ws,
            ws,
            "--unshare-net",
            "sh",
            "-c",
            command,
        ]
    if sys.platform == "darwin" and shutil.which("sandbox-exec"):
        profile = "(version 1) (allow default) (deny network*)"
        if sandbox_mode == "read-only":
            profile += " (deny file-write*)"
        return ["sandbox-exec", "-p", profile, "sh", "-c", command]

    if sys.platform == "win32":
        if sandbox_mode == "read-only":
            return [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Restricted",
                "-Command",
                command,
            ]
        return ["powershell", "-NoProfile", "-NonInteractive", "-Command", command]
    return ["sh", "-c", command]
