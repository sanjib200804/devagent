from pathlib import Path

from devagent.providers.config import ModelConfig, load_config
from devagent.providers.litellm_adapter import MockProvider
from devagent.providers.registry import detect_capabilities, resolve_base_url, resolve_litellm_model
from devagent.providers.types import LLMResponse, Message, Role, ToolCall


def test_env_var_expansion(monkeypatch) -> None:
    monkeypatch.setenv("TEST_API_KEY", "secret-123")
    cfg = ModelConfig(provider="anthropic", model="claude-3-5-sonnet", api_key="${TEST_API_KEY}")
    assert cfg.api_key == "secret-123"


def test_load_config_from_workspace(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MY_KEY", "k-999")
    devagent_dir = tmp_path / ".devagent"
    devagent_dir.mkdir()
    (devagent_dir / "config.yaml").write_text(
        """
default_model: claude
models:
  claude:
    provider: anthropic
    model: claude-3-5-sonnet-20241022
    api_key: ${MY_KEY}
  local:
    provider: vllm
    model: qwen2.5-coder
""",
        encoding="utf-8",
    )
    cfg = load_config(tmp_path, trust_workspace=True)
    alias, model_cfg = cfg.get_model()
    assert alias == "claude"
    assert model_cfg.api_key == "k-999"
    assert resolve_litellm_model(model_cfg) == "anthropic/claude-3-5-sonnet-20241022"
    assert detect_capabilities(model_cfg).context_window == 200_000

    _, local_cfg = cfg.get_model("local")
    assert resolve_litellm_model(local_cfg) == "openai/qwen2.5-coder"
    assert resolve_base_url(local_cfg) == "http://localhost:8000/v1"


async def test_mock_provider_roundtrip() -> None:
    provider = MockProvider(
        responses=[
            LLMResponse(
                content=None,
                tool_calls=[ToolCall(id="1", name="read_file", arguments={"path": "a.py"})],
                finish_reason="tool_calls",
            ),
            LLMResponse(content="All good.", finish_reason="stop"),
        ]
    )
    r1 = await provider.complete([Message(role=Role.USER, content="hi")])
    assert len(r1.tool_calls) == 1
    assert r1.tool_calls[0].name == "read_file"
    r2 = await provider.complete([Message(role=Role.USER, content="next")])
    assert r2.content == "All good."
