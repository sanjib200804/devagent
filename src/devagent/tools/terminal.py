"""Real terminal execution tools with safety validation and timeout enforcement."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, PrivateAttr, field_validator

from devagent.security.boundaries import resolve_workspace_path, validate_command
from devagent.security.os_sandbox import is_sandbox_supported, wrap_sandboxed_command
from devagent.security.permissions import PermissionCategory
from devagent.security.processes import process_options, terminate_process_tree
from devagent.tools.base import BaseTool, ToolContext, ToolOutput


def _shell_argv(command: str) -> list[str]:
    """Return platform-appropriate shell argv matching the agent system prompt."""
    if sys.platform == "win32":
        return [
            shutil.which("pwsh") or shutil.which("powershell") or "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            command,
        ]
    return ["sh", "-c", command]


def _noninteractive_env() -> dict[str, str]:
    """Build process environment with non-interactive defaults for CLI tools."""
    env = os.environ.copy()
    env.setdefault("CI", "1")
    env.setdefault("npm_config_yes", "true")
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    return env


def _shell_label() -> str:
    """Human-readable label for the active host shell."""
    if sys.platform == "win32":
        pwsh = shutil.which("pwsh")
        return f"PowerShell 7 ({pwsh})" if pwsh else "Windows PowerShell 5.1"
    return "POSIX sh"


def shell_guidance() -> str:
    label = _shell_label()
    if sys.platform != "win32":
        return f"Host shell is {label}."
    return (
        f"Host shell is {label}. Submit PowerShell commands directly. "
        "Each command starts at the workspace root. For a build inside an existing project use "
        "Set-Location -LiteralPath 'project-folder' -ErrorAction Stop; npm run build. "
        "Use this form on both versions. Windows PowerShell 5.1 rejects && and ||. "
        "For the last 20 lines use 2>&1 | Select-Object -Last 20 instead of tail. "
        "Use Select-Object -First 20 for head and Get-Command for which. "
        "Quote paths containing spaces or parentheses with single quotes. "
        "Use file tools for listing, reading and searching files."
    )


# Ignore literal text, escaped characters and comments when checking shell operators.
_POWERSHELL_LITERALS = re.compile(
    r"""'(?:[^']|'')*'|"(?:`.|[^"`])*"|`.|<#[\s\S]*?#>|(?<!\S)#[^\r\n]*"""
)


_LOCATION_CHANGE = re.compile(r"(?i)(?:^|[;{}\r\n|&])\s*(?:cd|chdir|sl|set-location|push-location|pushd)\b")
_DIRECTORY_COMMAND = re.compile(r"(?i)(?:^|[;{}\r\n|&])\s*(?:&\s*)?(?:mkdir|md|new-item)\b")


def _powershell_hint(command: str) -> str | None:
    syntax = _POWERSHELL_LITERALS.sub(" ", command)
    hints = []
    if re.search(r"&&|\|\|", syntax) and not shutil.which("pwsh"):
        hints.append(
            "Windows PowerShell 5.1 rejects && and ||. For a directory change use "
            "Set-Location -LiteralPath 'project-folder' -ErrorAction Stop; <command>. "
            "For conditional execution use if ($?) or if (-not $?)."
        )
    pipeline = re.search(r"\|\s*(tail|head)(?=\s|$)(?:\s+-(?:n\s*)?(\d+))?", syntax, re.IGNORECASE)
    if pipeline and not shutil.which(pipeline[1]):
        direction = "Last" if pipeline[1].lower() == "tail" else "First"
        count = pipeline[2] or "10"
        hints.append(
            f"Use | Select-Object -{direction} {count} for PowerShell output. "
            "For native commands preserve the exit code with ; exit $LASTEXITCODE."
        )
    return " ".join(hints) or None


async def _run_shell(
    command: str,
    cwd: Path,
    timeout: float = 60.0,
    sandbox_mode: str = "workspace-write",
) -> tuple[int, str]:
    ok, reason = validate_command(command)
    if not ok:
        return 1, reason

    if sandbox_mode != "danger-full-access" and is_sandbox_supported():
        argv = wrap_sandboxed_command(command, cwd, sandbox_mode=sandbox_mode)
    else:
        argv = _shell_argv(command)
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=str(cwd),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env=_noninteractive_env(),
        **process_options(),
    )
    try:
        stdout_bytes, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError:
        await terminate_process_tree(proc)
        return 124, f"Command timed out after {timeout}s."
    except asyncio.CancelledError:
        await terminate_process_tree(proc)
        raise
    output = stdout_bytes.decode("utf-8", errors="replace") if stdout_bytes else ""
    return proc.returncode or 0, output


