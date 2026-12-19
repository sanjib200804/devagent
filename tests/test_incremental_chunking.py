"""Tests for AST symbol and overlapping line chunking in IncrementalCodeIndex."""

from pathlib import Path

from devagent.context.manager import IncrementalCodeIndex


def test_python_ast_chunking_finds_symbol_past_8kb(tmp_path: Path) -> None:
    filler = "\n".join(f"def helper_{i}():\n    return '{'x' * 60}_{i}'" for i in range(180))
    content = f"{filler}\n\ndef deep_needle_target():\n    return 'found_deep'\n"
    assert len(content) > 12_000
    (tmp_path / "big.py").write_text(content, encoding="utf-8")

    idx = IncrementalCodeIndex(tmp_path)
    idx.refresh()

    chunks = idx.search_chunks("deep_needle_target")
    assert chunks
    path, start_line, end_line, snippet = chunks[0]
    assert path == "big.py"
    assert start_line > 300
    assert end_line >= start_line
    assert "deep_needle_target" in snippet
    assert idx.search("deep_needle_target") == ["big.py"]


def test_js_overlapping_line_chunking_finds_symbol_past_8kb(tmp_path: Path) -> None:
    filler = "\n".join(f"export function pad{i}() {{ return '{'y' * 60}_{i}'; }}" for i in range(180))
    content = f"{filler}\nexport function bottomSecretHandler() {{ return 'ok'; }}\n"
    assert len(content) > 12_000
    (tmp_path / "bundle.js").write_text(content, encoding="utf-8")

    idx = IncrementalCodeIndex(tmp_path)
    idx.refresh()

    chunks = idx.search_chunks("bottomSecretHandler")
    assert chunks
    path, start_line, end_line, snippet = chunks[0]
    assert path == "bundle.js"
    assert start_line > 100
    assert end_line >= start_line
    assert "bottomSecretHandler" in snippet
