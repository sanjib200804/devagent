"""Reproducible, independently verified benchmark suite for OPENCODE CLI."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from opencode.engine.agent import AgentCallbacks, AgentEngine
from opencode.providers.config import ModelConfig
from opencode.providers.litellm_adapter import BaseProvider, LiteLLMAdapter, MockProvider
from opencode.providers.types import LLMResponse, ToolCall
from opencode.security.permissions import PermissionManager
from opencode.tools import ToolContext, build_default_registry


@dataclass
class BenchmarkTask:
    name: str
    prompt: str
    files: dict[str, str]
    hidden_test_name: str
    hidden_test_code: str
    mock_responses: list[LLMResponse]


@dataclass
class BenchmarkResult:
    name: str
    passed: bool
    duration_s: float
    turns: int
    tool_calls: int
    failed_tool_calls: int
    tokens: int
    note: str = ""


def build_tasks() -> list[BenchmarkTask]:
    return [
        BenchmarkTask(
            name="single_file_bugfix",
            prompt="Fix the bug in calc.py and run pytest to verify.",
            files={
                "calc.py": "def add(a: int, b: int) -> int:\n    return a - b\n",
                "test_calc.py": "from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
            },
            hidden_test_name="test_hidden_calc.py",
            hidden_test_code="from calc import add\n\ndef test_add_negative():\n    assert add(-4, 9) == 5\n",
            mock_responses=[
                LLMResponse(
                    content=None,
                    tool_calls=[
                        ToolCall(
                            id="1",
                            name="edit_file",
                            arguments={
                                "path": "calc.py",
                                "old_text": "return a - b",
                                "new_text": "return a + b",
                            },
                        )
                    ],
                ),
                LLMResponse(content="Fixed calc.py.", finish_reason="stop"),
            ],
        ),
        BenchmarkTask(
            name="multifile_broken_import",
            prompt="Fix the broken import in checkout.py and the discount bug in pricing.py.",
            files={
                "pricing.py": "def discount(p: float, d: float) -> float:\n    return p + d\n",
                "checkout.py": "from pricing_bad import discount\n\ndef final_price(p: float, d: float) -> float:\n    return max(0.0, discount(p, d))\n",
                "test_checkout.py": "from checkout import final_price\n\ndef test_fp():\n    assert final_price(50.0, 10.0) == 40.0\n",
            },
            hidden_test_name="test_hidden_checkout.py",
            hidden_test_code="from checkout import final_price\n\ndef test_floor():\n    assert final_price(10.0, 25.0) == 0.0\n",
            mock_responses=[
                LLMResponse(
                    content=None,
                    tool_calls=[
                        ToolCall(
                            id="1",
                            name="edit_file",
                            arguments={
                                "path": "pricing.py",
                                "old_text": "return p + d",
                                "new_text": "return p - d",
                            },
                        ),
                        ToolCall(
                            id="2",
                            name="edit_file",
                            arguments={
                                "path": "checkout.py",
                                "old_text": "from pricing_bad import discount",
                                "new_text": "from pricing import discount",
                            },
                        ),
                    ],
                ),
                LLMResponse(content="Fixed both files.", finish_reason="stop"),
            ],
        ),
        BenchmarkTask(
            name="feature_implementation",
            prompt="Implement safe_div(a, b) in math_ops.py raising ValueError on zero divisor.",
            files={
                "math_ops.py": "def mul(a: float, b: float) -> float:\n    return a * b\n",
                "test_math_ops.py": "from math_ops import mul\n\ndef test_mul():\n    assert mul(3, 4) == 12\n",
            },
            hidden_test_name="test_hidden_math_ops.py",
            hidden_test_code=(
                "import pytest\nfrom math_ops import mul, safe_div\n\n"
                "def test_div():\n    assert safe_div(10, 2) == 5\n\n"
                "def test_div_zero():\n    with pytest.raises(ValueError):\n        safe_div(10, 0)\n"
            ),
            mock_responses=[
                LLMResponse(
                    content=None,
                    tool_calls=[
                        ToolCall(
                            id="1",
                            name="write_file",
                            arguments={
                                "path": "math_ops.py",
                                "content": (
                                    "def mul(a: float, b: float) -> float:\n    return a * b\n\n"
                                    "def safe_div(a: float, b: float) -> float:\n"
                                    "    if b == 0:\n        raise ValueError('zero')\n"
                                    "    return a / b\n"
                                ),
                            },
                        )
                    ],
                ),
                LLMResponse(content="Implemented safe_div.", finish_reason="stop"),
            ],
        ),
    ]


async def run_task(task: BenchmarkTask, live_gemini: bool) -> BenchmarkResult:
    with tempfile.TemporaryDirectory(prefix=f"opencode_bench_{task.name}_") as td:
        ws = Path(td)
        for rel, content in task.files.items():
            fp = ws / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(content, encoding="utf-8")

        provider: BaseProvider
        if live_gemini:
            provider = LiteLLMAdapter(
                ModelConfig(
                    provider="gemini",
                    model="gemini-3.5-flash-lite",
                    api_key=os.environ["GEMINI_API_KEY"],
                )
            )
        else:
            provider = MockProvider(responses=task.mock_responses)

        tool_calls = 0
        failed_calls = 0

        def on_end(_tc: ToolCall, _out: str, is_err: bool) -> None:
            nonlocal tool_calls, failed_calls
            tool_calls += 1
            if is_err:
                failed_calls += 1

        reg = build_default_registry()
        ctx = ToolContext(workspace=ws, permissions=PermissionManager(auto_approve_all=True))
        engine = AgentEngine(
            provider=provider,
            registry=reg,
            ctx=ctx,
            callbacks=AgentCallbacks(on_tool_end=on_end),
        )

        t0 = time.perf_counter()
        res = await engine.run(task.prompt, stream=live_gemini)
        duration = time.perf_counter() - t0

        # Write hidden verification test AFTER agent finishes
        (ws / task.hidden_test_name).write_text(task.hidden_test_code, encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q"],
            cwd=ws,
            capture_output=True,
            text=True,
        )
        passed = proc.returncode == 0
        note = "" if passed else proc.stdout[-200:]
        return BenchmarkResult(
            name=task.name,
            passed=passed,
            duration_s=duration,
            turns=res.turns,
            tool_calls=tool_calls,
            failed_tool_calls=failed_calls,
            tokens=res.usage.total_tokens,
            note=note,
        )


async def main() -> int:
    live_gemini = "--live-gemini" in sys.argv and bool(os.environ.get("GEMINI_API_KEY"))
    mode = "LIVE_GEMINI (gemini-3.5-flash-lite)" if live_gemini else "MOCK_PROVIDER (deterministic)"
    print(f"OPENCODE CLI Benchmark Suite | Mode: {mode}")
    print("-" * 72)
    results: list[BenchmarkResult] = []
    for task in build_tasks():
        r = await run_task(task, live_gemini=live_gemini)
        results.append(r)
        status = "PASS" if r.passed else "FAIL"
        print(
            f"[{status}] {r.name:<24} | turns={r.turns} | tools={r.tool_calls} "
            f"(err={r.failed_tool_calls}) | {r.duration_s:.2f}s | tokens={r.tokens}"
        )
        if r.note:
            print(f"       {r.note.strip()}")
    passed_count = sum(1 for r in results if r.passed)
    print("-" * 72)
    print(f"Summary: {passed_count}/{len(results)} tasks passed.")
    return 0 if passed_count == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