def _python_command(*args: str) -> str:
    """Quote an interpreter invocation for the shell actually used on this host."""
    argv = [sys.executable, *args]
    if sys.platform == "win32":
        return "& " + " ".join("'" + arg.replace("'", "''") + "'" for arg in argv)
    return shlex.join(argv)


def default_check_command(ctx: ToolContext, kind: str, *, project: Path | None = None) -> str:
    configured = getattr(ctx, f"{kind}_command", None)
    if configured:
        return configured
    project = project or ctx.workspace
    manifest = project / "package.json"
    if manifest.is_file():
        data = json.loads(manifest.read_text(encoding="utf-8"))
        scripts = data.get("scripts", {})
        script = "type-check" if kind == "typecheck" and "type-check" in scripts else kind
        if script not in scripts:
            raise ValueError(f"No '{script}' script in package.json. Configure {kind}_command in user config.")
        runner = "pnpm" if (project / "pnpm-lock.yaml").exists() else "yarn" if (project / "yarn.lock").exists() else "npm"
        return f"{runner} run {script}"
    if (project / "Cargo.toml").exists():
        return {"test": "cargo test", "lint": "cargo clippy", "typecheck": "cargo check"}[kind]
    if (project / "go.mod").exists():
        return "go test ./..." if kind == "test" else "go vet ./..."
    return {"test": _python_command("-m", "pytest", "-q"),
            "lint": _python_command("-m", "ruff", "check", "."),
            "typecheck": _python_command("-m", "mypy", ".")}[kind]


class CommandArgs(BaseModel):
    command: str
    timeout: float = Field(default=60.0, gt=0, le=300)

    @field_validator("timeout", mode="before")
    @classmethod
    def _normalize_timeout(cls, v: object) -> float:
        val = float(v)  # type: ignore[arg-type]
        if val > 300:
            val = val / 1000.0 if val >= 1000 else 300.0
        return min(max(val, 1.0), 300.0)


class ShellTool(BaseTool):
    def preflight(self, args: Any, ctx: ToolContext) -> ToolOutput | None:
        if args.command and sys.platform == "win32":
            hint = _powershell_hint(args.command)
            if hint:
                return ToolOutput(content=hint, is_error=True, metadata={"retry_with": self.name})
        return None


