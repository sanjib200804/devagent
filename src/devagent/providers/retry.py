"""Classify provider failures and respect server-directed reconnect delays."""

from __future__ import annotations

import math
import random
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime


def error_chain(error: Exception):
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        current = current.__cause__ or current.__context__


def status_code(error: BaseException) -> int | None:
    value = getattr(error, "status_code", None) or getattr(getattr(error, "response", None), "status_code", None)
    return value if isinstance(value, int) else None


def is_retryable(error: Exception) -> bool:
    chain = list(error_chain(error))
    details = " ".join(f"{item} {getattr(item, 'body', '')}" for item in chain).lower()
    if any(marker in details for marker in (
        "insufficient_quota", "insufficient quota", "billing_hard_limit", "credit balance is too low",
        "credits exhausted", "daily quota", "daily token limit", "tokens per day",
    )):
        return False
    for item in chain:
        code = status_code(item)
        if code in {408, 409, 425, 429} or (code is not None and 500 <= code < 600):
            return True
        if code is not None and 400 <= code < 500:
            return False
        if isinstance(item, (FileNotFoundError, PermissionError)):
            return False
        if isinstance(item, (TimeoutError, ConnectionError, OSError)):
            return True
    return any(marker in details for marker in (
        "connection reset", "connection lost", "connection error", "connection refused",
        "network error", "timed out", "timeout", "temporarily unavailable", "overloaded",
        "too many requests", "rate limit", "circuit-breaker cooldown",
    ))


def retry_delay(error: Exception, attempt: int) -> float:
    for item in error_chain(error):
        response = getattr(item, "response", None)
        headers = getattr(response, "headers", None) or getattr(item, "headers", None) or {}
        for key, scale in (("retry-after-ms", .001), ("Retry-After", 1), ("retry-after", 1)):
            value = headers.get(key)
            if value is None:
                continue
            try:
                seconds = float(value) * scale
            except (TypeError, ValueError):
                try:
                    date = parsedate_to_datetime(str(value))
                    seconds = (date.replace(tzinfo=UTC) if date.tzinfo is None else date).timestamp() - datetime.now(UTC).timestamp()
                except (TypeError, ValueError, OverflowError):
                    continue
            if math.isfinite(seconds):
                return max(0, seconds)
    return min(60.0, 2 ** min(max(attempt - 1, 0), 6) * random.uniform(.8, 1.2))


def reconnect_message(error: Exception, attempt: int, delay: float) -> str:
    code = next((status_code(item) for item in error_chain(error) if status_code(item) is not None), None)
    reason = f"HTTP {code}" if code is not None else "connection interrupted"
    return f"Connecting / retrying in {delay:.0f}s ({reason}; attempt {attempt}). Ctrl+C cancels."
