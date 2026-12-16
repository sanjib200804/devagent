"""Optional OS keyring integration for storing and retrieving API keys."""

from __future__ import annotations

import os

SERVICE_NAME = "devagent-cli"


def get_secret(key_name: str) -> str | None:
    """Retrieve a secret from OS keyring if available, falling back to environment variables."""
    try:
        import keyring  # type: ignore[import-not-found]

        val = keyring.get_password(SERVICE_NAME, key_name)
        if val:
            return str(val)
    except Exception:
        pass
    return os.environ.get(key_name)


def set_secret(key_name: str, value: str) -> bool:
    """Store a secret in the OS keyring. Returns True if stored, False if unavailable."""
    try:
        import keyring  # type: ignore[import-not-found]

        keyring.set_password(SERVICE_NAME, key_name, value)
        return True
    except Exception:
        return False