class ExecuteCommandTool(ShellTool):
    name = "execute_command"
    description = (
        "Execute a non-interactive shell command in the workspace (stdin is closed; CI=1, npm_config_yes=true). "
        "Do NOT use this for listing files, reading files, searching text, or writing files — "
        "use list_directory, read_file, search_files, search_content, write_file, edit_file, or apply_patch instead. "
        "For a new root project, run the scaffolder from the workspace root with its folder name. "
        "On Windows use PowerShell, e.g. Set-Location -LiteralPath 'project-folder' -ErrorAction Stop; npm run build. "
        "Avoid && and || on PowerShell 5.1. Use | Select-Object -Last 20 instead of | tail -20. "
        "Reserve this for builds, package installs, tests, git, or one-shot toolchain checks (e.g. 'node -v; npm -v')."
    )
    args_schema = CommandArgs
    permission = PermissionCategory.EXECUTION
    read_only = False
    timeout_seconds = 305.0

    def preflight(self, args: CommandArgs, ctx: ToolContext) -> ToolOutput | None:
        command = args.command.strip()
        if sys.platform == "win32":
            syntax = _POWERSHELL_LITERALS.sub(" ", command)
            change = _LOCATION_CHANGE.search(syntax)
            if change and _DIRECTORY_COMMAND.search(syntax, change.end()):
                target = ctx.root_folder or "folder-name"
                return ToolOutput(
                    content="Changing location makes relative folders resolve inside that directory. "
                    f"For a folder at the workspace root use create_directory(path='{target}'). "
                    "For a nested folder pass its full workspace-relative path. Use list_directory to inspect it.",
                    is_error=True, metadata={"retry_with": "create_directory"},
                )
        match = re.match(r"^(?:&\s*)?([A-Za-z][\w.-]*)\b", command)
        executable = match.group(1).casefold().removesuffix(".exe") if match else ""
        replacements = {
            "ls": "list_directory", "dir": "list_directory", "get-childitem": "list_directory",
            "mkdir": "create_directory", "md": "create_directory", "new-item": "create_directory",
            "cat": "read_file", "get-content": "read_file", "head": "read_file", "tail": "read_file",
            "grep": "search_content", "rg": "search_content", "findstr": "search_content",
        }
        if executable in replacements and not re.fullmatch(r"\S+\s+--(?:version|help)", command):
            replacement = replacements[executable]
            if executable == "new-item" and re.search(r"(?i)-ItemType\s+['\"]?File\b", command):
                replacement = "create_file"
            return ToolOutput(content=f"Use {replacement} instead of shell command '{executable}'. "
                              "Pass a workspace-relative path such as 'src' or 'src/components'; "
                              "file tools accept spaces and parentheses literally. "
                              "write_file creates parent directories automatically. Do not retry using shell aliases.",
                              is_error=True, metadata={"retry_with": replacement})
        if (sys.platform == "win32" and executable in {"powershell", "pwsh"}
                and not re.search(r"(?i)(?:^|\s)-(?:file|version)(?:\s|$)", command)):
            return ToolOutput(content="execute_command already runs PowerShell. Do not wrap commands in another "
                              "powershell/pwsh process. Use list_directory or create_directory for file operations; "
                              "submit build/test commands directly, with paths containing spaces enclosed in single quotes.",
                              is_error=True, metadata={"retry_with": "execute_command"})
        if sys.platform == "win32" and re.search(r"[\s()]", str(ctx.workspace)):
            unquoted = re.sub(r"'(?:[^']|'')*'|\"(?:`.|[^\"`])*\"", "", command)
            if str(ctx.workspace).casefold() in unquoted.casefold():
                return ToolOutput(content="Unquoted workspace path in PowerShell command. Use a quoted relative path "
                                  "or enclose the absolute path in single quotes, escaping a literal quote as two single quotes.",
                                  is_error=True, metadata={"retry_with": "execute_command"})
        ok, reason = validate_command(command)
        if not ok:
            return ToolOutput(content=reason, is_error=True)
        return super().preflight(args, ctx)

    async def run(self, args: CommandArgs, ctx: ToolContext) -> ToolOutput:
        code, out = await _run_shell(
            args.command,
            ctx.workspace,
            args.timeout,
            sandbox_mode=ctx.permissions.sandbox_mode,
        )
        return ToolOutput(
            content=f"[exit_code={code}]\n{out}".strip(),
            is_error=(code != 0),
        )


class PythonArgs(BaseModel):
    code: str


class ExecutePythonTool(BaseTool):
    name = "execute_python"
    description = "Execute a Python snippet using the current interpreter."
    args_schema = PythonArgs
    permission = PermissionCategory.EXECUTION
    read_only = False

    async def run(self, args: PythonArgs, ctx: ToolContext) -> ToolOutput:
        if ctx.permissions.sandbox_mode != "danger-full-access" and is_sandbox_supported():
            py_cmd = shlex.join([sys.executable, "-c", args.code])
            argv = wrap_sandboxed_command(py_cmd, ctx.workspace, sandbox_mode=ctx.permissions.sandbox_mode)
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=str(ctx.workspace),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                stdin=asyncio.subprocess.DEVNULL,
                **process_options(),
            )
        else:
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                "-c",
                args.code,
                cwd=str(ctx.workspace),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                stdin=asyncio.subprocess.DEVNULL,
                **process_options(),
            )
        try:
            stdout_bytes, _ = await asyncio.wait_for(proc.communicate(), timeout=30.0)
        except TimeoutError:
            await terminate_process_tree(proc)
            return ToolOutput(content="[exit_code=124]\nPython snippet timed out after 30.0s.", is_error=True)
        except asyncio.CancelledError:
            await terminate_process_tree(proc)
            raise
        out = stdout_bytes.decode("utf-8", errors="replace") if stdout_bytes else ""
        code = proc.returncode or 0
        return ToolOutput(content=f"[exit_code={code}]\n{out}".strip(), is_error=(code != 0))


