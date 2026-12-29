import time
import tracemalloc
from pathlib import Path

from devagent.context.manager import retrieve_relevant_files
from devagent.engine.agent import AgentEngine
from devagent.engine.scheduler import ToolScheduler
from devagent.memory.sessions import SessionStore
from devagent.providers.config import ModelConfig
from devagent.providers.litellm_adapter import LiteLLMAdapter, MockProvider
from devagent.providers.types import LLMResponse, Message, Role, ToolCall
from devagent.security.permissions import PermissionManager
from devagent.tools import ToolContext, build_default_registry


async def test_stress_long_session_120_turns_500_tools(tmp_path: Path) -> None:
    """120 turns, 500+ tool calls, repeated compaction, and SQLite session recovery."""
    (tmp_path / "target.txt").write_text("hello stress\n" * 20, encoding="utf-8")
    responses: list[LLMResponse] = []
    # 105 turns * 5 tool calls = 525 tool executions, then final stop
    for turn in range(105):
        calls = [
            ToolCall(
                id=f"t{turn}_{j}",
                name="read_file",
                arguments={"path": "target.txt", "start_line": 1, "end_line": 5 + turn},
            )
            for j in range(5)
        ]
        responses.append(LLMResponse(content=None, tool_calls=calls))
    responses.append(LLMResponse(content="Long session complete.", finish_reason="stop"))

    provider = MockProvider(responses=responses)
    reg = build_default_registry()
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    engine = AgentEngine(provider=provider, registry=reg, ctx=ctx, max_turns=120)
    engine.context_mgr.max_context_tokens = 8000  # includes actual tool schemas and response reserve

    tracemalloc.start()
    t0 = time.perf_counter()
    res = await engine.run("Run long stress session")
    elapsed = time.perf_counter() - t0
    _, peak_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    assert res.turns == 106
    assert res.final_text == "Long session complete."
    assert len(engine.history) < 60  # bounded by compaction

    store = SessionStore(db_path=tmp_path / "stress.db")
    sid = store.create_session(tmp_path, "mock")
    store.save_messages(sid, engine.history)
    loaded = store.load_messages(sid)
    assert len(loaded) == len(engine.history)
    assert peak_bytes < 50 * 1024 * 1024  # < 50 MB peak traced RAM
    assert elapsed < 30.0


async def test_stress_30_concurrent_tools_and_mixed_failures(tmp_path: Path) -> None:
    """30 concurrent read_file calls + missing file failure + sequential write."""
    for i in range(29):
        (tmp_path / f"f_{i}.txt").write_text(f"content {i}", encoding="utf-8")

    reg = build_default_registry()
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    scheduler = ToolScheduler(reg)

    calls = [
        ToolCall(id=f"c_{i}", name="read_file", arguments={"path": f"f_{i}.txt"})
        for i in range(29)
    ]
    calls.append(ToolCall(id="c_missing", name="read_file", arguments={"path": "nope.txt"}))
    calls.append(ToolCall(id="c_write", name="write_file", arguments={"path": "out.txt", "content": "ok"}))

    results = await scheduler.execute_batch(calls, ctx)
    assert len(results) == 31
    assert all(not r.is_error for r in results[:29])
    assert results[29].is_error
    assert not results[30].is_error
    assert (tmp_path / "out.txt").read_text(encoding="utf-8") == "ok"


async def test_large_repo_1000_files_and_unicode(tmp_path: Path) -> None:
    """1,000+ files + Unicode filename handling on Windows."""
    for i in range(1000):
        sub = tmp_path / f"pkg_{i // 100}"
        sub.mkdir(exist_ok=True)
        (sub / f"mod_{i}.py").write_text(f"VAL = {i}\n", encoding="utf-8")
    (tmp_path / "café_résumé.py").write_text("def greet(): return 'hi'\n", encoding="utf-8")

    t0 = time.perf_counter()
    hits = retrieve_relevant_files(tmp_path, "café mod_999", limit=5)
    elapsed = time.perf_counter() - t0
    assert elapsed < 5.0
    assert any("café_résumé.py" in h for h in hits)

    reg = build_default_registry()
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    res = await reg.execute("read_file", {"path": "café_résumé.py"}, ctx)
    assert not res.is_error
    assert "greet" in res.content


async def test_failure_injection_retry_recovery(monkeypatch) -> None:
    """Simulate transient API timeout/429 followed by successful recovery."""
    attempts = 0

    async def flaky_acompletion(**kwargs):
        nonlocal attempts
        attempts += 1
        if attempts < 2:
            raise TimeoutError("Simulated 429/timeout")
        from types import SimpleNamespace

        msg = SimpleNamespace(content="Recovered!", tool_calls=None)
        choice = SimpleNamespace(message=msg, finish_reason="stop")
        usage = SimpleNamespace(prompt_tokens=5, completion_tokens=3, total_tokens=8)
        return SimpleNamespace(choices=[choice], usage=usage)

    monkeypatch.setattr("litellm.acompletion", flaky_acompletion)
    adapter = LiteLLMAdapter(ModelConfig(provider="openai", model="gpt-4o", api_key="k"), max_retries=3)
    resp = await adapter.complete([Message(role=Role.USER, content="ping")])
    assert attempts == 2
    assert resp.content == "Recovered!"
