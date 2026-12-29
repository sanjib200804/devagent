"""Structured JSONL execution tracing and per-component cost attribution."""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from devagent.providers.types import TokenUsage
from devagent.security.boundaries import redact_secrets, resolve_workspace_path


@dataclass
class ComponentCost:
    """Aggregated token usage and estimated USD cost for one agent component."""

    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    estimated_cost_usd: float = 0.0

    def add(self, usage: TokenUsage) -> None:
        self.calls += 1
        self.prompt_tokens += usage.prompt_tokens
        self.completion_tokens += usage.completion_tokens
        self.total_tokens += usage.total_tokens
        self.estimated_cost_usd += usage.estimated_cost_usd


@dataclass
class CostTracker:
    """Tracks token/cost attribution across main agent, subagents, compaction, and verification."""

    components: dict[str, ComponentCost] = field(default_factory=dict)

    def record(self, component: str, usage: TokenUsage) -> None:
        bucket = self.components.setdefault(component, ComponentCost())
        bucket.add(usage)

    def total_cost_usd(self) -> float:
        return sum(c.estimated_cost_usd for c in self.components.values())

    def breakdown(self) -> dict[str, dict[str, Any]]:
        return {
            name: {
                "calls": c.calls,
                "prompt_tokens": c.prompt_tokens,
                "completion_tokens": c.completion_tokens,
                "total_tokens": c.total_tokens,
                "estimated_cost_usd": round(c.estimated_cost_usd, 6),
            }
            for name, c in self.components.items()
        }


class ExecutionTracer:
    """Appends structured JSONL trace events to .devagent/traces/<session_id>.jsonl."""

    def __init__(self, workspace: Path, session_id: str | None = None) -> None:
        self.session_id = session_id or uuid.uuid4().hex[:12]
        self.trace_dir = resolve_workspace_path(workspace, ".devagent/traces")
        self.trace_path = self.trace_dir / f"{self.session_id}.jsonl"
        self.costs = CostTracker()
        self._t0 = time.monotonic()

    def _write_event(self, event_type: str, payload: dict[str, Any]) -> None:
        self.trace_dir.mkdir(parents=True, exist_ok=True)
        record = {
            "ts": datetime.now(UTC).isoformat(),
            "elapsed_ms": round((time.monotonic() - self._t0) * 1000, 2),
            "session_id": self.session_id,
            "event": event_type,
            **payload,
        }
        with self.trace_path.open("a", encoding="utf-8") as fh:
            fh.write(redact_secrets(json.dumps(record, default=str)) + "\n")

    def log_turn_start(self, turn: int, component: str = "main") -> None:
        self._write_event("turn_start", {"turn": turn, "component": component})

    def log_llm_call(
        self,
        component: str,
        model: str,
        usage: TokenUsage,
        latency_ms: float = 0.0,
        tool_call_count: int = 0,
    ) -> None:
        self.costs.record(component, usage)
        self._write_event(
            "llm_call",
            {
                "component": component,
                "model": model,
                "latency_ms": round(latency_ms, 2),
                "tool_call_count": tool_call_count,
                "prompt_tokens": usage.prompt_tokens,
                "completion_tokens": usage.completion_tokens,
                "estimated_cost_usd": round(usage.estimated_cost_usd, 6),
            },
        )

    def log_tool_call(
        self,
        name: str,
        is_error: bool,
        duration_ms: float = 0.0,
        component: str = "main",
    ) -> None:
        self._write_event(
            "tool_call",
            {
                "component": component,
                "tool": name,
                "is_error": is_error,
                "duration_ms": round(duration_ms, 2),
            },
        )

    def log_cost_summary(self) -> None:
        self._write_event(
            "cost_summary",
            {
                "total_cost_usd": round(self.costs.total_cost_usd(), 6),
                "breakdown": self.costs.breakdown(),
            },
        )
