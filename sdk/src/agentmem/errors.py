from __future__ import annotations

from typing import Any


class AgentMemError(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: list[dict[str, Any]] | None = None,
        retryable: bool | None = None,
    ) -> None:
        super().__init__(f"{status_code} {code}: {message}")
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or []
        self.retryable = retryable


class AmbiguousEntityError(AgentMemError, ValueError):
    def __init__(self, message: str) -> None:
        super().__init__(409, "ambiguous_entity", message)
