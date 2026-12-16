"""Real terminal execution tools with safety validation and timeout enforcement."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path

from pydantic import BaseModel, Field, field_validator

from devagent.security.boundaries import validate_command
from devagent.security.permissions import PermissionCategory
from devagent.tools.base import BaseTool, ToolContext, ToolOutput


async def _run_shell(command: str, cwd: Path, timeout: float = 60.0) -> tuple[int, str]:
    ok, reason = validate_command(command)
    if not ok:
        return 1, reason

    proc = await asyncio.create_subprocess_shell(
        command,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        stdout_bytes, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, f"Command timed out after {timeout}s."
    output = stdout_bytes.decode("utf-8", errors="replace") if stdout_bytes else ""
    return proc.returncode or 0, output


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


class ExecuteCommandTool(BaseTool):
    name = "execute_command"
    description = "Execute a shell command in the workspace."
    args_schema = CommandArgs
    permission = PermissionCategory.EXECUTION
    read_only = False

    async def run(self, args: CommandArgs, ctx: ToolContext) -> ToolOutput:
        code, out = await _run_shell(args.command, ctx.workspace, args.timeout)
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
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            args.code,
            cwd=str(ctx.workspace),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        stdout_bytes, _ = await asyncio.wait_for(proc.communicate(), timeout=30.0)
        out = stdout_bytes.decode("utf-8", errors="replace") if stdout_bytes else ""
        code = proc.returncode or 0
        return ToolOutput(content=f"[exit_code={code}]\n{out}".strip(), is_error=(code != 0))


class OptionalCmdArgs(BaseModel):
    command: str | None = None


class ExecuteTestsTool(BaseTool):
    name = "execute_tests"
    description = "Run the project's test suite (defaults to pytest)."
    args_schema = OptionalCmdArgs
    permission = PermissionCategory.EXECUTION
    read_only = False

    async def run(self, args: OptionalCmdArgs, ctx: ToolContext) -> ToolOutput:
        cmd = args.command or f'"{sys.executable}" -m pytest -q'
        code, out = await _run_shell(cmd, ctx.workspace, timeout=120.0)
        return ToolOutput(content=f"[exit_code={code}]\n{out}".strip(), is_error=(code != 0))


class ExecuteLinterTool(BaseTool):
    name = "execute_linter"
    description = "Run the project's linter (defaults to ruff check)."
    args_schema = OptionalCmdArgs
    permission = PermissionCategory.EXECUTION
    read_only = False

    async def run(self, args: OptionalCmdArgs, ctx: ToolContext) -> ToolOutput:
        cmd = args.command or f'"{sys.executable}" -m ruff check .'
        code, out = await _run_shell(cmd, ctx.workspace, timeout=60.0)
        return ToolOutput(content=f"[exit_code={code}]\n{out}".strip(), is_error=(code != 0))


class ExecuteTypecheckTool(BaseTool):
    name = "execute_typecheck"
    description = "Run static type checking (e.g. mypy or pyright)."
    args_schema = OptionalCmdArgs
    permission = PermissionCategory.EXECUTION
    read_only = False

    async def run(self, args: OptionalCmdArgs, ctx: ToolContext) -> ToolOutput:
        cmd = args.command or f'"{sys.executable}" -m mypy .'
        code, out = await _run_shell(cmd, ctx.workspace, timeout=90.0)
        return ToolOutput(content=f"[exit_code={code}]\n{out}".strip(), is_error=(code != 0))


class ExecuteBuildTool(BaseTool):
    name = "execute_build"
    description = "Run the project's build command."
    args_schema = CommandArgs
    permission = PermissionCategory.EXECUTION
    read_only = False

    async def run(self, args: CommandArgs, ctx: ToolContext) -> ToolOutput:
        code, out = await _run_shell(args.command, ctx.workspace, args.timeout)
        return ToolOutput(content=f"[exit_code={code}]\n{out}".strip(), is_error=(code != 0))


class StartBackgroundProcessTool(BaseTool):
    name = "start_background_process"
    description = "Start a long-running command (e.g. dev server) in the background and return its PID."
    args_schema = CommandArgs
    permission = PermissionCategory.EXECUTION
    read_only = False

    async def run(self, args: CommandArgs, ctx: ToolContext) -> ToolOutput:
        ok, reason = validate_command(args.command)
        if not ok:
            return ToolOutput(content=reason, is_error=True)
        proc = subprocess.Popen(
            args.command,
            shell=True,
            cwd=str(ctx.workspace),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        ctx.processes[proc.pid] = proc
        return ToolOutput(content=f"Started background process PID={proc.pid} ({args.command})")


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
        return ToolOutput(content=f"PID {args.pid}: {status}")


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
        proc.terminate()
        return ToolOutput(content=f"Terminated PID {args.pid}.")
