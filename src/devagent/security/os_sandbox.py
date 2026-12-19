"""OS-level sandbox command wrapper (bubblewrap on Linux, sandbox-exec on macOS)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path


def check_docker_daemon(timeout: float = 2.0) -> bool:
    """Return True if the Docker CLI is present and the daemon responds."""
    if not shutil.which("docker"):
        return False
    try:
        proc = subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _win32_wsl_available() -> bool:
    return sys.platform == "win32" and shutil.which("wsl") is not None


def _win32_docker_available() -> bool:
    return sys.platform == "win32" and shutil.which("docker") is not None


def is_sandbox_supported() -> bool:
    """Return True only when OS-level filesystem/network isolation is available."""
    if sys.platform.startswith("linux") and shutil.which("bwrap"):
        return True
    if sys.platform == "darwin" and shutil.which("sandbox-exec"):
        return True
    return bool(_win32_docker_available())


def sandbox_status() -> str:
    """Describe the active OS sandbox guarantee."""
    if sys.platform.startswith("linux") and shutil.which("bwrap"):
        return "enforced:bwrap"
    if sys.platform == "darwin" and shutil.which("sandbox-exec"):
        return "enforced:sandbox-exec"
    if _win32_docker_available():
        return "enforced:docker"
    if _win32_wsl_available():
        return "partial:wsl"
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
        argv = [
            "bwrap",
            "--ro-bind",
            "/usr",
            "/usr",
            "--ro-bind",
            "/bin",
            "/bin",
        ]
        for extra in ("/lib", "/lib64", "/etc/ssl"):
            if Path(extra).exists():
                argv.extend(["--ro-bind", extra, extra])
        prefix = str(Path(sys.prefix).resolve())
        if Path(prefix).exists() and prefix != "/usr":
            argv.extend(["--ro-bind", prefix, prefix])
        argv.extend(
            [
                ro_flag,
                ws,
                ws,
                "--tmpfs",
                "/tmp",
                "--unshare-net",
                "sh",
                "-c",
                command,
            ]
        )
        return argv
    if sys.platform == "darwin" and shutil.which("sandbox-exec"):
        profile = "(version 1) (allow default) (deny network*)"
        if sandbox_mode == "read-only":
            profile += " (deny file-write*)"
        return ["sandbox-exec", "-p", profile, "sh", "-c", command]

    if sys.platform == "win32":
        if _win32_docker_available():
            mount_mode = "ro" if sandbox_mode == "read-only" else "rw"
            image = os.environ.get("DEVAGENT_DOCKER_IMAGE", "alpine:latest")
            return [
                "docker",
                "run",
                "--rm",
                "--network",
                "none",
                "--read-only",
                "--tmpfs",
                "/tmp:rw,noexec,nosuid,size=64m",
                "--pids-limit",
                "128",
                "--memory",
                "512m",
                "-v",
                f"{ws}:/workspace:{mount_mode}",
                "-w",
                "/workspace",
                image,
                "sh",
                "-c",
                command,
            ]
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
