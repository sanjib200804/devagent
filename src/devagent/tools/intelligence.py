"""Code and project intelligence tools."""

from __future__ import annotations

import json
import os
from pathlib import Path

from pydantic import BaseModel

from devagent.security.boundaries import resolve_workspace_path
from devagent.security.permissions import PermissionCategory
from devagent.tools.base import BaseTool, ToolContext, ToolOutput
from devagent.tools.parser import get_parser_registry


class EmptyArgs(BaseModel):
    pass


class PathArgs(BaseModel):
    path: str


def _detect_ecosystem(workspace: Path) -> list[str]:
    found: list[str] = []
    if (workspace / "pyproject.toml").exists() or (workspace / "requirements.txt").exists():
        found.append("python")
    if (workspace / "package.json").exists():
        found.append("javascript/node")
    if (workspace / "tsconfig.json").exists():
        found.append("typescript")
    if (workspace / "Cargo.toml").exists():
        found.append("rust")
    if (workspace / "go.mod").exists():
        found.append("go")
    if (workspace / "pom.xml").exists() or (workspace / "build.gradle").exists():
        found.append("java")
    if (workspace / "CMakeLists.txt").exists():
        found.append("cpp")
    return found or ["unknown"]


class DetectProjectTypeTool(BaseTool):
    name = "detect_project_type"
    description = "Detect programming languages and ecosystems in the workspace."
    args_schema = EmptyArgs
    permission = PermissionCategory.READ
    read_only = True

    async def run(self, args: EmptyArgs, ctx: ToolContext) -> ToolOutput:
        return ToolOutput(content=", ".join(_detect_ecosystem(ctx.workspace)))


class DetectFrameworkTool(BaseTool):
    name = "detect_framework"
    description = "Detect web or application frameworks used in the workspace."
    args_schema = EmptyArgs
    permission = PermissionCategory.READ
    read_only = True

    async def run(self, args: EmptyArgs, ctx: ToolContext) -> ToolOutput:
        frameworks: list[str] = []
        pkg = ctx.workspace / "package.json"
        if pkg.is_file():
            try:
                deps = json.loads(pkg.read_text(encoding="utf-8")).get("dependencies", {})
                for fw in ("next", "react", "vue", "svelte", "express", "fastify"):
                    if fw in deps:
                        frameworks.append(fw)
            except Exception:
                pass
        pyproj = ctx.workspace / "pyproject.toml"
        if pyproj.is_file():
            txt = pyproj.read_text(encoding="utf-8", errors="ignore").lower()
            for fw in ("fastapi", "django", "flask", "typer", "pytest"):
                if fw in txt:
                    frameworks.append(fw)
        return ToolOutput(content=", ".join(frameworks) if frameworks else "none detected")


class InspectDependenciesTool(BaseTool):
    name = "inspect_dependencies"
    description = "Inspect project dependency manifests."
    args_schema = EmptyArgs
    permission = PermissionCategory.READ
    read_only = True

    async def run(self, args: EmptyArgs, ctx: ToolContext) -> ToolOutput:
        sections: list[str] = []
        for fname in ("pyproject.toml", "requirements.txt", "package.json"):
            fp = ctx.workspace / fname
            if fp.is_file():
                sections.append(f"=== {fname} ===\n{fp.read_text(encoding='utf-8', errors='replace')[:3000]}")
        return ToolOutput(content="\n\n".join(sections) if sections else "No dependency files found.")


class InspectImportsTool(BaseTool):
    name = "inspect_imports"
    description = "Inspect imports in a source file (Python, JS/TS, Go, Rust)."
    args_schema = PathArgs
    permission = PermissionCategory.READ
    read_only = True

    async def run(self, args: PathArgs, ctx: ToolContext) -> ToolOutput:
        p = resolve_workspace_path(ctx.workspace, args.path)
        if not p.is_file():
            return ToolOutput(content=f"File not found: {args.path}", is_error=True)
        parsed = get_parser_registry().parse_file(p)
        imports = sorted({imp.source for imp in parsed.imports})
        return ToolOutput(content="\n".join(imports) if imports else "(no imports)")


class InspectSymbolsTool(BaseTool):
    name = "inspect_symbols"
    description = "List classes, structs, interfaces, and functions defined in a source file."
    args_schema = PathArgs
    permission = PermissionCategory.READ
    read_only = True

    async def run(self, args: PathArgs, ctx: ToolContext) -> ToolOutput:
        p = resolve_workspace_path(ctx.workspace, args.path)
        if not p.is_file():
            return ToolOutput(content=f"File not found: {args.path}", is_error=True)
        parsed = get_parser_registry().parse_file(p)
        lines: list[str] = []
        for sym in parsed.symbols:
            exp = "export " if sym.exported else ""
            scope = f"{sym.parent_scope}." if sym.parent_scope else ""
            lines.append(f"{exp}{sym.kind} {scope}{sym.name} (L{sym.start_line}-L{sym.end_line})")
        return ToolOutput(content="\n".join(lines) if lines else "(no top-level symbols)")