class OptionalCmdArgs(BaseModel):
    command: str | None = None


_PROJECT_MARKERS = ("package.json", "Cargo.toml", "go.mod", "pyproject.toml", "pytest.ini", "setup.py", "setup.cfg")


def _test_projects(ctx: ToolContext) -> list[Path]:
    """Find the closest project for each edit, bounded by the workspace."""
    root = ctx.workspace.resolve()
    projects: set[Path] = set()
    for path in ctx.edited_files:
        for directory in path.parents:
            if any((directory / name).is_file() for name in _PROJECT_MARKERS):
                projects.add(directory)
                break
            if directory == root:
                break
    if projects:
        return sorted(projects)
    if any((root / name).is_file() for name in _PROJECT_MARKERS) or any(root.glob("*.py")):
        return [root]
    # A newly scaffolded project may have been created by a shell command.
    children = [
        child for child in root.iterdir()
        if child.is_dir() and not child.is_symlink() and not child.name.startswith(".")
        and child.name not in {"node_modules", "venv", "__pycache__"}
        and any((child / name).is_file() for name in _PROJECT_MARKERS)
    ]
    if len(children) == 1:
        return children
    if children:
        raise ValueError("Multiple projects found. Specify the test command and project folder explicitly.")
    return [root]


class TestArgs(OptionalCmdArgs):
    # Keep the exact commands and working directories shown for approval.
    _checks: list[tuple[Path, str]] = PrivateAttr(default_factory=list)

    def checks(self, ctx: ToolContext) -> list[tuple[Path, str]]:
        if self._checks:
            return self._checks
        if self.command or ctx.test_command:
            return [(ctx.workspace.resolve(), self.command or ctx.test_command or "")]
        return [(project, default_check_command(ctx, "test", project=project)) for project in _test_projects(ctx)]


class ExecuteTestsTool(ShellTool):
    name = "execute_tests"
    description = (
        "Verify edited projects. Omit command to detect their test scripts and working directories. "
        "Custom commands run from the workspace root."
    )
    args_schema = TestArgs
    permission = PermissionCategory.EXECUTION
    read_only = False
    timeout_seconds = 125.0

    def preflight(self, args: TestArgs, ctx: ToolContext) -> ToolOutput | None:
        try:
            args._checks = args.checks(ctx)
        except (OSError, ValueError) as exc:
            return ToolOutput(content=str(exc), is_error=True, metadata={"verification_blocked": True})
        return super().preflight(args, ctx)

    async def run(self, args: TestArgs, ctx: ToolContext) -> ToolOutput:
        results = []
        failed = False
        for project, cmd in args.checks(ctx):
            code, out = await _run_shell(
                cmd, project, timeout=120.0, sandbox_mode=ctx.permissions.sandbox_mode
            )
            label = project.relative_to(ctx.workspace.resolve()).as_posix()
            results.append(f"[{label}] {cmd}\n[exit_code={code}]\n{out}".strip())
            failed |= code != 0
        return ToolOutput(content="\n".join(results), is_error=failed)


class ExecuteLinterTool(ShellTool):
    name = "execute_linter"
    description = "Run the project's linter (defaults to ruff check)."
    args_schema = OptionalCmdArgs
    permission = PermissionCategory.EXECUTION
    read_only = False
    timeout_seconds = 65.0

    async def run(self, args: OptionalCmdArgs, ctx: ToolContext) -> ToolOutput:
        cmd = args.command or default_check_command(ctx, "lint")
        code, out = await _run_shell(
            cmd, ctx.workspace, timeout=60.0, sandbox_mode=ctx.permissions.sandbox_mode
        )
        return ToolOutput(content=f"[exit_code={code}]\n{out}".strip(), is_error=(code != 0))


