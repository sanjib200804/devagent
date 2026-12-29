"""Workspace boundary enforcement, secret redaction, and command safety checks."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

_SECRET_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"(sk-[A-Za-z0-9_-]{20,})"),
    re.compile(r"(sk-ant-[A-Za-z0-9_-]{20,})"),
    re.compile(r"(AIza[0-9A-Za-z_-]{35})"),
    re.compile(r"(ghp_[A-Za-z0-9]{36})"),
    re.compile(r"(xox[baprs]-[A-Za-z0-9-]{10,})"),
    re.compile(r"(?i)bearer\s+([A-Za-z0-9_\-\.]{16,})"),
    re.compile(r"(?i)(api_key|secret|token|password)\s*[:=]\s*['\"]?([A-Za-z0-9_\-\.]{12,})['\"]?"),
]

_DANGEROUS_CMD_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"\brm\s+-rf\s+[/\\](\s|$)"),
    re.compile(r"\bdel\s+/[sqf]+", re.IGNORECASE),
    re.compile(r"\bRemove-Item\b.*-Recurse.*-Force\s+[A-Za-z]:\\", re.IGNORECASE),
    re.compile(r"\bmkfs\b"),
    re.compile(r"\bformat\s+[A-Za-z]:"),
    re.compile(r":\(\)\s*\{\s*:\|\:&\s*\};\s*:"),
    re.compile(r"\bshutdown\b|\breboot\b"),
    re.compile(r"(?i)(curl|wget|irm)\b.*\|\s*(sh|bash|pwsh|powershell|iex)\b"),
]


class SecurityError(PermissionError):
    """Raised when a path or command violates security boundaries."""


def resolve_workspace_path(workspace: Path, target: str) -> Path:
    """Resolve target path and ensure it stays within workspace (including symlinks)."""
    ws_resolved = workspace.resolve()
    raw = Path(target)
    candidate = raw if raw.is_absolute() else (ws_resolved / raw)
    resolved = candidate.resolve()

    try:
        resolved.relative_to(ws_resolved)
    except ValueError as exc:
        raise SecurityError(
            f"Path '{target}' resolves outside workspace '{ws_resolved}'."
        ) from exc

    # Check intermediate symlinks don't escape workspace
    if candidate.is_symlink():
        link_target = candidate.resolve()
        try:
            link_target.relative_to(ws_resolved)
        except ValueError as exc:
            raise SecurityError(
                f"Symlink '{target}' points outside workspace '{ws_resolved}'."
            ) from exc

    return resolved


def redact_secrets(text: str) -> str:
    """Redact common API keys and secrets from text."""
    result = text
    for pat in _SECRET_PATTERNS:
        if pat.groups == 2:
            result = pat.sub(r"\1=[REDACTED]", result)
        else:
            result = pat.sub("[REDACTED]", result)
    return result


def redact_structure(value: Any) -> Any:
    """Redact nested credential fields without corrupting JSON string escaping."""
    if isinstance(value, dict):
        sensitive = {"api_key", "apikey", "access_token", "refresh_token", "auth_token",
                     "password", "secret", "client_secret", "authorization"}
        return {key: "[REDACTED]" if str(key).lower() in sensitive else redact_structure(item)
                for key, item in value.items()}
    if isinstance(value, list):
        return [redact_structure(item) for item in value]
    return redact_secrets(value) if isinstance(value, str) else value


def validate_command(command: str) -> tuple[bool, str]:
    """Check if a shell command is safe to propose for execution."""
    for pat in _DANGEROUS_CMD_PATTERNS:
        if pat.search(command):
            return False, f"Blocked dangerous command pattern: {pat.pattern}"
    return True, ""
