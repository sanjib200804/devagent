from pathlib import Path

from devagent.engine.subagents import run_specialist
from devagent.memory.sessions import SessionStore
from devagent.providers.litellm_adapter import MockProvider
from devagent.providers.types import LLMResponse, Message, Role
from devagent.security.permissions import PermissionManager
from devagent.skills.loader import discover_skills, load_skill
from devagent.tools import ToolContext, build_default_registry


def test_session_store_roundtrip(tmp_path: Path) -> None:
    store = SessionStore(db_path=tmp_path / "sessions.db")
    sid = store.create_session(tmp_path, "claude", summary="Fix bug")
    msgs = [
        Message(role=Role.USER, content="Hello"),
        Message(role=Role.ASSISTANT, content="Hi there"),
    ]
    store.save_messages(sid, msgs)
    loaded = store.load_messages(sid)
    assert len(loaded) == 2
    assert loaded[0].content == "Hello"
    assert store.get_latest_session(tmp_path).id == sid
    store.delete_session(sid)
    assert store.get_latest_session(tmp_path) is None


def test_discover_and_load_skills(tmp_path: Path) -> None:
    skill_dir = tmp_path / ".devagent" / "skills" / "my-skill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("# My Skill\nAlways write tests.", encoding="utf-8")
    skills = discover_skills(tmp_path)
    assert any(s.name == "my-skill" for s in skills)
    s = next(s for s in skills if s.name == "my-skill")
    assert "Always write tests." in load_skill(s)


async def test_specialist_subagent_scoped(tmp_path: Path) -> None:
    provider = MockProvider(responses=[LLMResponse(content="Explored repo.", finish_reason="stop")])
    reg = build_default_registry()
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))
    res = await run_specialist("explorer", "Summarize structure", provider, reg, ctx)
    assert "Explored repo." in res.final_text
