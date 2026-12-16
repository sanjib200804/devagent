"""Intelligent context management: instruction discovery, truncation, and compaction."""

from __future__ import annotations

from pathlib import Path

from opencode.providers.types import Message, Role


def discover_project_instructions(workspace: Path) -> str:
    """Discover and load AGENTS.md, CLAUDE.md, GEMINI.md, or README.md from workspace."""
    sections: list[str] = []
    for fname in ("AGENTS.md", "CLAUDE.md", "GEMINI.md"):
        fp = workspace / fname
        if fp.is_file():
            content = fp.read_text(encoding="utf-8", errors="replace")[:4000]
            sections.append(f"## Project Instructions ({fname})\n{content}")
    return "\n\n".join(sections)


def estimate_tokens(text: str) -> int:
    """Fast heuristic token estimator (~4 chars per token)."""
    return max(1, len(text) // 4)


class ContextManager:
    """Manages conversation history within a token budget."""

    def __init__(self, max_context_tokens: int = 100_000, max_tool_output_chars: int = 12_000) -> None:
        self.max_context_tokens = max_context_tokens
        self.max_tool_output_chars = max_tool_output_chars
        self.truncated_outputs: dict[str, str] = {}

    def truncate_tool_output(self, tool_call_id: str, output: str) -> str:
        """Truncate oversized tool output while preserving full text for retrieval."""
        if len(output) <= self.max_tool_output_chars:
            return output
        self.truncated_outputs[tool_call_id] = output
        head = output[: self.max_tool_output_chars // 2]
        tail = output[-(self.max_tool_output_chars // 4) :]
        return (
            f"{head}\n\n... [truncated {len(output) - len(head) - len(tail)} chars; "
            f"full output id={tool_call_id}] ...\n\n{tail}"
        )

    def compact_messages(self, messages: list[Message], keep_recent: int = 10) -> list[Message]:
        """Compact older messages into a summary if token budget is exceeded."""
        total = sum(estimate_tokens(m.content or "") for m in messages)
        if total <= int(self.max_context_tokens * 0.85) or len(messages) <= keep_recent + 1:
            return messages

        system_msgs = [m for m in messages if m.role == Role.SYSTEM][:1]
        non_system = [m for m in messages if m.role != Role.SYSTEM]
        if len(non_system) <= keep_recent:
            return messages

        older = non_system[:-keep_recent]
        recent = non_system[-keep_recent:]
        summary_lines = [
            f"- {m.role.value}: {(m.content or '')[:150].replace(chr(10), ' ')}"
            for m in older
            if m.content
        ]
        summary_msg = Message(
            role=Role.SYSTEM,
            content="[Compacted Earlier Conversation]\n" + "\n".join(summary_lines[:20]),
        )
        return [*system_msgs, summary_msg, *recent]
