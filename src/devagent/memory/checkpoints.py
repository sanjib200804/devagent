"""Per-turn file checkpointing for safe /undo without touching user changes."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class TurnCheckpoint:
    """Snapshots of files and conversation length before agent modification."""

    originals: dict[Path, str | None] = field(default_factory=dict)
    history_len: int = 0

    def snapshot(self, path: Path) -> None:
        if path not in self.originals:
            self.originals[path] = (
                path.read_text(encoding="utf-8", errors="replace") if path.is_file() else None
            )

    def restore(self) -> list[str]:
        restored: list[str] = []
        for path, content in self.originals.items():
            if content is None:
                if path.exists():
                    path.unlink()
                    restored.append(f"Removed {path.name}")
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
                restored.append(f"Restored {path.name}")
        return restored


class CheckpointManager:
    """Stack of per-turn checkpoints."""

    def __init__(self) -> None:
        self._stack: list[TurnCheckpoint] = []

    def begin_turn(self) -> TurnCheckpoint:
        cp = TurnCheckpoint()
        self._stack.append(cp)
        return cp

    def undo_last(self) -> list[str]:
        if not self._stack:
            return []
        cp = self._stack.pop()
        return cp.restore()
