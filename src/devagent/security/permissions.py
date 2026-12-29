"""Permission categories and interactive/policy-based approval manager."""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Awaitable, Callable
from enum import StrEnum


class PermissionCategory(StrEnum):
    READ = "read"
    WRITE = "write"
    EXECUTION = "execution"
    EXTERNAL = "external"


ApprovalCallback = Callable[[PermissionCategory, str, str], Awaitable[bool | str]]

_CHAIN_METACHARS = re.compile(r"[;&|><`\n]|\$\(")

DEFAULT_SAFE_READ_COMMANDS: tuple[str, ...] = (
    "node -v",
    "node --version",
    "npm -v",
    "npm --version",
    "npx --version",
    "pnpm -v",
    "pnpm --version",
    "yarn -v",
    "yarn --version",
    "python --version",
    "python -V",
    "python3 --version",
    "python3 -V",
    "pip --version",
    "git --version",
    "git status",
    "git status --short",
    "git status --porcelain",
    "git diff",
    "git diff --stat",
    "git diff --name-only",
    "git diff --cached --stat",
    "git log",
    "git log --oneline",
    "git branch",
    "git branch --show-current",
    "git rev-parse --show-toplevel",
    "git rev-parse --is-inside-work-tree",
)


def is_safe_read_command(command: str) -> bool:
    """Return True if a single unchained command matches strictly read-only defaults."""
    cleaned = command.strip()
    if not cleaned or _CHAIN_METACHARS.search(cleaned):
        return False
    return any(fnmatch.fnmatch(cleaned, pat) for pat in DEFAULT_SAFE_READ_COMMANDS)


def suggest_allow_rule(tool_name: str, summary: str) -> str | None:
    """Build a concise prefix allow rule like 'execute_command(npm *)' for a tool call."""
    if tool_name == "execute_command":
        cleaned = summary.strip()
        if not cleaned or _CHAIN_METACHARS.search(cleaned):
            return None
        parts = cleaned.split()
        if not parts:
            return None
        if len(parts) >= 2 and parts[0].lower() in {"git", "npm", "npx", "pnpm", "yarn", "pip", "cargo", "go"}:
            return f"execute_command({parts[0]} {parts[1]}*)"
        return f"execute_command({parts[0]}*)"
    return f"{tool_name}(*)"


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
        auto_approve_safe_commands: bool = True,
    ) -> None:
        if sandbox_mode == "danger-full-access":
            auto_approve_all = True
        self.sandbox_mode = sandbox_mode
        self.auto_approve_safe_commands = auto_approve_safe_commands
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

    def add_allow_rule(self, rule: str) -> None:
        if rule and rule not in self.allow_rules:
            self.allow_rules.append(rule)

    async def check_with_reason(
        self, category: PermissionCategory, tool_name: str, summary: str,
        aliases: list[str] | None = None,
    ) -> tuple[bool, str]:
        """Return (allowed, denial_reason). Supports prefix allow rules and denial comments."""
        if tool_name in self._denied_tools:
            return False, f"Tool '{tool_name}' is denied for this session."
        targets = [summary, *(aliases or [])]
        if any(_match_rule(r, tool_name, value) for r in self.deny_rules for value in targets):
            return False, "Blocked by deny_rules policy."
        if (
            self.sandbox_mode == "read-only"
            and category in (PermissionCategory.WRITE, PermissionCategory.EXECUTION, PermissionCategory.EXTERNAL)
        ):
            return False, "Blocked by read-only sandbox mode."
        force_ask = any(_match_rule(r, tool_name, value) for r in self.ask_rules for value in targets)
        if not force_ask:
            if any(_match_rule(r, tool_name, value) for r in self.allow_rules for value in targets):
                return True, ""
            if (
                self.auto_approve_safe_commands
                and tool_name == "execute_command"
                and is_safe_read_command(summary)
            ):
                return True, ""
            if self.auto_approve.get(category, False):
                return True, ""
        if self._callback is not None:
            decision = await self._callback(category, tool_name, summary)
            if decision == "always":
                self.grant_category(category)
                return True, ""
            if isinstance(decision, str) and decision.startswith("allow_rule:"):
                rule = decision.split(":", 1)[1].strip()
                if rule:
                    self.add_allow_rule(rule)
                return True, ""
            if isinstance(decision, str) and decision.startswith("deny:"):
                note = decision.split(":", 1)[1].strip()
                return False, note or "Denied by user."
            return (bool(decision), "" if decision else "Denied by user.")
        return False, "Permission required and no approval callback configured."

    async def check(self, category: PermissionCategory, tool_name: str, summary: str) -> bool:
        """Return True if the operation is permitted, prompting if needed."""
        allowed, _ = await self.check_with_reason(category, tool_name, summary)
        return allowed
