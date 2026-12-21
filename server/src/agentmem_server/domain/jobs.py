from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from agentmem_server.domain.models import Model


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    DEAD = "dead"
    CANCELLED = "cancelled"


class JobView(Model):
    id: UUID
    kind: str
    status: JobStatus
    attempts: int
    max_attempts: int
    run_id: str | None
    step: int | None
    cancel_requested: bool
    result: dict[str, Any] | None
    error_code: str | None
    error: str | None
    run_after: datetime
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None
