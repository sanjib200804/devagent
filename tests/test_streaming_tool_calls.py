from pathlib import Path
from types import SimpleNamespace

from devagent.engine.agent import AgentCallbacks, AgentEngine
from devagent.providers.config import ModelConfig
from devagent.providers.litellm_adapter import LiteLLMAdapter
from devagent.providers.types import Message, Role
from devagent.security.permissions import PermissionManager
from devagent.tools import ToolContext, build_default_registry


def _make_chunk(
    content: str | None = None,
    tool_calls: list[dict] | None = None,
    finish_reason: str | None = None,
):
    delta = SimpleNamespace(content=content, tool_calls=tool_calls)
    choice = SimpleNamespace(delta=delta, finish_reason=finish_reason)
    return SimpleNamespace(choices=[choice])


async def _async_iter(items):
    for item in items:
        yield item


async def test_stream_fragmented_interleaved_and_malformed(monkeypatch) -> None:
    chunks = [
        _make_chunk(content="Checking "),
        _make_chunk(
            tool_calls=[
                {"index": 0, "id": "call_a", "function": {"name": "read_", "arguments": '{"pa'}},
                {"index": 1, "function": {"name": "list_directory", "arguments": "{}"}},
            ]
        ),
        _make_chunk(content=None, tool_calls=None),  # empty intermediate delta
        _make_chunk(
            tool_calls=[
                {"index": 0, "function": {"name": "file", "arguments": 'th": "a.py"}'}},
                {"index": 2, "id": "call_bad", "function": {"name": "read_file", "arguments": "{bad"}},
            ]
        ),
        _make_chunk(finish_reason="tool_calls"),
    ]

    async def fake_acompletion(**kwargs):
        return _async_iter(chunks)

    monkeypatch.setattr("litellm.acompletion", fake_acompletion)
    adapter = LiteLLMAdapter(ModelConfig(provider="openai", model="gpt-4o", api_key="k"))

    collected_text: list[str] = []
    collected_calls = []
    async for ch in adapter.stream([Message(role=Role.USER, content="hi")]):
        if ch.delta_content:
            collected_text.append(ch.delta_content)
        if ch.tool_calls:
            collected_calls.extend(ch.tool_calls)

    assert "".join(collected_text) == "Checking "
    assert len(collected_calls) == 3
    assert collected_calls[0].id == "call_a"
    assert collected_calls[0].name == "read_file"
    assert collected_calls[0].arguments == {"path": "a.py"}
    assert collected_calls[1].id == "call_1"  # fallback ID when missing
    assert collected_calls[1].name == "list_directory"
    assert collected_calls[1].arguments == {}
    assert collected_calls[2].id == "call_bad"
    assert collected_calls[2].arguments == {"_raw": "{bad"}


async def test_agent_stream_multi_tool_integration(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "src.txt").write_text("hello world", encoding="utf-8")
    turn1_chunks = [
        _make_chunk(content="Reading and writing... "),
        _make_chunk(
            tool_calls=[
                {"index": 0, "id": "t1", "function": {"name": "read_file", "arguments": '{"path": "src.txt"}'}},
                {"index": 1, "id": "t2", "function": {"name": "write_file", "arguments": '{"path": "out.txt", "content": "done"}'}},
            ]
        ),
        _make_chunk(finish_reason="tool_calls"),
    ]
    turn2_chunks = [
        _make_chunk(content="Both tools completed."),
        _make_chunk(finish_reason="stop"),
    ]
    calls_iter = iter([turn1_chunks, turn2_chunks])

    async def fake_acompletion(**kwargs):
        return _async_iter(next(calls_iter))

    monkeypatch.setattr("litellm.acompletion", fake_acompletion)
    adapter = LiteLLMAdapter(ModelConfig(provider="openai", model="gpt-4o", api_key="k"))
    reg = build_default_registry()
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))

    streamed_text: list[str] = []
    engine = AgentEngine(
        provider=adapter,
        registry=reg,
        ctx=ctx,
        callbacks=AgentCallbacks(on_text=streamed_text.append),
    )
    res = await engine.run("Read src.txt and write out.txt", stream=True)
    assert res.turns == 2
    assert "Both tools completed." in res.final_text
    assert (tmp_path / "out.txt").read_text(encoding="utf-8") == "done"
    tool_msgs = [m for m in engine.history if m.role == Role.TOOL]
    assert len(tool_msgs) == 2
    assert "hello world" in tool_msgs[0].content
    assert "Wrote out.txt" in tool_msgs[1].content
