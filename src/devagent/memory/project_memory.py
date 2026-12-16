"""Project-level engineering memory (.devagent/memory.json)."""

from __future__ import annotations

import json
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
