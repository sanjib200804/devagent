"""Intelligent context management: budgeting, deduplication, compaction, and retrieval."""

from __future__ import annotations

import ast
import hashlib
import json
import logging
import os
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from devagent.providers.types import Message, Role

_logger = logging.getLogger(__name__)

_INDEX_EXTENSIONS = frozenset(
    {
        ".py",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".go",
        ".rs",
        ".md",
        ".yaml",
        ".yml",
        ".json",
        ".toml",
        ".sql",
        ".sh",
        ".html",
        ".css",
    }
)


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


def search_code_fts(workspace: Path, query: str, limit: int = 5) -> list[str]:
    """Rank workspace files by BM25 using the persistent incremental SQLite FTS5 index."""
    try:
        index = IncrementalCodeIndex(workspace)
        index.refresh()
        return index.search(query, limit=limit)
    except (sqlite3.OperationalError, OSError):
        return retrieve_relevant_files(workspace, query, limit=limit)


class ContextManager:
    """Manages conversation history within a model-specific token budget."""

    def __init__(self, max_context_tokens: int = 100_000, max_tool_output_chars: int = 12_000) -> None:
        self.max_context_tokens = max_context_tokens
        self.max_tool_output_chars = max_tool_output_chars
        self.truncated_outputs: dict[str, str] = {}
        self.inspected_files: dict[str, str] = {}

    def total_tokens(self, messages: list[Message], tool_schema_tokens: int = 0) -> int:
        total = tool_schema_tokens
        for m in messages:
            total += 4  # per-message framing overhead
            if m.content:
                total += estimate_tokens(m.content)
            if m.name:
                total += estimate_tokens(m.name)
            if m.tool_call_id:
                total += estimate_tokens(m.tool_call_id)
            if m.tool_calls:
                for tc in m.tool_calls:
                    total += estimate_tokens(tc.name)
                    total += estimate_tokens(json.dumps(tc.arguments))
        return total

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
        call_keys: dict[str, str] = {}
        for msg in messages:
            if msg.role == Role.ASSISTANT and msg.tool_calls:
                for tc in msg.tool_calls:
                    if tc.name == "read_file":
                        sig = json.dumps(tc.arguments, sort_keys=True)
                        call_keys[tc.id] = f"call:{sig}"

        seen_reads: set[str] = set()
        out: list[Message] = []
        for msg in reversed(messages):
            if msg.role == Role.TOOL and msg.name == "read_file" and msg.content:
                header = msg.content.splitlines()[0]
                if msg.tool_call_id and msg.tool_call_id in call_keys:
                    dedup_key = call_keys[msg.tool_call_id]
                else:
                    digest = hashlib.sha256(
                        msg.content.encode("utf-8", errors="ignore")
                    ).hexdigest()
                    dedup_key = f"hash:{digest}"
                if dedup_key in seen_reads:
                    out.append(
                        msg.model_copy(
                            update={
                                "content": f"[Deduped earlier read_file: {header}; latest content preserved below]"
                            }
                        )
                    )
                    continue
                seen_reads.add(dedup_key)
            out.append(msg)
        out.reverse()
        return out

    def compact_messages(self, messages: list[Message], keep_recent: int = 10) -> list[Message]:
        """Deduplicate and compact older messages while preserving tool-call pairs and decisions."""
        messages = self.deduplicate_tool_outputs(messages)
        budget = int(self.max_context_tokens * 0.80)
        if self.total_tokens(messages) <= budget:
            return messages

        system_msgs = [m for m in messages if m.role == Role.SYSTEM][:1]
        non_system = [m for m in messages if m.role != Role.SYSTEM]

        # Truncate oversized individual non-system messages when over budget
        max_single_chars = max(200, (budget * 4) // 2)
        trimmed_non_system: list[Message] = []
        for m in non_system:
            if m.content and len(m.content) > max_single_chars:
                trimmed_non_system.append(
                    m.model_copy(
                        update={
                            "content": m.content[:max_single_chars]
                            + f"\n... [truncated {len(m.content) - max_single_chars} chars]"
                        }
                    )
                )
            else:
                trimmed_non_system.append(m)
        non_system = trimmed_non_system

        effective_keep = min(keep_recent, max(2, len(non_system) // 2))
        if len(non_system) <= effective_keep:
            return [*system_msgs, *non_system]

        split_idx = len(non_system) - effective_keep
        # Never split between an assistant tool_call message and its tool responses
        while split_idx > 0 and non_system[split_idx].role == Role.TOOL:
            split_idx -= 1

        older = non_system[:split_idx]
        recent = non_system[split_idx:]
        # Drop any truly orphaned leading tool messages
        while recent and recent[0].role == Role.TOOL:
            recent = recent[1:]

        if not older:
            return [*system_msgs, *recent]

        preserved: list[str] = []
        for m in older:
            if not m.content:
                continue
            if m.role == Role.USER or "PLAN" in m.content or "DECISION" in m.content:
                preserved.append(f"- [KEEP {m.role.value}]: {m.content[:200].replace(chr(10), ' ')}")
            else:
                preserved.append(f"- {m.role.value}: {m.content[:100].replace(chr(10), ' ')}")

        summary_block = "[Compacted Earlier Conversation]\n" + "\n".join(preserved[:25])
        summary_msg = Message(role=Role.USER, content=summary_block)
        # Keep the leading system message immutable so provider prompt caching stays warm
        if system_msgs:
            return [system_msgs[0], summary_msg, *recent]
        return [summary_msg, *recent]

    async def compact_messages_async(
        self,
        messages: list[Message],
        provider: object | None = None,
        keep_recent: int = 10,
    ) -> list[Message]:
        """Compact older messages using an LLM summarizer when available, falling back to heuristic."""
        compacted = self.compact_messages(messages, keep_recent=keep_recent)
        if provider is None or not hasattr(provider, "complete"):
            return compacted
        if len(compacted) == len(messages):
            return compacted
        marker = "[Compacted Earlier Conversation]"
        for idx, m in enumerate(compacted):
            if m.content and m.content.startswith(marker):
                try:
                    resp = await provider.complete(
                        [
                            Message(
                                role=Role.SYSTEM,
                                content="Summarize the following conversation history concisely, preserving all decisions, file paths, and requirements.",
                            ),
                            Message(role=Role.USER, content=m.content),
                        ]
                    )
                    if resp.content:
                        updated = f"{marker}\n{resp.content.strip()}"
                        compacted[idx] = m.model_copy(update={"content": updated})
                except Exception as exc:
                    _logger.warning("LLM compaction failed, keeping heuristic summary: %s", exc)
                break
        return compacted


def _chunk_file(
    rel_path: str,
    text: str,
    chunk_lines: int = 120,
    overlap_lines: int = 20,
) -> list[tuple[int, int, str]]:
    """Split a file into AST symbol chunks (Python) or overlapping line chunks."""
    lines = text.splitlines()
    if not lines:
        return []
    if len(lines) <= chunk_lines and rel_path.endswith(".py"):
        return [(1, len(lines), text)]

    if rel_path.endswith(".py"):
        try:
            tree = ast.parse(text)
            symbol_chunks: list[tuple[int, int, str]] = []
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    start = node.lineno
                    end = node.end_lineno or start
                    snippet = "\n".join(lines[start - 1 : end])
                    symbol_chunks.append((start, end, snippet))
            if symbol_chunks:
                # Include module header/imports before first symbol
                first_start = symbol_chunks[0][0]
                if first_start > 1:
                    preamble = "\n".join(lines[: first_start - 1]).strip()
                    if preamble:
                        symbol_chunks.insert(0, (1, first_start - 1, preamble))
                return symbol_chunks
        except SyntaxError:
            pass

    step = max(1, chunk_lines - overlap_lines)
    chunks: list[tuple[int, int, str]] = []
    for idx in range(0, len(lines), step):
        start = idx + 1
        end = min(len(lines), idx + chunk_lines)
        chunks.append((start, end, "\n".join(lines[idx:end])))
        if end == len(lines):
            break
    return chunks


class IncrementalCodeIndex:
    """Persistent SQLite FTS5 index (.devagent/index.db) with AST & overlapping line chunking."""

    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace.resolve()
        self.db_path = self.workspace / ".devagent" / "index.db"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        conn = sqlite3.connect(self.db_path, timeout=5.0)
        try:
            with conn:
                conn.execute("PRAGMA journal_mode = WAL")
                conn.execute("PRAGMA busy_timeout = 5000")
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS file_meta (path TEXT PRIMARY KEY, mtime_ns INTEGER NOT NULL)"
                )
                cols = {r[1] for r in conn.execute("PRAGMA table_info(code_fts)").fetchall()}
                if cols and "start_line" not in cols:
                    # Migrate legacy unchunked schema cleanly
                    conn.execute("DROP TABLE code_fts")
                    conn.execute("DELETE FROM file_meta")
                conn.execute(
                    "CREATE VIRTUAL TABLE IF NOT EXISTS code_fts USING fts5(path, start_line UNINDEXED, end_line UNINDEXED, content)"
                )
        finally:
            conn.close()

    def refresh(self) -> int:
        """Incrementally update changed files and prune deleted files; returns count of updated files."""
        conn = sqlite3.connect(self.db_path, timeout=5.0)
        updated = 0
        seen: set[str] = set()
        try:
            conn.execute("PRAGMA busy_timeout = 5000")
            existing = dict(conn.execute("SELECT path, mtime_ns FROM file_meta").fetchall())
            with conn:
                for dirpath, dirnames, filenames in os.walk(self.workspace):
                    dirnames[:] = [
                        d
                        for d in dirnames
                        if d not in {".git", ".venv", "node_modules", "__pycache__", ".devagent"}
                    ]
                    for fname in filenames:
                        fp = Path(dirpath) / fname
                        if fp.suffix not in _INDEX_EXTENSIONS:
                            continue
                        rel = str(fp.relative_to(self.workspace))
                        seen.add(rel)
                        try:
                            mtime = fp.stat().st_mtime_ns
                        except OSError:
                            continue
                        if existing.get(rel) == mtime:
                            continue
                        text = fp.read_text(encoding="utf-8", errors="ignore")
                        chunks = _chunk_file(rel, text)
                        conn.execute("DELETE FROM code_fts WHERE path = ?", (rel,))
                        if chunks:
                            conn.executemany(
                                "INSERT INTO code_fts (path, start_line, end_line, content) VALUES (?, ?, ?, ?)",
                                [(rel, s, e, c) for s, e, c in chunks],
                            )
                        conn.execute(
                            "INSERT OR REPLACE INTO file_meta (path, mtime_ns) VALUES (?, ?)",
                            (rel, mtime),
                        )
                        updated += 1
                stale = set(existing.keys()) - seen
                for rel in stale:
                    conn.execute("DELETE FROM code_fts WHERE path = ?", (rel,))
                    conn.execute("DELETE FROM file_meta WHERE path = ?", (rel,))
        finally:
            conn.close()
        return updated

    def search_chunks(self, query: str, limit: int = 5) -> list[tuple[str, int, int, str]]:
        """Search indexed chunks by BM25 and return (path, start_line, end_line, snippet)."""
        safe_q = " OR ".join(t for t in query.split() if t.replace("_", "").isalnum())
        if not safe_q:
            return []
        conn = sqlite3.connect(self.db_path, timeout=5.0)
        try:
            conn.execute("PRAGMA busy_timeout = 5000")
            cur = conn.execute(
                "SELECT path, start_line, end_line, content FROM code_fts "
                "WHERE code_fts MATCH ? ORDER BY bm25(code_fts) LIMIT ?",
                (safe_q, limit),
            )
            return [(r[0], int(r[1]), int(r[2]), str(r[3])) for r in cur.fetchall()]
        finally:
            conn.close()

    def search(self, query: str, limit: int = 5) -> list[str]:
        """Search the persistent FTS5 index by BM25 and return unique ranked file paths."""
        hits = self.search_chunks(query, limit=limit * 3)
        unique: list[str] = []
        seen: set[str] = set()
        for path, _, _, _ in hits:
            if path not in seen:
                seen.add(path)
                unique.append(path)
            if len(unique) >= limit:
                break
        return unique
