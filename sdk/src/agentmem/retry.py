from __future__ import annotations

import uuid
from dataclasses import dataclass

import httpx

from agentmem.calls import Call

RETRYABLE_STATUS = frozenset({502, 504})


@dataclass(frozen=True)
class RetryPolicy:
    attempts: int = 3
    backoff_seconds: float = 0.2

    def __post_init__(self) -> None:
        if self.attempts < 1:
            raise ValueError("attempts must be at least 1")
        if self.backoff_seconds < 0:
            raise ValueError("backoff_seconds cannot be negative")

    def delay(self, attempt: int) -> float:
        return float(self.backoff_seconds * (2**attempt))

    def retries_response(self, attempt: int, response: httpx.Response) -> bool:
        return attempt + 1 < self.attempts and response.status_code in RETRYABLE_STATUS

    def retries_error(self, attempt: int) -> bool:
        return attempt + 1 < self.attempts


def idempotency_headers(call: Call) -> dict[str, str]:
    if call.method == "GET":
        return {}
    return {"Idempotency-Key": f"sdk-{uuid.uuid4().hex}"}
