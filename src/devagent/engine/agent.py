"""Autonomous multi-step agent engine with Plan/Execution modes and loop detection."""

from __future__ import annotations

import asyncio
import itertools
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum

from devagent.context.manager import ContextManager, discover_project_instructions
from devagent.engine.scheduler import ToolScheduler
from devagent.hooks.runner import HookRunner
from devagent.memory.checkpoints import CheckpointManager
from devagent.providers.litellm_adapter import BaseProvider
from devagent.providers.types import Message, Role, TokenUsage, ToolCall
from devagent.security.boundaries import resolve_workspace_path
from devagent.tools.base import ToolContext, ToolRegistry, select_tools_for_prompt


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
        max_turns: int = 100,
        callbacks: AgentCallbacks | None = None,
        checkpoints: CheckpointManager | None = None,
        hooks: HookRunner | None = None,
        verify_on_edit: bool = False,
        max_budget_usd: float | None = None,
        auto_memory: bool = False,
        dynamic_tools: bool = True,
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
        instructions = discover_project_instructions(self.ctx.workspace)
        mode_note = (
            "You are in PLAN MODE. Analyze the codebase and produce a clear, structured "
            "implementation plan. Do NOT modify files or run mutating commands."
            if self.mode == AgentMode.PLAN
            else "You are in EXECUTION MODE. Inspect the codebase, edit files, run tests/linters, "
            "diagnose errors, and verify your changes before reporting completion."
        )
        base = (
            f"You are devagent CLI, an independent autonomous coding agent operating in {self.ctx.workspace}.\n"
            "Always identify yourself as devagent CLI (never as ChatGPT or another product).\n"
            f"{mode_note}\n"
            "Be efficient: for repository overview questions, inspect the structure and key entry "
            "points (e.g. README, main, config) rather than reading every file.\n"
            "When you need to read multiple files, run independent searches, or edit separate "
            "independent files, emit those tool calls in parallel in a single turn.\n"
            "For large multi-component projects (e.g. full-stack backend + frontend + database + tests), "
            "use orchestrate_tasks to split the work into a parallel DAG of specialist subagents with "
            "disjoint owned_files and explicit depends_on edges. Each subagent runs in its own isolated "
            "context window and returns only a compact summary. For single focused subtasks, use "
            "delegate_subagent (explorer, planner, coder, tester, debugger, reviewer).\n"
            "Format your responses cleanly for a terminal without raw markdown heading hashes (##, ###).\n"
            "Minimize token usage: prefer search_content, inspect_symbols, and targeted line reads "
            "over reading entire large files, batch independent tool calls in one turn, and use "
            "apply_patch for multi-hunk edits instead of rewriting whole files.\n"
            "Always verify changes with real tools (tests, linters, git diff) before concluding."
        )
        return f"{base}\n\n{instructions}" if instructions else base

    async def run(self, user_prompt: str, stream: bool = False) -> AgentResult:
        self._cancel_event.clear()
        if not self.history or self.history[0].role != Role.SYSTEM:
            self.history.insert(0, Message(role=Role.SYSTEM, content=self._build_system_prompt()))
        else:
            self.history[0] = Message(role=Role.SYSTEM, content=self._build_system_prompt())

        self.history.append(Message(role=Role.USER, content=user_prompt))

        tools_schema = (
            self.registry.to_openai_tools(
                allowed_names=select_tools_for_prompt(user_prompt, self.registry)
            )
            if self.dynamic_tools
            else self.registry.to_openai_tools()
        )
        recent_signatures: list[str] = []
        edited_any = False
        verified_after_edit = False
        total_tool_calls = 0

        turn_iter = itertools.count(1) if self.max_turns == 0 else range(1, self.max_turns + 1)
        for turn in turn_iter:
            if self.max_budget_usd is not None and self.total_usage.estimated_cost_usd >= self.max_budget_usd:
                return AgentResult(
                    final_text=f"Stopped: reached max budget (${self.max_budget_usd:.2f}).",
                    turns=turn - 1,
                    usage=self.total_usage,
                )
            if self._cancel_event.is_set():
                return AgentResult(
                    final_text="Cancelled by user.",
                    turns=turn - 1,
                    usage=self.total_usage,
                    cancelled=True,
                )

            self.history = self.context_mgr.compact_messages(self.history)
            if self.callbacks.on_status:
                label = f"Turn {turn}" if self.max_turns == 0 else f"Turn {turn}/{self.max_turns}"
                self.callbacks.on_status(f"{label} — thinking...")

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
                )
            else:
                resp = await self.provider.complete(self.history, tools=tools_schema)
                if resp.content and self.callbacks.on_text:
                    self.callbacks.on_text(resp.content)

            self.total_usage.prompt_tokens += resp.usage.prompt_tokens
            self.total_usage.completion_tokens += resp.usage.completion_tokens
            self.total_usage.total_tokens += resp.usage.total_tokens
            self.total_usage.estimated_cost_usd += resp.usage.estimated_cost_usd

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
                return AgentResult(
                    final_text=resp.content or "",
                    turns=turn,
                    usage=self.total_usage,
                )

            # Loop detection: always emit matching Role.TOOL results so history stays valid
            sig = json.dumps(
                [(tc.name, tc.arguments) for tc in resp.tool_calls],
                sort_keys=True,
            )
            recent_signatures.append(sig)
            if len(recent_signatures) >= 3 and len(set(recent_signatures[-3:])) == 1:
                for tc in resp.tool_calls:
                    self.history.append(
                        Message(
                            role=Role.TOOL,
                            tool_call_id=tc.id,
                            name=tc.name,
                            content="Loop detected: repeated identical tool call blocked. "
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

            for tc in resp.tool_calls:
                if self.callbacks.on_tool_start:
                    self.callbacks.on_tool_start(tc)
                if tc.name in ("edit_file", "edit_file_lines", "write_file", "create_file", "delete_file"):
                    target = tc.arguments.get("path")
                    if isinstance(target, str):
                        try:
                            cp = self.checkpoints.begin_turn()
                            cp.snapshot(resolve_workspace_path(self.ctx.workspace, target))
                        except Exception:
                            pass

            results = await self.scheduler.execute_batch(resp.tool_calls, self.ctx)
            if any(
                tc.name in ("edit_file", "edit_file_lines", "write_file", "create_file", "delete_file")
                and not res.is_error
                for tc, res in zip(resp.tool_calls, results, strict=True)
            ):
                edited_any = True
                verified_after_edit = False
                await self.hooks.run_event("post_edit")
            if any(tc.name == "execute_tests" and not res.is_error for tc, res in zip(resp.tool_calls, results, strict=True)):
                verified_after_edit = True
                if self.auto_memory:
                    from devagent.memory.project_memory import AutoMemory

                    AutoMemory(self.ctx.workspace).append("Verified passing test run.")
            for tc, res in zip(resp.tool_calls, results, strict=True):
                if tc.name == "read_file" and not res.is_error:
                    target = tc.arguments.get("path")
                    if isinstance(target, str):
                        self.context_mgr.record_inspected_file(target, res.content)
                truncated = self.context_mgr.truncate_tool_output(res.tool_call_id, res.content)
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

        return AgentResult(
            final_text="Reached maximum turn limit without final completion.",
            turns=self.max_turns,
            usage=self.total_usage,
        )
