from pathlib import Path

from devagent.context.manager import ContextManager, retrieve_relevant_files
from devagent.providers.types import Message, Role


def test_context_dedup_and_compaction_reduces_tokens() -> None:
    cm = ContextManager(max_context_tokens=200, max_tool_output_chars=200)
    big_file = "# app.py (sha256=abc, lines=50)\n" + ("x = 1\n" * 80)

    messages = [
        Message(role=Role.SYSTEM, content="System prompt"),
        Message(role=Role.USER, content="Fix bug in app.py"),
        Message(role=Role.TOOL, name="read_file", tool_call_id="1", content=big_file),
        Message(role=Role.ASSISTANT, content="PLAN: edit app.py"),
        Message(role=Role.TOOL, name="read_file", tool_call_id="2", content=big_file),
        *[Message(role=Role.USER, content=f"Followup {i}") for i in range(12)],
    ]

    before_tokens = cm.total_tokens(messages)
    compacted = cm.compact_messages(messages, keep_recent=6)
    after_tokens = cm.total_tokens(compacted)

    assert after_tokens < before_tokens
    # Latest read_file content is preserved, older duplicate is deduped or compacted
    assert any("System prompt" in (m.content or "") for m in compacted)
    assert any("Compacted Earlier Conversation" in (m.content or "") for m in compacted)


def test_retrieve_relevant_files(tmp_path: Path) -> None:
    (tmp_path / "auth_middleware.py").write_text("pass", encoding="utf-8")
    (tmp_path / "billing.py").write_text("pass", encoding="utf-8")
    hits = retrieve_relevant_files(tmp_path, "Fix auth middleware bug")
    assert hits[0] == "auth_middleware.py"
