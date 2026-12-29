"""Provider-independent LLM adapter using LiteLLM, plus MockProvider for testing."""

from __future__ import annotations

import asyncio
import json
import os
import time
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from typing import Any

os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
import litellm

from devagent.providers.config import ModelConfig
from devagent.providers.registry import (
    detect_capabilities,
    resolve_base_url,
    resolve_litellm_model,
)
from devagent.providers.types import (
    LLMResponse,
    Message,
    ProviderCapabilities,
    Role,
    StreamChunk,
    TokenUsage,
    ToolCall,
)

litellm.suppress_debug_info = True
litellm.drop_params = True


class BaseProvider(ABC):
    """Abstract base class for all LLM providers."""

    @property
    @abstractmethod
    def capabilities(self) -> ProviderCapabilities: ...

    @abstractmethod
    async def complete(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse: ...

    @abstractmethod
    def stream(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
    ) -> AsyncIterator[StreamChunk]: ...

    @abstractmethod
    async def health_check(self) -> tuple[bool, str]: ...


class LiteLLMAdapter(BaseProvider):
    """Unified adapter powered by LiteLLM."""

    def __init__(self, config: ModelConfig, max_retries: int = 1) -> None:
        # The engine owns ongoing reconnects; failover must see each provider failure promptly.
        self.config = config
        self.max_retries = max_retries
        self._model_id = resolve_litellm_model(config)
        self._base_url = resolve_base_url(config)
        self._caps = detect_capabilities(config)

    @property
    def capabilities(self) -> ProviderCapabilities:
        return self._caps

    def _build_kwargs(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None,
        stream: bool,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": self._model_id,
            "messages": [m.to_litellm_dict() for m in messages],
            "temperature": self.config.temperature,
            "max_tokens": self.config.max_tokens,
            "timeout": self.config.timeout,
            "stream": stream,
            "num_retries": 0,
        }
        if stream:
            kwargs["stream_options"] = {"include_usage": True}
        if self.config.api_key:
            kwargs["api_key"] = self.config.api_key
        if self._base_url:
            kwargs["api_base"] = self._base_url
        if tools and self._caps.supports_tool_calling:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        if self.config.provider in ("anthropic", "gemini") and messages:
            points: list[dict[str, Any]] = [{"location": "message", "role": "system"}]
            if tools and self._caps.supports_tool_calling:
                points.append({"location": "tool", "index": -1})
            if len(messages) >= 4:
                points.append({"location": "message", "role": "user", "index": -2})
            kwargs["cache_control_injection_points"] = points
        return kwargs

    @staticmethod
    def _parse_tool_calls(raw_calls: Any) -> list[ToolCall]:
        if not raw_calls:
            return []
        parsed: list[ToolCall] = []
        for idx, tc in enumerate(raw_calls):
            fn = getattr(tc, "function", None) or (tc.get("function") if isinstance(tc, dict) else None)
            if not fn:
                continue
            name = getattr(fn, "name", None) or (fn.get("name") if isinstance(fn, dict) else "")
            raw_args = getattr(fn, "arguments", None) or (
                fn.get("arguments") if isinstance(fn, dict) else "{}"
            )
            if isinstance(raw_args, str):
                try:
                    args = json.loads(raw_args) if raw_args.strip() else {}
                except json.JSONDecodeError:
                    args = {"_raw": raw_args}
            elif isinstance(raw_args, dict):
                args = raw_args
            else:
                args = {}
            tc_id = getattr(tc, "id", None) or (tc.get("id") if isinstance(tc, dict) else f"call_{idx}")
            parsed.append(ToolCall(id=str(tc_id), name=str(name), arguments=args))
        return parsed

    def _extract_usage(self, response: Any) -> TokenUsage:
        usage = getattr(response, "usage", None)
        prompt_t = int(getattr(usage, "prompt_tokens", 0) or 0) if usage else 0
        comp_t = int(getattr(usage, "completion_tokens", 0) or 0) if usage else 0
        total_t = int(getattr(usage, "total_tokens", 0) or (prompt_t + comp_t)) if usage else 0
        cached_t = 0
        if usage is not None:
            details = getattr(usage, "prompt_tokens_details", None)
            if details is not None:
                cached_t = int(getattr(details, "cached_tokens", 0) or 0)
            if not cached_t:
                cached_t = int(getattr(usage, "cache_read_input_tokens", 0) or 0)
        cost = 0.0
        try:
            cost = float(litellm.completion_cost(completion_response=response) or 0.0)
        except Exception:
            cost = 0.0
        return TokenUsage(
            prompt_tokens=prompt_t,
            completion_tokens=comp_t,
            total_tokens=total_t,
            cached_tokens=cached_t,
            estimated_cost_usd=cost,
        )

    @staticmethod
    def _is_retryable_error(exc: Exception) -> bool:
        """Return True only for transient errors (rate limits, 5xx, timeouts, network drops)."""
        non_retryable = (
            getattr(litellm, "AuthenticationError", ()),
            getattr(litellm, "PermissionDeniedError", ()),
            getattr(litellm, "BadRequestError", ()),
            getattr(litellm, "NotFoundError", ()),
            getattr(litellm, "ContextWindowExceededError", ()),
            getattr(litellm, "InvalidRequestError", ()),
        )
        non_retryable_types = tuple(t for t in non_retryable if isinstance(t, type))
        if non_retryable_types and isinstance(exc, non_retryable_types):
            return False
        status = getattr(exc, "status_code", None)
        return not (isinstance(status, int) and 400 <= status < 500 and status != 429)

    async def complete(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        kwargs = self._build_kwargs(messages, tools, stream=False)
        last_err: Exception | None = None
        for attempt in range(self.max_retries):
            try:
                resp = await litellm.acompletion(**kwargs)
                choice = resp.choices[0]
                msg = choice.message
                return LLMResponse(
                    content=getattr(msg, "content", None),
                    tool_calls=self._parse_tool_calls(getattr(msg, "tool_calls", None)),
                    finish_reason=getattr(choice, "finish_reason", None),
                    usage=self._extract_usage(resp),
                    model=self._model_id,
                    raw_response=resp,
                )
            except Exception as exc:
                last_err = exc
                if not self._is_retryable_error(exc):
                    raise RuntimeError(f"LLM completion failed (non-retryable): {exc}") from exc
                if attempt < self.max_retries - 1:
                    await asyncio.sleep(min(2**attempt, 8))
        raise RuntimeError(f"LLM completion failed after {self.max_retries} attempts: {last_err}")

    @staticmethod
    def _finalize_stream_calls(pending: dict[int, dict[str, str]]) -> list[ToolCall]:
        assembled: list[ToolCall] = []
        for idx in sorted(pending):
            entry = pending[idx]
            raw_args = entry["arguments"]
            try:
                args = json.loads(raw_args) if raw_args.strip() else {}
            except json.JSONDecodeError:
                args = {"_raw": raw_args}
            if not isinstance(args, dict):
                args = {"_raw": raw_args}
            assembled.append(
                ToolCall(
                    id=entry["id"] or f"call_{idx}",
                    name=entry["name"],
                    arguments=args,
                )
            )
        return assembled

    async def stream(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
    ) -> AsyncIterator[StreamChunk]:
        kwargs = self._build_kwargs(messages, tools, stream=True)
        resp: Any = None
        last_err: Exception | None = None
        for attempt in range(self.max_retries):
            try:
                resp = await litellm.acompletion(**kwargs)
                break
            except Exception as exc:
                last_err = exc
                if not self._is_retryable_error(exc):
                    raise RuntimeError(f"LLM stream failed (non-retryable): {exc}") from exc
                if attempt < self.max_retries - 1:
                    await asyncio.sleep(min(2**attempt, 8))
        if resp is None:
            raise RuntimeError(f"LLM stream failed after {self.max_retries} attempts: {last_err}")

        pending_calls: dict[int, dict[str, str]] = {}
        emitted_calls = False

        async for chunk in resp:
            chunk_usage = self._extract_usage(chunk) if getattr(chunk, "usage", None) else None
            if not chunk.choices:
                if chunk_usage is not None:
                    yield StreamChunk(usage=chunk_usage)
                continue
            choice = chunk.choices[0]
            delta = getattr(choice, "delta", None)
            content = getattr(delta, "content", "") or "" if delta else ""
            finish_reason = getattr(choice, "finish_reason", None)

            raw_calls = getattr(delta, "tool_calls", None) if delta else None
            if raw_calls:
                for tc_delta in raw_calls:
                    idx = getattr(tc_delta, "index", None)
                    if idx is None and isinstance(tc_delta, dict):
                        idx = tc_delta.get("index")
                    idx = 0 if idx is None else int(idx)
                    entry = pending_calls.setdefault(idx, {"id": "", "name": "", "arguments": ""})

                    tc_id = getattr(tc_delta, "id", None) or (
                        tc_delta.get("id") if isinstance(tc_delta, dict) else None
                    )
                    if tc_id:
                        entry["id"] = str(tc_id)

                    fn = getattr(tc_delta, "function", None) or (
                        tc_delta.get("function") if isinstance(tc_delta, dict) else None
                    )
                    if fn:
                        fn_name = getattr(fn, "name", None) or (
                            fn.get("name") if isinstance(fn, dict) else None
                        )
                        fn_args = getattr(fn, "arguments", None) or (
                            fn.get("arguments") if isinstance(fn, dict) else None
                        )
                        if fn_name:
                            entry["name"] += str(fn_name)
                        if fn_args:
                            entry["arguments"] += str(fn_args)

            if finish_reason is not None and pending_calls and not emitted_calls:
                emitted_calls = True
                yield StreamChunk(
                    delta_content=content,
                    tool_calls=self._finalize_stream_calls(pending_calls),
                    finish_reason=finish_reason,
                    usage=chunk_usage,
                )
            elif content or finish_reason is not None or chunk_usage is not None:
                yield StreamChunk(
                    delta_content=content,
                    finish_reason=finish_reason,
                    usage=chunk_usage,
                )

        if pending_calls and not emitted_calls:
            yield StreamChunk(
                tool_calls=self._finalize_stream_calls(pending_calls),
                finish_reason="tool_calls",
            )

    async def health_check(self) -> tuple[bool, str]:
        try:
            resp = await self.complete([Message(role=Role.USER, content="ping")])
            return True, f"OK ({resp.model})"
        except Exception as exc:
            return False, str(exc)


class MockProvider(BaseProvider):
    """Deterministic mock provider for unit, integration, and black-box tests."""

    def __init__(self, responses: list[LLMResponse] | None = None) -> None:
        self._responses = list(responses or [])
        self.calls: list[list[Message]] = []
        self._caps = ProviderCapabilities()

    @property
    def capabilities(self) -> ProviderCapabilities:
        return self._caps

    async def complete(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        self.calls.append(list(messages))
        if not self._responses:
            return LLMResponse(content="Done.", finish_reason="stop", model="mock/test")
        return self._responses.pop(0)

    async def stream(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
    ) -> AsyncIterator[StreamChunk]:
        resp = await self.complete(messages, tools)
        if resp.content or resp.tool_calls or resp.usage.total_tokens:
            yield StreamChunk(
                delta_content=resp.content or "",
                tool_calls=resp.tool_calls,
                finish_reason=resp.finish_reason,
                usage=resp.usage if resp.usage.total_tokens else None,
            )

    async def health_check(self) -> tuple[bool, str]:
        return True, "OK (mock)"


class FallbackProvider(BaseProvider):
    """Chains multiple providers with per-provider circuit breaker failover."""

    def __init__(
        self,
        providers: list[BaseProvider],
        failure_threshold: int = 2,
        cooldown_seconds: float = 30.0,
    ) -> None:
        if not providers:
            raise ValueError("FallbackProvider requires at least one provider.")
        self.providers = list(providers)
        self.failure_threshold = max(1, failure_threshold)
        self.cooldown_seconds = max(0.0, cooldown_seconds)
        self._failures: list[int] = [0] * len(self.providers)
        self._open_until: list[float] = [0.0] * len(self.providers)

    @property
    def capabilities(self) -> ProviderCapabilities:
        now = time.monotonic()
        for idx, provider in enumerate(self.providers):
            if self._is_available(idx, now):
                return provider.capabilities
        return self.providers[0].capabilities

    def _is_available(self, idx: int, now: float) -> bool:
        return now >= self._open_until[idx]

    def _record_success(self, idx: int) -> None:
        self._failures[idx] = 0
        self._open_until[idx] = 0.0

    def _record_failure(self, idx: int, now: float) -> None:
        self._failures[idx] += 1
        if self._failures[idx] >= self.failure_threshold:
            self._open_until[idx] = now + self.cooldown_seconds

    def is_circuit_open(self, idx: int) -> bool:
        """Return True if the provider at index idx is currently in cooldown."""
        return not self._is_available(idx, time.monotonic())

    async def complete(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        now = time.monotonic()
        last_err: Exception | None = None
        attempted = 0
        for idx, provider in enumerate(self.providers):
            if not self._is_available(idx, now):
                continue
            attempted += 1
            try:
                resp = await provider.complete(messages, tools)
                self._record_success(idx)
                return resp
            except Exception as exc:
                last_err = exc
                self._record_failure(idx, now)
        if attempted == 0:
            raise RuntimeError("All providers are currently in circuit-breaker cooldown.")
        raise RuntimeError(f"All fallback providers failed. Last error: {last_err}") from last_err

    async def stream(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
    ) -> AsyncIterator[StreamChunk]:
        now = time.monotonic()
        last_err: Exception | None = None
        attempted = 0
        for idx, provider in enumerate(self.providers):
            if not self._is_available(idx, now):
                continue
            attempted += 1
            emitted = False
            try:
                async for chunk in provider.stream(messages, tools):
                    emitted = True
                    yield chunk
                self._record_success(idx)
                return
            except Exception as exc:
                last_err = exc
                self._record_failure(idx, now)
                if emitted:
                    raise
        if attempted == 0:
            raise RuntimeError("All providers are currently in circuit-breaker cooldown.")
        raise RuntimeError(f"All fallback providers failed. Last error: {last_err}") from last_err

    async def health_check(self) -> tuple[bool, str]:
        errors: list[str] = []
        for idx, provider in enumerate(self.providers):
            ok, msg = await provider.health_check()
            if ok:
                return True, f"provider[{idx}]: {msg}"
            errors.append(f"provider[{idx}]: {msg}")
        return False, "; ".join(errors)
