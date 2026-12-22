from __future__ import annotations

import math
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx

from agentmem.calls import Call

RETRYABLE_STATUS = frozenset({429, 502, 504})


@dataclass(frozen=True)
class RetryPolicy:
    attempts: int = 3
    backoff_seconds: float = 0.2
    max_wait_seconds: float = 30.0

    def __post_init__(self) -> None:
        if self.attempts < 1:
            raise ValueError("attempts must be at least 1")
        if self.backoff_seconds < 0:
            raise ValueError("backoff_seconds cannot be negative")
        if self.max_wait_seconds < 0:
            raise ValueError("max_wait_seconds cannot be negative")

    def delay(self, attempt: int, response: httpx.Response | None = None) -> float:
        backoff = float(self.backoff_seconds * (2**attempt))
        asked = _retry_after(response) if response is not None else None
        return min(max(backoff, asked if asked is not None else 0.0), self.max_wait_seconds)

    def retries_response(self, attempt: int, response: httpx.Response) -> bool:
        if attempt + 1 >= self.attempts or response.status_code not in RETRYABLE_STATUS:
            return False
        return _server_allows_retry(response)

    def retries_error(self, attempt: int) -> bool:
        return attempt + 1 < self.attempts


def _server_allows_retry(response: httpx.Response) -> bool:
    try:
        body = response.json()
    except ValueError:
        return True
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict) or error.get("code") != "provider_error":
        return True
    return error.get("retryable") is True


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After")
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        return _seconds_until(value)
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def _seconds_until(value: str) -> float | None:
    try:
        moment = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return max((moment - datetime.now(UTC)).total_seconds(), 0.0)


def idempotency_headers(call: Call) -> dict[str, str]:
    if call.method == "GET":
        return {}
    return {"Idempotency-Key": f"sdk-{uuid.uuid4().hex}"}
