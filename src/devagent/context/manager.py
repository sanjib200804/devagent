"""Intelligent context management: budgeting, deduplication, compaction, and retrieval."""

from __future__ import annotations

import ast
import hashlib
import json
import logging
import os
import sqlite3
from contextlib import closing, nullcontext
from dataclasses import dataclass, field
from pathlib import Path

from devagent.providers.types import Message, Role, TokenUsage
from devagent.security.boundaries import resolve_workspace_path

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
    verification: str = ""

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
        if self.steps:
            parts.append("Checklist: " + "; ".join(self.steps))
        if self.verification:
            parts.append("Verification: " + self.verification)
        return "\n".join(parts)


def discover_project_instructions(workspace: Path) -> str:
    """Discover and load AGENTS.md, CLAUDE.md, GEMINI.md from workspace."""
    sections: list[str] = []
    for fname in ("AGENTS.md", "CLAUDE.md", "GEMINI.md"):
        fp = workspace / fname
        if fp.is_file():
            content = fp.read_text(encoding="utf-8", errors="replace")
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
        self.task_state = TaskState()
        self.compaction_usage = TokenUsage()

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
        retained = output
        if len(retained) > 1_999_900:
            retained = retained[:999_900] + "\n[Output exceeds retention limit; middle omitted]\n" + retained[-999_900:]
        self.truncated_outputs[tool_call_id] = retained
        while sum(len(value) for value in self.truncated_outputs.values()) > 2_000_000 and len(self.truncated_outputs) > 1:
            self.truncated_outputs.pop(next(iter(self.truncated_outputs)))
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

    def compact_messages(
        self, messages: list[Message], keep_recent: int = 10,
        tool_schema_tokens: int = 0, reserve_tokens: int = 0,
    ) -> list[Message]:
        """Fit complete tool-call groups into the budget; preserve requirements explicitly."""
        messages = self.deduplicate_tool_outputs(messages)
        budget = int(self.max_context_tokens * 0.80) - tool_schema_tokens - reserve_tokens
        if self.total_tokens(messages) <= budget:
            return messages
        system = [m for m in messages if m.role == Role.SYSTEM][:1]
        others = [m for m in messages if m.role != Role.SYSTEM]
        # User requirements are never silently reduced to their first few characters.
        requirements = list(dict.fromkeys(
            m.content for m in others if m.role == Role.USER and m.content
            and not m.content.startswith("[Compacted Earlier Conversation]")
        ))
        earlier = [m.content for m in others if m.role == Role.USER and m.content
                   and m.content.startswith("[Compacted Earlier Conversation]")]
        notes = [m.content for m in others if m.role == Role.ASSISTANT and m.content
                 and ("DECISION" in m.content or "PLAN" in m.content)]
        previous: dict = {}
        if earlier:
            raw = earlier[-1].removeprefix("[Compacted Earlier Conversation]\n")
            try:
                previous = json.loads(raw)
                if not isinstance(previous, dict):
                    previous = {}
            except (ValueError, TypeError):
                requirements.insert(0, raw)
        requirements = list(dict.fromkeys([*previous.get("requirements", []), *requirements]))
        notes = list(dict.fromkeys([*previous.get("decisions", []), *notes]))[-3:]
        summary = "[Compacted Earlier Conversation]\n" + json.dumps({
            "requirements": requirements, "decisions": notes,
            "task_state": self.task_state.summary(),
        }, ensure_ascii=False)
        summary_msg = Message(role=Role.USER, content=summary.strip())
        base = [*system, summary_msg]
        if self.total_tokens(base) > budget:
            raise ValueError("Required instructions and task state exceed the context budget. Start a new session or use a larger context model.")
        groups: list[list[Message]] = []
        for message in others:
            if message.role == Role.TOOL:
                if groups and groups[-1][0].role == Role.ASSISTANT and groups[-1][0].tool_calls:
                    groups[-1].append(message)
            elif message.role != Role.USER:
                groups.append([message])
        recent: list[Message] = []
        for group in reversed(groups[-keep_recent:]):
            if self.total_tokens([*base, *group, *recent]) > budget:
                break
            recent = [*group, *recent]
        return [*base, *recent]

    async def compact_messages_async(
        self,
        messages: list[Message],
        provider: object | None = None,
        keep_recent: int = 10,
        tool_schema_tokens: int = 0,
        reserve_tokens: int = 0,
    ) -> list[Message]:
        """Compact older messages using an LLM summarizer when available, falling back to heuristic."""
        self.compaction_usage = TokenUsage()
        compacted = self.compact_messages(messages, keep_recent=keep_recent,
                                          tool_schema_tokens=tool_schema_tokens, reserve_tokens=reserve_tokens)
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
                            Message(role=Role.USER, content=json.dumps([item.model_dump(mode="json") for item in messages])),
                        ]
                    )
                    self.compaction_usage = resp.usage
                    if resp.content:
                        # Keep deterministic requirements even if the summarizer misses one.
                        payload = json.loads(m.content.split("\n", 1)[1])
                        payload["model_notes"] = resp.content.strip()
                        updated = marker + "\n" + json.dumps(payload, ensure_ascii=False)
                        candidate = [*compacted[:idx], m.model_copy(update={"content": updated}), *compacted[idx + 1:]]
                        budget = int(self.max_context_tokens * 0.80) - tool_schema_tokens - reserve_tokens
                        if self.total_tokens(candidate) <= budget:
                            compacted = candidate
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
    """SQLite FTS5 index with AST and overlapping line chunking."""

    def __init__(self, workspace: Path, *, connection: sqlite3.Connection | None = None) -> None:
        self.workspace = workspace.resolve()
        self.connection = connection
        if connection is None:
            self.db_path = resolve_workspace_path(self.workspace, ".devagent/index.db")
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> closing[sqlite3.Connection] | nullcontext[sqlite3.Connection]:
        if self.connection is not None:
            return nullcontext(self.connection)
        return closing(sqlite3.connect(self.db_path, timeout=5.0))

    def _init_db(self) -> None:
        with self._connect() as conn, conn:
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

    def refresh(self) -> int:
        """Incrementally update changed files and prune deleted files; returns count of updated files."""
        updated = 0
        seen: set[str] = set()
        with self._connect() as conn:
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
                            fp.resolve().relative_to(self.workspace)
                            stat = fp.stat()
                            if fp.is_symlink() or stat.st_size > 2_000_000:
                                continue
                            mtime = stat.st_mtime_ns
                        except (OSError, ValueError):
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
        return updated

    def search_chunks(self, query: str, limit: int = 5) -> list[tuple[str, int, int, str]]:
        """Search indexed chunks by BM25 and return (path, start_line, end_line, snippet)."""
        safe_q = " OR ".join(t for t in query.split() if t.replace("_", "").isalnum())
        if not safe_q:
            return []
        with self._connect() as conn:
            conn.execute("PRAGMA busy_timeout = 5000")
            cur = conn.execute(
                "SELECT path, start_line, end_line, content FROM code_fts "
                "WHERE code_fts MATCH ? ORDER BY bm25(code_fts) LIMIT ?",
                (safe_q, limit),
            )
            return [(r[0], int(r[1]), int(r[2]), str(r[3])) for r in cur.fetchall()]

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
