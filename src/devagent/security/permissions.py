"""Permission categories and interactive/policy-based approval manager."""

from __future__ import annotations

import fnmatch
from collections.abc import Awaitable, Callable
from enum import StrEnum


class PermissionCategory(StrEnum):
    READ = "read"
    WRITE = "write"
    EXECUTION = "execution"
    EXTERNAL = "external"


ApprovalCallback = Callable[[PermissionCategory, str, str], Awaitable[bool | str]]


def _match_rule(rule: str, tool_name: str, summary: str) -> bool:
    """Match a rule like 'tool_name' or 'tool_name(pattern)' against tool_name and target summary."""
    if "(" in rule and rule.endswith(")"):
        r_tool, pattern = rule[:-1].split("(", 1)
        if r_tool != tool_name:
            return False
        # Match against the target value directly via glob pattern
        if fnmatch.fnmatch(summary, pattern):
            return True
        # Also allow matching the extracted value if caller passed "tool_name(arg)"
        if summary.startswith(f"{tool_name}(") and summary.endswith(")"):
            inner = summary[len(tool_name) + 1 : -1]
            return fnmatch.fnmatch(inner, pattern)
        return False
    return rule == tool_name


class PermissionManager:
    """Manages tool execution permissions across READ, WRITE, EXECUTION, EXTERNAL and granular rules."""

    def __init__(
        self,
        auto_approve_read: bool = True,
        auto_approve_all: bool = False,
        approval_callback: ApprovalCallback | None = None,
        allow_rules: list[str] | None = None,
        deny_rules: list[str] | None = None,
        ask_rules: list[str] | None = None,
        sandbox_mode: str = "workspace-write",
    ) -> None:
        if sandbox_mode == "danger-full-access":
            auto_approve_all = True
        self.sandbox_mode = sandbox_mode
        self.auto_approve: dict[PermissionCategory, bool] = {
            PermissionCategory.READ: auto_approve_read or auto_approve_all,
            PermissionCategory.WRITE: auto_approve_all,
            PermissionCategory.EXECUTION: auto_approve_all,
            PermissionCategory.EXTERNAL: auto_approve_all,
        }
        self._callback = approval_callback
        self._denied_tools: set[str] = set()
        self.allow_rules: list[str] = list(allow_rules or [])
        self.deny_rules: list[str] = list(deny_rules or [])
        self.ask_rules: list[str] = list(ask_rules or [])

    def grant_category(self, category: PermissionCategory) -> None:
        self.auto_approve[category] = True

    def revoke_category(self, category: PermissionCategory) -> None:
        self.auto_approve[category] = False

    async def check(self, category: PermissionCategory, tool_name: str, summary: str) -> bool:
        """Return True if the operation is permitted, prompting if needed."""
        if tool_name in self._denied_tools:
            return False
        if any(_match_rule(r, tool_name, summary) for r in self.deny_rules):
            return False
        if (
            self.sandbox_mode == "read-only"
            and category in (PermissionCategory.WRITE, PermissionCategory.EXECUTION)
        ):
            return False
        force_ask = any(_match_rule(r, tool_name, summary) for r in self.ask_rules)
        if not force_ask:
            if any(_match_rule(r, tool_name, summary) for r in self.allow_rules):
                return True
            if self.auto_approve.get(category, False):
                return True
        if self._callback is not None:
            decision = await self._callback(category, tool_name, summary)
            if decision == "always":
                self.grant_category(category)
                return True
            return bool(decision)
        return False
