"""Per-turn file checkpointing for safe /undo without touching user changes."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class TurnCheckpoint:
    """Snapshots of files (raw bytes) and conversation length before agent modification."""

    originals: dict[Path, bytes | None] = field(default_factory=dict)
    history_len: int = 0
    expected: dict[Path, bytes | None] = field(default_factory=dict)

    def snapshot(self, path: Path) -> None:
        if path in self.expected:
            current = path.read_bytes() if path.is_file() else None
            if current != self.expected[path]:
                raise RuntimeError(f"Edit refused: {path} changed after the previous agent edit.")
        if path not in self.originals:
            self.originals[path] = path.read_bytes() if path.is_file() else None

    def restore(self) -> list[str]:
        conflicts = [str(path) for path, expected in self.expected.items()
                     if (path.read_bytes() if path.is_file() else None) != expected]
        if conflicts:
            raise RuntimeError("Undo refused: files changed after the agent edit: " + ", ".join(conflicts))
        restored: list[str] = []
        for path, content in self.originals.items():
            if content is None:
                if path.exists():
                    path.unlink()
                    restored.append(f"Removed {path.name}")
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
                restored.append(f"Restored {path.name}")
        return restored

    def seal(self, path: Path) -> None:
        """Record the agent's final content; unchanged/failed edits need no undo."""
        after = path.read_bytes() if path.is_file() else None
        if self.originals.get(path) == after:
            self.originals.pop(path, None)
            self.expected.pop(path, None)
        else:
            self.expected[path] = after


class CheckpointManager:
    """Bounded stack of per-turn checkpoints."""

    def __init__(self, max_checkpoints: int = 50) -> None:
        self._stack: list[TurnCheckpoint] = []
        self.max_checkpoints = max(1, max_checkpoints)

    def begin_turn(self) -> TurnCheckpoint:
        cp = TurnCheckpoint()
        self._stack.append(cp)
        if len(self._stack) > self.max_checkpoints:
            self._stack.pop(0)
        return cp

    def undo_last(self) -> list[str]:
        while self._stack and not self._stack[-1].originals:
            self._stack.pop()
        if not self._stack:
            return []
        cp = self._stack[-1]
        restored = cp.restore()
        self._stack.pop()
        return restored

    def last_history_len(self) -> int | None:
        return next((cp.history_len for cp in reversed(self._stack) if cp.originals), None)