class ExecuteTypecheckTool(ShellTool):
    name = "execute_typecheck"
    description = "Run static type checking (e.g. mypy or pyright)."
    args_schema = OptionalCmdArgs
    permission = PermissionCategory.EXECUTION
    read_only = False
    timeout_seconds = 95.0

    async def run(self, args: OptionalCmdArgs, ctx: ToolContext) -> ToolOutput:
        cmd = args.command or default_check_command(ctx, "typecheck")
        code, out = await _run_shell(
            cmd, ctx.workspace, timeout=90.0, sandbox_mode=ctx.permissions.sandbox_mode
        )
        return ToolOutput(content=f"[exit_code={code}]\n{out}".strip(), is_error=(code != 0))


class ExecuteBuildTool(ShellTool):
    name = "execute_build"
    description = "Run the project's build command."
    args_schema = CommandArgs
    permission = PermissionCategory.EXECUTION
    read_only = False
    timeout_seconds = 305.0

    async def run(self, args: CommandArgs, ctx: ToolContext) -> ToolOutput:
        code, out = await _run_shell(
            args.command, ctx.workspace, args.timeout, sandbox_mode=ctx.permissions.sandbox_mode
        )
        return ToolOutput(content=f"[exit_code={code}]\n{out}".strip(), is_error=(code != 0))


class StartBackgroundProcessTool(ShellTool):
    name = "start_background_process"
    description = "Start a long-running command (e.g. dev server) in the background and return its PID."
    args_schema = CommandArgs
    permission = PermissionCategory.EXECUTION
    read_only = False

    async def run(self, args: CommandArgs, ctx: ToolContext) -> ToolOutput:
        ok, reason = validate_command(args.command)
        if not ok:
            return ToolOutput(content=reason, is_error=True)
        if ctx.permissions.sandbox_mode != "danger-full-access" and is_sandbox_supported():
            argv = wrap_sandboxed_command(
                args.command, ctx.workspace, sandbox_mode=ctx.permissions.sandbox_mode
            )
        else:
            argv = _shell_argv(args.command)
        log_path = resolve_workspace_path(ctx.workspace, f".devagent/processes/{uuid.uuid4().hex[:12]}.log")
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("wb") as log:
            proc = subprocess.Popen(
                argv,
                cwd=str(ctx.workspace),
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                env=_noninteractive_env(),
                text=True,
                **process_options(),
            )
        ctx.processes[proc.pid] = proc
        ctx.process_logs[proc.pid] = log_path
        return ToolOutput(content=f"Started background process PID={proc.pid} ({args.command}); log={log_path.relative_to(ctx.workspace)}")


class PidArgs(BaseModel):
    pid: int


class InspectProcessTool(BaseTool):
    name = "inspect_process"
    description = "Inspect a tracked background process by PID."
    args_schema = PidArgs
    permission = PermissionCategory.READ
    read_only = True

    async def run(self, args: PidArgs, ctx: ToolContext) -> ToolOutput:
        proc = ctx.processes.get(args.pid)
        if proc is None:
            return ToolOutput(content=f"No tracked process with PID {args.pid}.", is_error=True)
        poll = proc.poll()
        status = "running" if poll is None else f"exited ({poll})"
        tail = ""
        log_path = ctx.process_logs.get(args.pid)
        if log_path is not None and log_path.is_file():
            with log_path.open("rb") as log:
                log.seek(max(0, log_path.stat().st_size - 8000))
                tail = "\nRecent output:\n" + log.read(8000).decode("utf-8", errors="replace")
        return ToolOutput(content=f"PID {args.pid}: {status}{tail}")


class TerminateProcessTool(BaseTool):
    name = "terminate_process"
    description = "Terminate a tracked background process by PID."
    args_schema = PidArgs
    permission = PermissionCategory.EXECUTION
    read_only = False

    async def run(self, args: PidArgs, ctx: ToolContext) -> ToolOutput:
        proc = ctx.processes.get(args.pid)
        if proc is None:
            return ToolOutput(content=f"No tracked process with PID {args.pid}.", is_error=True)
        if proc.poll() is not None:
            ctx.processes.pop(args.pid, None)
            return ToolOutput(content=f"PID {args.pid} already exited.")
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        else:
            try:
                if os.getpgid(proc.pid) == proc.pid:
                    os.killpg(proc.pid, 15)
                else:
                    proc.terminate()
            except OSError:
                proc.terminate()
        ctx.processes.pop(args.pid, None)
        return ToolOutput(content=f"Terminated PID {args.pid}.")
