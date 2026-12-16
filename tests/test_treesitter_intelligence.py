from pathlib import Path

from devagent.security.permissions import PermissionManager
from devagent.tools import ToolContext, build_default_registry
from devagent.tools.parser import ParserRegistry


async def test_ts_tsx_imports_and_symbols(tmp_path: Path) -> None:
    (tmp_path / "widget.tsx").write_text(
        """
import type { Props } from './types';
import React from 'react';
export { helper } from './utils';
const mod = import('./lazy');

export interface WidgetProps<T> {
  value: T;
}

export type ID = string;

export enum Mode {
  Fast = 1,
}

export class Widget {
  render() {
    return <div />;
  }
}

export const useWidget = () => 42;
""",
        encoding="utf-8",
    )
    reg = build_default_registry()
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))

    imp = await reg.execute("inspect_imports", {"path": "widget.tsx"}, ctx)
    assert not imp.is_error
    for expected in ("./types", "react", "./utils", "./lazy"):
        assert expected in imp.content

    sym = await reg.execute("inspect_symbols", {"path": "widget.tsx"}, ctx)
    assert not sym.is_error
    for expected in ("WidgetProps", "ID", "Mode", "Widget", "Widget.render", "useWidget"):
        assert expected in sym.content


async def test_go_rust_and_malformed(tmp_path: Path) -> None:
    (tmp_path / "main.go").write_text(
        'package main\nimport "fmt"\ntype Config struct{}\nfunc Run() { fmt.Println("hi") }\n',
        encoding="utf-8",
    )
    (tmp_path / "lib.rs").write_text(
        "use std::collections::HashMap;\npub struct Store {}\npub fn init() {}\n",
        encoding="utf-8",
    )
    (tmp_path / "broken.ts").write_text(
        "export function ok() {}\nexport class Broken { \n",
        encoding="utf-8",
    )

    reg = build_default_registry()
    ctx = ToolContext(workspace=tmp_path, permissions=PermissionManager(auto_approve_all=True))

    go_imp = await reg.execute("inspect_imports", {"path": "main.go"}, ctx)
    go_sym = await reg.execute("inspect_symbols", {"path": "main.go"}, ctx)
    assert "fmt" in go_imp.content
    assert "Config" in go_sym.content
    assert "Run" in go_sym.content

    rs_imp = await reg.execute("inspect_imports", {"path": "lib.rs"}, ctx)
    rs_sym = await reg.execute("inspect_symbols", {"path": "lib.rs"}, ctx)
    assert "std::collections::HashMap" in rs_imp.content
    assert "Store" in rs_sym.content
    assert "init" in rs_sym.content

    broken_sym = await reg.execute("inspect_symbols", {"path": "broken.ts"}, ctx)
    assert not broken_sym.is_error
    assert "ok" in broken_sym.content


def test_parser_cache_hit(tmp_path: Path) -> None:
    p = tmp_path / "a.ts"
    p.write_text("export function foo() {}\n", encoding="utf-8")
    pr = ParserRegistry()
    r1 = pr.parse_file(p)
    r2 = pr.parse_file(p)
    assert r1 is r2
