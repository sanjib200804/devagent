"""Intelligent context management: budgeting, deduplication, compaction, and retrieval."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from devagent.providers.types import Message, Role


@dataclass
class TaskState:
    """Persistent task progress preserved across context compaction."""

    goal: str = ""
    steps: list[str] = field(default_factory=list)
    modified_files: list[str] = field(default_factory=list)

    def record_modified(self, path: str) -> None:
        if path not in self.modified_files:
            self.modified_files.append(path)

    def summary(self) -> str:
        if not self.goal and not self.modified_files:
            return ""
        parts = []
        if self.goal:
            parts.append(f"Goal: {self.goal}")
        if self.modified_files:
            parts.append(f"Modified files: {', '.join(self.modified_files)}")
        return "\n".join(parts)


def discover_project_instructions(workspace: Path) -> str:
    """Discover and load AGENTS.md, CLAUDE.md, GEMINI.md from workspace."""
    sections: list[str] = []
    for fname in ("AGENTS.md", "CLAUDE.md", "GEMINI.md"):
        fp = workspace / fname
        if fp.is_file():
            content = fp.read_text(encoding="utf-8", errors="replace")[:4000]
            sections.append(f"## Project Instructions ({fname})\n{content}")
    return "\n\n".join(sections)


def estimate_tokens(text: str) -> int:
    """Fast heuristic token estimator (~4 chars per token)."""
    return max(1, len(text) // 4) if text else 0


def retrieve_relevant_files(workspace: Path, query: str, limit: int = 5) -> list[str]:
    """Rank workspace files by keyword overlap with the query."""
    tokens = {t.lower() for t in query.replace("/", " ").replace("_", " ").split() if len(t) > 2}
    if not tokens:
        return []
    scored: list[tuple[int, str]] = []
    ws = workspace.resolve()
    for dirpath, dirnames, filenames in os.walk(ws):
        dirnames[:] = [
            d for d in dirnames if d not in {".git", ".venv", "node_modules", "__pycache__"}
        ]
        for fname in filenames:
            rel = str((Path(dirpath) / fname).relative_to(ws))
            rel_lower = rel.lower()
            score = sum(1 for t in tokens if t in rel_lower)
            if score > 0:
                scored.append((score, rel))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [rel for _, rel in scored[:limit]]


class ContextManager:
    """Manages conversation history within a model-specific token budget."""

    def __init__(self, max_context_tokens: int = 100_000, max_tool_output_chars: int = 12_000) -> None:
        self.max_context_tokens = max_context_tokens
        self.max_tool_output_chars = max_tool_output_chars
        self.truncated_outputs: dict[str, str] = {}
        self.inspected_files: dict[str, str] = {}

    def total_tokens(self, messages: list[Message]) -> int:
        return sum(estimate_tokens(m.content or "") for m in messages)

    def record_inspected_file(self, path: str, content: str) -> None:
        self.inspected_files[path] = content

    def truncate_tool_output(self, tool_call_id: str, output: str) -> str:
        """Truncate oversized tool output while preserving full text for retrieval."""
        if len(output) <= self.max_tool_output_chars:
            return output
        self.truncated_outputs[tool_call_id] = output
        lines = output.splitlines()
        head = output[: self.max_tool_output_chars // 2]
        tail = output[-(self.max_tool_output_chars // 4) :]
        return (
            f"[Tool output summarized: {len(lines)} lines, {len(output)} chars; "
            f"full_id={tool_call_id}]\n"
            f"{head}\n\n... [truncated {len(output) - len(head) - len(tail)} chars] ...\n\n{tail}"
        )

    def deduplicate_tool_outputs(self, messages: list[Message]) -> list[Message]:
        """Replace older duplicate read_file outputs with compact references."""
        seen_reads: set[str] = set()
        out: list[Message] = []
        for msg in reversed(messages):
            if msg.role == Role.TOOL and msg.name == "read_file" and msg.content:
                header = msg.content.splitlines()[0]
                if header in seen_reads:
                    out.append(
                        msg.model_copy(
                            update={
                                "content": f"[Deduped earlier read_file: {header}; latest content preserved below]"
                            }
                        )
                    )
                    continue
                seen_reads.add(header)
            out.append(msg)
        out.reverse()
        return out

    def compact_messages(self, messages: list[Message], keep_recent: int = 10) -> list[Message]:
        """Deduplicate and compact older messages while preserving decisions and recent context."""
        messages = self.deduplicate_tool_outputs(messages)
        if self.total_tokens(messages) <= int(self.max_context_tokens * 0.80) or len(messages) <= keep_recent + 1:
            return messages

        system_msgs = [m for m in messages if m.role == Role.SYSTEM][:1]
        non_system = [m for m in messages if m.role != Role.SYSTEM]
        if len(non_system) <= keep_recent:
            return messages

        older = non_system[:-keep_recent]
        recent = non_system[-keep_recent:]
        preserved: list[str] = []
        for m in older:
            if not m.content:
                continue
            if m.role == Role.USER or "PLAN" in m.content or "DECISION" in m.content:
                preserved.append(f"- [KEEP {m.role.value}]: {m.content[:200].replace(chr(10), ' ')}")
            else:
                preserved.append(f"- {m.role.value}: {m.content[:100].replace(chr(10), ' ')}")

        summary_msg = Message(
            role=Role.SYSTEM,
            content="[Compacted Earlier Conversation]\n" + "\n".join(preserved[:25]),
        )
        return [*system_msgs, summary_msg, *recent]
