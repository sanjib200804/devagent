"""Autonomous multi-step agent engine with Plan/Execution modes and loop detection."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum

from devagent.context.manager import ContextManager, discover_project_instructions, estimate_tokens
from devagent.engine.scheduler import ToolScheduler
from devagent.engine.tracer import ExecutionTracer
from devagent.hooks.runner import HookRunner
from devagent.memory.checkpoints import CheckpointManager
from devagent.providers.litellm_adapter import BaseProvider
from devagent.providers.types import Message, Role, TokenUsage, ToolCall
from devagent.security.boundaries import resolve_workspace_path
from devagent.tools.base import ToolContext, ToolRegistry, select_tools_for_prompt

_EDIT_TOOLS = frozenset(
    {
        "edit_file",
        "edit_file_lines",
        "write_file",
        "create_file",
        "delete_file",
        "apply_patch",
        "move_file",
    }
)


class AgentMode(StrEnum):
    EXECUTION = "execution"
    PLAN = "plan"


@dataclass
class AgentCallbacks:
    """Optional UI/logging callbacks for streaming progress."""

    on_text: Callable[[str], None] | None = None
    on_tool_start: Callable[[ToolCall], None] | None = None
    on_tool_end: Callable[[ToolCall, str, bool], None] | None = None
    on_status: Callable[[str], None] | None = None


@dataclass
class AgentResult:
    """Final result of an autonomous agent run."""

    final_text: str
    turns: int
    usage: TokenUsage = field(default_factory=TokenUsage)
    cancelled: bool = False


class AgentEngine:
    """Central autonomous coding agent runtime."""

    def __init__(
        self,
        provider: BaseProvider,
        registry: ToolRegistry,
        ctx: ToolContext,
        max_turns: int = 0,
        callbacks: AgentCallbacks | None = None,
        checkpoints: CheckpointManager | None = None,
        hooks: HookRunner | None = None,
        verify_on_edit: bool = False,
        max_budget_usd: float | None = None,
        auto_memory: bool = False,
        dynamic_tools: bool = True,
        tracer: ExecutionTracer | None = None,
        llm_compaction: bool = False,
        compaction_provider: BaseProvider | None = None,
    ) -> None:
        self.provider = provider
        self.registry = registry
        self.ctx = ctx
        self.max_turns = max_turns
        self.callbacks = callbacks or AgentCallbacks()
        self.checkpoints = checkpoints or CheckpointManager()
        self.hooks = hooks or HookRunner(ctx.workspace)
        self.verify_on_edit = verify_on_edit
        self.max_budget_usd = max_budget_usd
        self.auto_memory = auto_memory
        self.dynamic_tools = dynamic_tools
        self.tracer = tracer
        self.llm_compaction = llm_compaction
        self.compaction_provider = compaction_provider
        self.scheduler = ToolScheduler(registry)
        self.context_mgr = ContextManager(
            max_context_tokens=provider.capabilities.context_window,
            max_tool_output_chars=8_000,
        )
        self.history: list[Message] = []
        self.total_usage = TokenUsage()
        self.mode = AgentMode.EXECUTION
        self._cancel_event = asyncio.Event()

    def cancel(self) -> None:
        self._cancel_event.set()

    def _build_system_prompt(self) -> str:
        from devagent.tools.terminal import _shell_label

        instructions = discover_project_instructions(self.ctx.workspace)
        mode_note = (
            "PLAN MODE: Read-only. Analyze the codebase and return a concise, concrete "
            "implementation plan. Do NOT modify files or run mutating commands."
            if self.mode == AgentMode.PLAN
            else "EXECUTION MODE: Inspect once, plan briefly, implement directly, run tests/linters/builds, "
            "diagnose errors from actual output, and verify changes before concluding."
        )
        shell_desc = _shell_label()
        if sys.platform == "win32":
            shell_note = (
                f"Host shell is {shell_desc} (executed directly — do NOT wrap in 'powershell -Command'). "
                "Use PowerShell syntax: ';' to chain commands (NOT '&&' or '||' on 5.1); "
                "do NOT run POSIX commands like which, ls -la, head, tail, cat, grep, or find /."
            )
        else:
            shell_note = f"Host shell is {shell_desc}."

        snapshot_entries: list[str] = []
        try:
            for e in sorted(
                self.ctx.workspace.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())
            )[:40]:
                snapshot_entries.append(f"{e.name}/" if e.is_dir() else e.name)
        except OSError:
            pass
        ws_snapshot = ", ".join(snapshot_entries) if snapshot_entries else "(empty directory)"

        base = (
            f"You are devagent CLI, an autonomous coding agent operating in: {self.ctx.workspace}\n"
            f"Always identify yourself as devagent CLI. {mode_note}\n"
            f"Environment: {shell_note}\n"
            f"Workspace top-level entries: {ws_snapshot}\n"
            "Always use RELATIVE paths inside the workspace (e.g. '.', 'src/App.jsx'). Never invent or cd to unrelated external paths.\n"
            "Core Rules:\n"
            "- Tool hierarchy: ALWAYS use list_directory, read_file, search_files, search_content, write_file, edit_file, and apply_patch instead of shell equivalents (ls, dir, Get-ChildItem, cat, grep, find, echo >).\n"
            "- No redundant discovery: the top-level workspace snapshot is already above; do NOT re-list '.' or probe '.devagent/' unless the user asks.\n"
            "- Single toolchain probe: if you need versions, check them in ONE command (e.g. 'node -v; npm -v'), never one command per turn.\n"
            "- Empty workspace + new app request: skip interactive scaffolders that may stall; directly write package.json, index.html, config, and src/ files in parallel batched write_file calls, then run 'npm install' and 'npm run build'.\n"
            "- Parallelism: batch ALL independent read/search calls in one turn, and batch ALL independent write_file/edit_file calls in one turn.\n"
            "- Multi-step tasks: call todo_write to show a concise checklist and update it as you progress.\n"
            "- Failed commands: read the exact error output before retrying; NEVER repeat a failing command unchanged or cycle shell syntax.\n"
            "- Multi-component projects: use orchestrate_tasks for a parallel DAG of specialist subagents with disjoint owned_files. For single focused subtasks, use delegate_subagent.\n"
            "- Verification: run relevant tests, linters, or builds after edits before finishing. Keep terminal output clean and concise without raw ##/### headings."
        )
        return f"{base}\n\n{instructions}" if instructions else base

    async def run(
        self,
        user_prompt: str,
        stream: bool = False,
        append_user_message: bool = True,
    ) -> AgentResult:
        self._cancel_event.clear()
        if not self.history or self.history[0].role != Role.SYSTEM:
            self.history.insert(0, Message(role=Role.SYSTEM, content=self._build_system_prompt()))
        else:
            self.history[0] = Message(role=Role.SYSTEM, content=self._build_system_prompt())

        if append_user_message:
            self.history.append(Message(role=Role.USER, content=user_prompt))
            await self.hooks.run_event("user_prompt_submit", payload={"prompt": user_prompt[:500]})

        if self.dynamic_tools:
            allowed_names = select_tools_for_prompt(user_prompt, self.registry)
            if self.mode == AgentMode.PLAN:
                allowed_names = {
                    name
                    for name in allowed_names
                    if (tool := self.registry.get(name)) is not None and tool.read_only
                }
            tools_schema = self.registry.to_openai_tools(allowed_names=allowed_names)
        elif self.mode == AgentMode.PLAN:
            ro_names = {t.name for t in self.registry.list_tools() if t.read_only}
            tools_schema = self.registry.to_openai_tools(allowed_names=ro_names)
        else:
            tools_schema = self.registry.to_openai_tools()
        tool_schema_tokens = estimate_tokens(json.dumps(tools_schema)) if tools_schema else 0
        recent_signatures: list[str] = []
        consecutive_cmd_failures = 0
        edited_any = False
        verified_after_edit = False
        total_tool_calls = 0

        turn_iter = itertools.count(1) if self.max_turns == 0 else range(1, self.max_turns + 1)
        for turn in turn_iter:
            if self.max_budget_usd is not None and self.total_usage.estimated_cost_usd >= self.max_budget_usd:
                if self.tracer:
                    self.tracer.log_cost_summary()
                return AgentResult(
                    final_text=f"Stopped: reached max budget (${self.max_budget_usd:.2f}).",
                    turns=turn - 1,
                    usage=self.total_usage,
                )
            if self._cancel_event.is_set():
                await self.hooks.run_event("stop", payload={"reason": "cancelled"})
                if self.tracer:
                    self.tracer.log_cost_summary()
                return AgentResult(
                    final_text="Cancelled by user.",
                    turns=turn - 1,
                    usage=self.total_usage,
                    cancelled=True,
                )

            budget_tokens = int(self.context_mgr.max_context_tokens * 0.80)
            if self.context_mgr.total_tokens(self.history, tool_schema_tokens=tool_schema_tokens) > budget_tokens:
                if self.llm_compaction:
                    self.history = await self.context_mgr.compact_messages_async(
                        self.history, provider=self.compaction_provider or self.provider
                    )
                else:
                    self.history = self.context_mgr.compact_messages(self.history)
            if self.tracer:
                self.tracer.log_turn_start(turn)
            if self.callbacks.on_status:
                label = f"Turn {turn}" if self.max_turns == 0 else f"Turn {turn}/{self.max_turns}"
                self.callbacks.on_status(f"{label} — thinking...")

            t_llm = time.monotonic()
            if stream and self.provider.capabilities.supports_streaming:
                chunks: list[str] = []
                tool_calls: list[ToolCall] = []
                finish_reason: str | None = None
                stream_usage = TokenUsage()
                async for chunk in self.provider.stream(self.history, tools=tools_schema):
                    if chunk.delta_content:
                        chunks.append(chunk.delta_content)
                        if self.callbacks.on_text:
                            self.callbacks.on_text(chunk.delta_content)
                    if chunk.tool_calls:
                        tool_calls.extend(chunk.tool_calls)
                    if chunk.finish_reason:
                        finish_reason = chunk.finish_reason
                    if chunk.usage:
                        stream_usage = chunk.usage
                from devagent.providers.types import LLMResponse

                resp = LLMResponse(
                    content="".join(chunks) or None,
                    tool_calls=tool_calls,
                    finish_reason=finish_reason,
                    usage=stream_usage,
                    model=str(getattr(self.provider, "_model_id", "") or ""),
                )
            else:
                resp = await self.provider.complete(self.history, tools=tools_schema)
                if resp.content and self.callbacks.on_text:
                    self.callbacks.on_text(resp.content)

            llm_latency_ms = (time.monotonic() - t_llm) * 1000
            self.total_usage.prompt_tokens += resp.usage.prompt_tokens
            self.total_usage.completion_tokens += resp.usage.completion_tokens
            self.total_usage.total_tokens += resp.usage.total_tokens
            self.total_usage.cached_tokens += resp.usage.cached_tokens
            self.total_usage.estimated_cost_usd += resp.usage.estimated_cost_usd
            if self.tracer:
                self.tracer.log_llm_call(
                    component="main",
                    model=resp.model,
                    usage=resp.usage,
                    latency_ms=llm_latency_ms,
                    tool_call_count=len(resp.tool_calls),
                )

            assistant_msg = Message(
                role=Role.ASSISTANT,
                content=resp.content,
                tool_calls=resp.tool_calls,
            )
            self.history.append(assistant_msg)

            if not resp.tool_calls:
                if self.verify_on_edit and edited_any and not verified_after_edit and self.registry.get("execute_tests"):
                    test_res = await self.registry.execute("execute_tests", {}, self.ctx)
                    verified_after_edit = True
                    if test_res.is_error:
                        self.history.append(
                            Message(
                                role=Role.USER,
                                content=f"[Auto-Verification Failed]\n{test_res.content[:2000]}\nPlease fix the failing tests before finishing.",
                            )
                        )
                        continue
                await self.hooks.run_event("on_complete", payload={"turns": turn})
                if self.tracer:
                    self.tracer.log_cost_summary()
                return AgentResult(
                    final_text=resp.content or "",
                    turns=turn,
                    usage=self.total_usage,
                )

            # Loop detection: catch 3 identical consecutive batches OR A->B->A->B cycles
            sig = json.dumps(
                [(tc.name, tc.arguments) for tc in resp.tool_calls],
                sort_keys=True,
            )
            recent_signatures.append(sig)
            is_identical_loop = (
                len(recent_signatures) >= 3 and len(set(recent_signatures[-3:])) == 1
            )
            is_alternating_loop = (
                len(recent_signatures) >= 4
                and recent_signatures[-1] == recent_signatures[-3]
                and recent_signatures[-2] == recent_signatures[-4]
                and recent_signatures[-1] != recent_signatures[-2]
            )
            if is_identical_loop or is_alternating_loop:
                for tc in resp.tool_calls:
                    self.history.append(
                        Message(
                            role=Role.TOOL,
                            tool_call_id=tc.id,
                            name=tc.name,
                            content="Loop detected: repeated identical or cycling tool call blocked. "
                            "Try a different approach or summarize what is blocking you.",
                        )
                    )
                continue

            if self._cancel_event.is_set():
                for tc in resp.tool_calls:
                    self.history.append(
                        Message(
                            role=Role.TOOL,
                            tool_call_id=tc.id,
                            name=tc.name,
                            content="Cancelled before execution.",
                        )
                    )
                return AgentResult(
                    final_text="Cancelled by user.",
                    turns=turn,
                    usage=self.total_usage,
                    cancelled=True,
                )

            waves = self.scheduler.plan_waves(resp.tool_calls)
            total_tool_calls += len(resp.tool_calls)
            if self.callbacks.on_status:
                parallel_max = max((len(w) for w in waves), default=1)
                if parallel_max > 1:
                    self.callbacks.on_status(
                        f"Tools: {len(resp.tool_calls)} call(s) · {len(waves)} wave(s) "
                        f"(up to {parallel_max} parallel) · total: {total_tool_calls}"
                    )
                else:
                    self.callbacks.on_status(
                        f"Tools: {len(resp.tool_calls)} call(s) · total: {total_tool_calls}"
                    )

            turn_cp = None
            allowed_calls: list[ToolCall] = []
            vetoed_messages: dict[str, str] = {}
            for tc in resp.tool_calls:
                if self.callbacks.on_tool_start:
                    self.callbacks.on_tool_start(tc)
                if self.mode == AgentMode.PLAN:
                    tool_obj = self.registry.get(tc.name)
                    if tool_obj is None or not tool_obj.read_only:
                        vetoed_messages[tc.id] = (
                            f"Blocked in PLAN mode: '{tc.name}' is mutating. "
                            "Switch to /execute mode to modify files or run commands."
                        )
                        continue
                if self.hooks.hooks.get("pre_tool"):
                    pre_res = await self.hooks.run_event(
                        "pre_tool",
                        payload={"tool": tc.name, "arguments": tc.arguments},
                        tool_name=tc.name,
                    )
                    if HookRunner.is_vetoed(pre_res):
                        reason = "; ".join(out for code, out in pre_res if code == 2 and out) or "Blocked by pre_tool hook."
                        vetoed_messages[tc.id] = f"Hook vetoed {tc.name}: {reason}"
                        continue
                if tc.name in _EDIT_TOOLS:
                    paths_to_snap: list[str] = []
                    if tc.name == "apply_patch" and isinstance(tc.arguments.get("hunks"), list):
                        for hunk in tc.arguments["hunks"]:
                            if isinstance(hunk, dict) and isinstance(hunk.get("path"), str):
                                paths_to_snap.append(hunk["path"])
                    else:
                        for key in ("path", "file_path", "source", "destination", "src", "dst"):
                            val = tc.arguments.get(key)
                            if isinstance(val, str) and val:
                                paths_to_snap.append(val)
                    if paths_to_snap:
                        if turn_cp is None:
                            turn_cp = self.checkpoints.begin_turn()
                        for target in paths_to_snap:
                            with contextlib.suppress(Exception):
                                turn_cp.snapshot(resolve_workspace_path(self.ctx.workspace, target))
                allowed_calls.append(tc)

            t_tools = time.monotonic()
            exec_results = await self.scheduler.execute_batch(allowed_calls, self.ctx) if allowed_calls else []
            tools_duration_ms = (time.monotonic() - t_tools) * 1000
            exec_by_id = {r.tool_call_id: r for r in exec_results}

            if any(
                tc.name in _EDIT_TOOLS and not exec_by_id[tc.id].is_error
                for tc in allowed_calls
                if tc.id in exec_by_id
            ):
                edited_any = True
                verified_after_edit = False
                await self.hooks.run_event("post_edit")
            if any(
                tc.name == "execute_tests" and not exec_by_id[tc.id].is_error
                for tc in allowed_calls
                if tc.id in exec_by_id
            ):
                verified_after_edit = True
                if self.auto_memory:
                    from devagent.memory.project_memory import AutoMemory

                    AutoMemory(self.ctx.workspace).append("Verified passing test run.")

            for tc in resp.tool_calls:
                if tc.id in vetoed_messages:
                    content = vetoed_messages[tc.id]
                    if self.tracer:
                        self.tracer.log_tool_call(tc.name, is_error=True)
                    if self.callbacks.on_tool_end:
                        self.callbacks.on_tool_end(tc, content, True)
                    self.history.append(
                        Message(role=Role.TOOL, tool_call_id=tc.id, name=tc.name, content=content)
                    )
                    continue
                res = exec_by_id[tc.id]
                # Roll up subagent/orchestrator token & cost usage into parent budget/tracer
                sub_usage_raw = res.metadata.get("usage") if res.metadata else None
                if isinstance(sub_usage_raw, dict):
                    sub_usage = TokenUsage.model_validate(sub_usage_raw)
                    self.total_usage.prompt_tokens += sub_usage.prompt_tokens
                    self.total_usage.completion_tokens += sub_usage.completion_tokens
                    self.total_usage.total_tokens += sub_usage.total_tokens
                    self.total_usage.cached_tokens += sub_usage.cached_tokens
                    self.total_usage.estimated_cost_usd += sub_usage.estimated_cost_usd
                    if self.tracer:
                        comp = str(res.metadata.get("component", f"tool:{res.name}"))
                        self.tracer.costs.record(comp, sub_usage)
                if self.tracer:
                    self.tracer.log_tool_call(
                        res.name,
                        is_error=res.is_error,
                        duration_ms=tools_duration_ms / max(1, len(allowed_calls)),
                    )
                if tc.name == "execute_command":
                    if res.is_error:
                        consecutive_cmd_failures += 1
                    else:
                        consecutive_cmd_failures = 0
                if tc.name == "read_file" and not res.is_error:
                    read_target = tc.arguments.get("path")
                    if isinstance(read_target, str):
                        self.context_mgr.record_inspected_file(read_target, res.content)
                truncated = self.context_mgr.truncate_tool_output(res.tool_call_id, res.content)
                if consecutive_cmd_failures >= 3 and tc.name == "execute_command" and res.is_error:
                    truncated += (
                        "\n[Hint: 3 consecutive shell commands failed. Stop retrying shell variants; "
                        "use built-in tools (list_directory, read_file, write_file) or explain the blocker to the user.]"
                    )
                    consecutive_cmd_failures = 0
                if self.callbacks.on_tool_end:
                    self.callbacks.on_tool_end(tc, truncated, res.is_error)
                self.history.append(
                    Message(
                        role=Role.TOOL,
                        tool_call_id=res.tool_call_id,
                        name=res.name,
                        content=truncated,
                    )
                )

        if self.tracer:
            self.tracer.log_cost_summary()
        return AgentResult(
            final_text="Reached maximum turn limit without final completion.",
            turns=self.max_turns,
            usage=self.total_usage,
        )
