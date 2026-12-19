"""Summarize and compare JSONL execution traces produced by ExecutionTracer."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any


def summarize_trace(trace_path: Path) -> dict[str, Any]:
    """Parse a single JSONL trace file and return aggregated performance & cost metrics."""
    events: list[dict[str, Any]] = []
    for line in trace_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        events.append(json.loads(line))

    turns = sum(1 for e in events if e.get("event") == "turn_start")
    llm_calls = [e for e in events if e.get("event") == "llm_call"]
    tool_calls = [e for e in events if e.get("event") == "tool_call"]
    tool_errors = sum(1 for e in tool_calls if e.get("is_error"))
    total_cost = sum(float(e.get("estimated_cost_usd", 0.0)) for e in llm_calls)
    avg_latency = (
        sum(float(e.get("latency_ms", 0.0)) for e in llm_calls) / len(llm_calls)
        if llm_calls
        else 0.0
    )

    by_component: dict[str, float] = {}
    for e in llm_calls:
        comp = str(e.get("component", "main"))
        by_component[comp] = round(
            by_component.get(comp, 0.0) + float(e.get("estimated_cost_usd", 0.0)), 6
        )

    return {
        "session_id": events[0].get("session_id", trace_path.stem) if events else trace_path.stem,
        "trace_file": str(trace_path),
        "turns": turns,
        "llm_calls": len(llm_calls),
        "tool_calls": len(tool_calls),
        "tool_error_rate": round(tool_errors / len(tool_calls), 4) if tool_calls else 0.0,
        "avg_llm_latency_ms": round(avg_latency, 2),
        "total_cost_usd": round(total_cost, 6),
        "cost_by_component": by_component,
    }


def summarize_trace_dir(trace_dir: Path) -> list[dict[str, Any]]:
    """Summarize all *.jsonl trace files inside trace_dir."""
    if not trace_dir.is_dir():
        return []
    return [summarize_trace(p) for p in sorted(trace_dir.glob("*.jsonl"))]


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(".devagent/traces")
    results = summarize_trace(target) if target.is_file() else summarize_trace_dir(target)
    print(json.dumps(results, indent=2))
