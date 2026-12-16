import subprocess
import sys
from pathlib import Path

from opencode.engine.agent import AgentEngine
from opencode.providers.litellm_adapter import MockProvider
from opencode.providers.types import LLMResponse, ToolCall
from opencode.security.permissions import PermissionManager
from opencode.tools import ToolContext, build_default_registry


async def test_qa_multifile_bug_broken_import_and_failing_tests(tmp_path: Path) -> None:
    """Black-box QA: broken import + business logic bug across 2 files + failing tests."""
    (tmp_path / "pricing.py").write_text(
        "def apply_discount(price: float, discount: float) -> float:\n"
        "    return price + discount\n",
        encoding="utf-8",
    )
    (tmp_path / "checkout.py").write_text(
        "from pricing_utils import apply_discount\n\n"
        "def total(price: float, discount: float) -> float:\n"
        "    return max(0.0, apply_discount(price, discount))\n",
        encoding="utf-8",
    )
    (tmp_path / "test_checkout.py").write_text(
        "from checkout import total\n\n"
        "def test_total():\n"
        "    assert total(100.0, 20.0) == 80.0\n",
        encoding="utf-8",
    )
    (tmp_path / "unrelated.txt").write_text("do not touch", encoding="utf-8")

    # Confirm test fails before agent runs
    pre = subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=tmp_path, capture_output=True)
    assert pre.returncode != 0

    provider = MockProvider(
        responses=[
            # Turn 1: parallel read of all 3 files
            LLMResponse(
                content=None,
                tool_calls=[
                    ToolCall(id="1", name="read_file", arguments={"path": "pricing.py"}),
                    ToolCall(id="2", name="read_file", arguments={"path": "checkout.py"}),
                    ToolCall(id="3", name="read_file", arguments={"path": "test_checkout.py"}),
                ],
            ),
            # Turn 2: fix both files in one turn
            LLMResponse(
                content=None,
                tool_calls=[
                    ToolCall(
                        id="4",
                        name="edit_file",
                        arguments={
                            "path": "pricing.py",
                            "old_text": "return price + discount",
                            "new_text": "return price - discount",
                        },
                    ),
                    ToolCall(
                        id="5",
                        name="edit_file",
                        arguments={
                            "path": "checkout.py",
                            "old_text": "from pricing_utils import apply_discount",
                            "new_text": "from pricing import apply_discount",
                        },
                    ),
                ],
            ),
            # Turn 3: run real pytest
            LLMResponse(
                content=None,
                tool_calls=[ToolCall(id="6", name="execute_tests", arguments={})],
            ),
            LLMResponse(content="Fixed pricing.py and checkout.py; tests pass.", finish_reason="stop"),
        ]
    )

    reg = build_default_registry()
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    engine = AgentEngine(provider=provider, registry=reg, ctx=ctx)
    res = await engine.run("Fix the failing checkout tests.")

    assert res.turns == 4
    # Independent verification: run pytest ourselves and check unrelated.txt
    post = subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=tmp_path, capture_output=True)
    assert post.returncode == 0
    assert (tmp_path / "unrelated.txt").read_text(encoding="utf-8") == "do not touch"


async def test_qa_error_recovery_and_missing_feature(tmp_path: Path) -> None:
    """Black-box QA: agent recovers from failed edit and implements missing feature."""
    (tmp_path / "inventory.py").write_text(
        "STOCK = {'apple': 5}\n",
        encoding="utf-8",
    )
    (tmp_path / "test_inventory.py").write_text(
        "from inventory import STOCK, restock\n\n"
        "def test_restock():\n"
        "    restock('apple', 3)\n"
        "    assert STOCK['apple'] == 8\n",
        encoding="utf-8",
    )

    provider = MockProvider(
        responses=[
            # Turn 1: bad edit (target not found) -> must recover
            LLMResponse(
                content=None,
                tool_calls=[
                    ToolCall(
                        id="e1",
                        name="edit_file",
                        arguments={
                            "path": "inventory.py",
                            "old_text": "NON_EXISTENT",
                            "new_text": "x",
                        },
                    )
                ],
            ),
            # Turn 2: write_file with restock implemented
            LLMResponse(
                content=None,
                tool_calls=[
                    ToolCall(
                        id="w1",
                        name="write_file",
                        arguments={
                            "path": "inventory.py",
                            "content": (
                                "STOCK = {'apple': 5}\n\n"
                                "def restock(item: str, qty: int) -> None:\n"
                                "    STOCK[item] = STOCK.get(item, 0) + qty\n"
                            ),
                        },
                    )
                ],
            ),
            LLMResponse(content="Implemented restock().", finish_reason="stop"),
        ]
    )

    reg = build_default_registry()
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    engine = AgentEngine(provider=provider, registry=reg, ctx=ctx)
    res = await engine.run("Implement restock() in inventory.py")
    assert res.turns == 3

    post = subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=tmp_path, capture_output=True)
    assert post.returncode == 0
