"""Code and project intelligence tools."""

from __future__ import annotations

import ast
import json
import os
import re
from pathlib import Path

from pydantic import BaseModel

from opencode.security.boundaries import resolve_workspace_path
from opencode.security.permissions import PermissionCategory
from opencode.tools.base import BaseTool, ToolContext, ToolOutput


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
        text = p.read_text(encoding="utf-8", errors="replace")
        imports: list[str] = []
        if p.suffix == ".py":
            tree = ast.parse(text)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imports.extend(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imports.append(node.module)
        elif p.suffix in {".js", ".jsx", ".ts", ".tsx"}:
            imports.extend(re.findall(r"""from\s+['"]([^'"]+)['"]""", text))
            imports.extend(re.findall(r"""require\(\s*['"]([^'"]+)['"]\s*\)""", text))
        elif p.suffix == ".go":
            imports.extend(re.findall(r"""^\s*(?:import\s+)?"([^"]+)"\s*$""", text, re.MULTILINE))
        elif p.suffix == ".rs":
            imports.extend(re.findall(r"""^\s*use\s+([^;]+);""", text, re.MULTILINE))
        return ToolOutput(content="\n".join(sorted(set(imports))) or "(no imports)")


class InspectSymbolsTool(BaseTool):
    name = "inspect_symbols"
    description = "List classes, structs, and functions defined in a source file."
    args_schema = PathArgs
    permission = PermissionCategory.READ
    read_only = True

    async def run(self, args: PathArgs, ctx: ToolContext) -> ToolOutput:
        p = resolve_workspace_path(ctx.workspace, args.path)
        if not p.is_file():
            return ToolOutput(content=f"File not found: {args.path}", is_error=True)
        text = p.read_text(encoding="utf-8", errors="replace")
        symbols: list[str] = []
        if p.suffix == ".py":
            tree = ast.parse(text)
            for node in tree.body:
                if isinstance(node, ast.ClassDef):
                    symbols.append(f"class {node.name} (L{node.lineno})")
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    symbols.append(f"def {node.name} (L{node.lineno})")
        else:
            pat = re.compile(
                r"^\s*(?:export\s+)?(?:async\s+)?(?:function|class|interface|type|fn|struct|enum|func)\s+([A-Za-z_][A-Za-z0-9_]*)"
            )
            for idx, line in enumerate(text.splitlines(), start=1):
                m = pat.match(line)
                if m:
                    symbols.append(f"{m.group(1)} (L{idx})")
        return ToolOutput(content="\n".join(symbols) if symbols else "(no top-level symbols)")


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


class InspectConfigurationTool(BaseTool):
    name = "inspect_configuration"
    description = "Discover project instruction and config files (AGENTS.md, CLAUDE.md, etc.)."
    args_schema = EmptyArgs
    permission = PermissionCategory.READ
    read_only = True

    async def run(self, args: EmptyArgs, ctx: ToolContext) -> ToolOutput:
        found: list[str] = []
        for name in ("AGENTS.md", "CLAUDE.md", "GEMINI.md", "README.md", ".opencode/config.yaml"):
            if (ctx.workspace / name).is_file():
                found.append(name)
        return ToolOutput(content="\n".join(found) if found else "No instruction/config files found.")