class InspectProjectStructureTool(BaseTool):
    name = "inspect_project_structure"
    description = "Return a compact directory tree of the workspace."
    args_schema = EmptyArgs
    permission = PermissionCategory.READ
    read_only = True

    async def run(self, args: EmptyArgs, ctx: ToolContext) -> ToolOutput:
        lines: list[str] = []
        ws = ctx.workspace.resolve()
        for dirpath, dirnames, filenames in os.walk(ws):
            dirnames[:] = sorted(
                d for d in dirnames if d not in {".git", ".venv", "node_modules", "__pycache__"}
            )
            rel = Path(dirpath).relative_to(ws)
            depth = 0 if str(rel) == "." else len(rel.parts)
            if depth > 3:
                dirnames[:] = []
                continue
            indent = "  " * depth
            if str(rel) != ".":
                lines.append(f"{indent}{rel.name}/")
            for f in sorted(filenames)[:30]:
                lines.append(f"{indent}  {f}")
            if len(lines) >= 200:
                break
        return ToolOutput(content="\n".join(lines))


class FindReferencesArgs(BaseModel):
    symbol: str


class FindReferencesTool(BaseTool):
    name = "find_references"
    description = "Find references to a symbol across workspace source files."
    args_schema = FindReferencesArgs
    permission = PermissionCategory.READ
    read_only = True

    async def run(self, args: FindReferencesArgs, ctx: ToolContext) -> ToolOutput:
        hits: list[str] = []
        ws = ctx.workspace.resolve()
        for dirpath, dirnames, filenames in os.walk(ws):
            dirnames[:] = [
                d for d in dirnames if d not in {".git", ".venv", "node_modules", "__pycache__"}
            ]
            for fname in filenames:
                fp = Path(dirpath) / fname
                if fp.suffix not in {".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs"}:
                    continue
                try:
                    text = fp.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                for idx, line in enumerate(text.splitlines(), start=1):
                    if args.symbol in line:
                        rel = fp.relative_to(ws)
                        hits.append(f"{rel}:{idx}: {line.strip()[:140]}")
                        if len(hits) >= 100:
                            return ToolOutput(content="\n".join(hits))
        return ToolOutput(content="\n".join(hits) if hits else "No references found.")


class BuildRepoMapTool(BaseTool):
    name = "build_repo_map"
    description = "Build a concise map of entry points, test files, and key source modules."
    args_schema = EmptyArgs
    permission = PermissionCategory.READ
    read_only = True

    async def run(self, args: EmptyArgs, ctx: ToolContext) -> ToolOutput:
        ws = ctx.workspace.resolve()
        entry_points: list[str] = []
        tests: list[str] = []
        modules: list[str] = []
        for dirpath, dirnames, filenames in os.walk(ws):
            dirnames[:] = sorted(
                d for d in dirnames if d not in {".git", ".venv", "node_modules", "__pycache__"}
            )
            for fname in sorted(filenames):
                fp = Path(dirpath) / fname
                rel = str(fp.relative_to(ws))
                if fname in {"main.py", "app.py", "cli.py", "index.ts", "index.js", "main.go", "main.rs"}:
                    entry_points.append(rel)
                elif "test" in rel.lower():
                    tests.append(rel)
                elif fp.suffix in {".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs"}:
                    modules.append(rel)
        sections = [
            f"Entry points ({len(entry_points)}): {', '.join(entry_points[:10]) or 'none'}",
            f"Tests ({len(tests)}): {', '.join(tests[:15]) or 'none'}",
            f"Source modules ({len(modules)}): {', '.join(modules[:25]) or 'none'}",
        ]
        return ToolOutput(content="\n".join(sections))


class InspectConfigurationTool(BaseTool):
    name = "inspect_configuration"
    description = "Discover project instruction and config files (AGENTS.md, CLAUDE.md, etc.)."
    args_schema = EmptyArgs
    permission = PermissionCategory.READ
    read_only = True

    async def run(self, args: EmptyArgs, ctx: ToolContext) -> ToolOutput:
        found: list[str] = []
        for name in ("AGENTS.md", "CLAUDE.md", "GEMINI.md", "README.md", ".devagent/config.yaml"):
            if (ctx.workspace / name).is_file():
                found.append(name)
        return ToolOutput(content="\n".join(found) if found else "No instruction/config files found.")


def analyze_impact(workspace: Path, symbol: str) -> list[str]:
    """Return workspace-relative file paths that reference `symbol` across source and test files."""
    if not symbol or not symbol.strip():
        return []
    ws = workspace.resolve()
    impacted: list[str] = []
    for dirpath, dirnames, filenames in os.walk(ws):
        dirnames[:] = [
            d for d in dirnames if d not in {".git", ".venv", "node_modules", "__pycache__"}
        ]
        for fname in filenames:
            fp = Path(dirpath) / fname
            if fp.suffix in {".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs"}:
                try:
                    text = fp.read_text(encoding="utf-8", errors="ignore")
                    if symbol in text:
                        impacted.append(str(fp.relative_to(ws)))
                except OSError:
                    continue
    return sorted(impacted)
