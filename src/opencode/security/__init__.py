"""Security and permission exports."""

from opencode.security.boundaries import (
    SecurityError,
    redact_secrets,
    resolve_workspace_path,
    validate_command,
)
from opencode.security.permissions import PermissionCategory, PermissionManager

__all__ = [
    "PermissionCategory",
    "PermissionManager",
    "SecurityError",
    "redact_secrets",
    "resolve_workspace_path",
    "validate_command",
]
