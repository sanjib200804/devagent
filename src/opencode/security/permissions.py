"""Permission categories and interactive/policy-based approval manager."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from enum import StrEnum


class PermissionCategory(StrEnum):
    READ = "read"
    WRITE = "write"
    EXECUTION = "execution"
    EXTERNAL = "external"


ApprovalCallback = Callable[[PermissionCategory, str, str], Awaitable[bool | str]]


class PermissionManager:
    """Manages tool execution permissions across READ, WRITE, EXECUTION, EXTERNAL."""

    def __init__(
        self,
        auto_approve_read: bool = True,
        auto_approve_all: bool = False,
        approval_callback: ApprovalCallback | None = None,
    ) -> None:
        self.auto_approve: dict[PermissionCategory, bool] = {
            PermissionCategory.READ: auto_approve_read or auto_approve_all,
            PermissionCategory.WRITE: auto_approve_all,
            PermissionCategory.EXECUTION: auto_approve_all,
            PermissionCategory.EXTERNAL: auto_approve_all,
        }
        self._callback = approval_callback
        self._denied_tools: set[str] = set()

    def grant_category(self, category: PermissionCategory) -> None:
        self.auto_approve[category] = True

    def revoke_category(self, category: PermissionCategory) -> None:
        self.auto_approve[category] = False

    async def check(self, category: PermissionCategory, tool_name: str, summary: str) -> bool:
        """Return True if the operation is permitted, prompting if needed."""
        if tool_name in self._denied_tools:
            return False
        if self.auto_approve.get(category, False):
            return True
        if self._callback is not None:
            decision = await self._callback(category, tool_name, summary)
            if decision == "always":
                self.grant_category(category)
                return True
            return bool(decision)
        return False
