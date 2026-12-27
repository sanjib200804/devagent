"""Tests for Phase 1 hardening fixes."""

from pathlib import Path

from devagent.context.manager import ContextManager
from devagent.memory.sessions import SessionStore
from devagent.providers.types import Message, Role, ToolCall
from devagent.security.os_sandbox import wrap_sandboxed_command


def test_deduplicate_tool_outputs_preserves_distinct_files_same_first_line() -> None:
    cm = ContextManager()
    messages = [
        Message(
            role=Role.ASSISTANT,
            tool_calls=[
                ToolCall(id="c1", name="read_file", arguments={"path": "a.py"}),
                ToolCall(id="c2", name="read_file", arguments={"path": "b.py"}),
            ],
        ),
        Message(role=Role.TOOL, name="read_file", tool_call_id="c1", content='"""Shared header"""\nprint("a")'),
        Message(role=Role.TOOL, name="read_file", tool_call_id="c2", content='"""Shared header"""\nprint("b")'),
    ]
    out = cm.deduplicate_tool_outputs(messages)
    assert 'print("a")' in (out[1].content or "")
    assert 'print("b")' in (out[2].content or "")


def test_deduplicate_tool_outputs_collapses_same_file_reads() -> None:
    cm = ContextManager()
    messages = [
        Message(
            role=Role.ASSISTANT,
            tool_calls=[
                ToolCall(id="c1", name="read_file", arguments={"path": "a.py"}),
                ToolCall(id="c2", name="read_file", arguments={"path": "a.py"}),
            ],
        ),
        Message(role=Role.TOOL, name="read_file", tool_call_id="c1", content='"""Module A"""\nx = 1'),
        Message(role=Role.TOOL, name="read_file", tool_call_id="c2", content='"""Module A"""\nx = 2'),
    ]
    out = cm.deduplicate_tool_outputs(messages)
    assert "Deduped earlier read_file" in (out[1].content or "")
    assert "x = 2" in (out[2].content or "")


def test_deduplicate_tool_outputs_fallback_uses_full_content_hash() -> None:
    cm = ContextManager()
    messages = [
        Message(role=Role.TOOL, name="read_file", content='"""Header"""\nbody one'),
        Message(role=Role.TOOL, name="read_file", content='"""Header"""\nbody two'),
    ]
    out = cm.deduplicate_tool_outputs(messages)
    assert "body one" in (out[0].content or "")
    assert "body two" in (out[1].content or "")


def test_session_store_append_messages_and_wal(tmp_path: Path) -> None:
    store = SessionStore(db_path=tmp_path / "sessions.db")
    sid = store.create_session(tmp_path, model_alias="claude")
    store.append_messages(sid, [Message(role=Role.USER, content="hi")])
    store.append_messages(sid, [Message(role=Role.ASSISTANT, content="hello")])
    loaded = store.load_messages(sid)
    assert [m.content for m in loaded] == ["hi", "hello"]

    with store._connect() as conn:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    assert mode.lower() == "wal"
    assert fk == 1


def test_windows_docker_sandbox_hardening_flags(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("sys.platform", "win32")
    monkeypatch.setattr("shutil.which", lambda cmd: "docker.exe" if cmd == "docker" else None)
    monkeypatch.setattr("devagent.security.os_sandbox.check_docker_daemon", lambda: True)
    monkeypatch.setenv("DEVAGENT_DOCKER_IMAGE", "python:3.12-slim")
    argv = wrap_sandboxed_command("pytest", tmp_path, sandbox_mode="workspace-write")
    assert "--read-only" in argv
    assert "--pids-limit" in argv
    assert "--memory" in argv
    assert "python:3.12-slim" in argv
