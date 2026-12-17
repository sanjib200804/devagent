"""Project-level engineering memory (.devagent/memory.json)."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path


class ProjectMemory:
    """Stores architecture summaries, conventions, and decisions per workspace."""

    def __init__(self, workspace: Path) -> None:
        self.path = workspace / ".devagent" / "memory.json"
        self.data: dict[str, list[str]] = {
            "conventions": [],
            "decisions": [],
            "known_issues": [],
        }
        self._load()

    def _load(self) -> None:
        if self.path.is_file():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    for k in self.data:
                        if isinstance(loaded.get(k), list):
                            self.data[k] = [str(x) for x in loaded[k]]
            except Exception:
                pass

    def add(self, category: str, entry: str) -> None:
        if category not in self.data:
            self.data[category] = []
        if entry not in self.data[category]:
            self.data[category].append(entry)
            self.save()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, indent=2), encoding="utf-8")

    def render(self) -> str:
        lines: list[str] = []
        for k, vals in self.data.items():
            if vals:
                lines.append(f"{k}: " + "; ".join(vals[-5:]))
        return "\n".join(lines)


class AutoMemory:
    """Local per-project auto-memory (~/.devagent/projects/<slug>/memory/MEMORY.md)."""

    def __init__(self, workspace: Path, base_dir: Path | None = None) -> None:
        ws_resolved = str(workspace.resolve())
        slug = f"{workspace.name}-{hashlib.sha256(ws_resolved.encode()).hexdigest()[:8]}"
        root = base_dir or (Path.home() / ".devagent" / "projects")
        self.path = root / slug / "memory" / "MEMORY.md"

    @property
    def enabled(self) -> bool:
        return os.environ.get("DEVAGENT_DISABLE_AUTO_MEMORY", "").lower() not in ("1", "true", "yes")

    def load_context(self, max_lines: int = 200, max_bytes: int = 25_000) -> str:
        """Load up to the first 200 lines or 25KB of MEMORY.md."""
        if not self.enabled or not self.path.is_file():
            return ""
        raw = self.path.read_text(encoding="utf-8")[:max_bytes]
        lines = raw.splitlines()[:max_lines]
        return "\n".join(lines).strip()

    def append(self, note: str) -> None:
        """Append a concise learning/preference to MEMORY.md."""
        if not self.enabled:
            return
        clean = note.strip()
        if not clean:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        existing = self.path.read_text(encoding="utf-8") if self.path.is_file() else ""
        if clean in existing:
            return
        prefix = "\n" if existing and not existing.endswith("\n") else ""
        self.path.write_text(f"{existing}{prefix}- {clean}\n", encoding="utf-8")

    def clear(self) -> None:
        """Clear MEMORY.md."""
        if self.path.is_file():
            self.path.write_text("", encoding="utf-8")
