from pathlib import Path

from devagent.hooks.runner import HookRunner


async def test_hook_runner_executes_post_edit(tmp_path: Path) -> None:
    hooks_dir = tmp_path / ".devagent"
    hooks_dir.mkdir()
    (hooks_dir / "hooks.yaml").write_text(
        "post_edit:\n  - echo hook-ran\n",
        encoding="utf-8",
    )
    runner = HookRunner(tmp_path, trust_workspace=True)
    results = await runner.run_event("post_edit")
    assert len(results) == 1
    assert results[0][0] == 0
    assert "hook-ran" in results[0][1]
