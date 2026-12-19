from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from agentmem_server.db.pool import Connection, fetch_one
from agentmem_server.domain.errors import ConflictError, NotFoundError
from agentmem_server.domain.models import Model

FINISHED = ("succeeded", "failed", "dead", "cancelled")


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


@dataclass(frozen=True)
class ClaimedJob:
    id: UUID
    project_id: UUID
    kind: str
    scope: dict[str, Any]
    payload: dict[str, Any]
    request_hash: str
    actor: str
    run_id: str | None
    step: int | None
    attempts: int
    max_attempts: int
    parent_run_id: str | None


_COLUMNS = (
    "id, kind, status, attempts, max_attempts, run_id, step, cancel_requested, result, error_code, error, "
    "run_after, created_at, updated_at, finished_at"
)


def _view(row: dict[str, Any]) -> JobView:
    return JobView.model_validate(row)


def enqueue(
    conn: Connection,
    *,
    project_id: UUID,
    kind: str,
    scope: dict[str, Any],
    payload: dict[str, Any],
    request_hash: str,
    actor: str,
    run_id: str | None,
    step: int | None,
    max_attempts: int,
    parent_run_id: str | None = None,
) -> JobView:
    row = fetch_one(
        conn,
        "INSERT INTO jobs (project_id, kind, scope, payload, request_hash, actor, run_id, step, max_attempts, "
        f"parent_run_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING {_COLUMNS}",
        (
            project_id,
            kind,
            Jsonb(scope),
            Jsonb(payload),
            request_hash,
            actor,
            run_id,
            step,
            max_attempts,
            parent_run_id,
        ),
    )
    return _view(row)


def get_job(conn: Connection, project_id: UUID, job_id: UUID) -> JobView:
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM jobs WHERE id = %s AND project_id = %s", (job_id, project_id)
    ).fetchone()
    if row is None:
        raise NotFoundError("job not found")
    return _view(row)


def list_jobs(
    conn: Connection, project_id: UUID, statuses: list[JobStatus] | None, run_id: str | None, limit: int, offset: int
) -> list[JobView]:
    rows = conn.execute(
        f"SELECT {_COLUMNS} FROM jobs WHERE project_id = %s "
        "AND (%s::job_status[] IS NULL OR status = ANY(%s::job_status[])) AND (%s::text IS NULL OR run_id = %s) "
        "ORDER BY created_at DESC, id LIMIT %s OFFSET %s",
        (
            project_id,
            [status.value for status in statuses] if statuses else None,
            [status.value for status in statuses] if statuses else None,
            run_id,
            run_id,
            limit,
            offset,
        ),
    ).fetchall()
    return [_view(row) for row in rows]


def claim_next(conn: Connection, worker: str, lease_seconds: float) -> ClaimedJob | None:
    row = conn.execute(
        "UPDATE jobs SET status = 'running', attempts = attempts + 1, worker = %s, "
        "lease_until = clock_timestamp() + make_interval(secs => %s), updated_at = clock_timestamp() "
        "WHERE id = ("
        " SELECT id FROM jobs WHERE (status = 'queued' AND run_after <= clock_timestamp())"
        " OR (status = 'running' AND lease_until < clock_timestamp())"
        " ORDER BY run_after, created_at, id FOR UPDATE SKIP LOCKED LIMIT 1"
        ") RETURNING id, project_id, kind, scope, payload, request_hash, actor, run_id, step, attempts, max_attempts, "
        "parent_run_id",
        (worker, lease_seconds),
    ).fetchone()
    return ClaimedJob(**row) if row is not None else None


def cancel_requested(conn: Connection, job_id: UUID, worker: str) -> bool:
    row = conn.execute("SELECT cancel_requested, worker FROM jobs WHERE id = %s", (job_id,)).fetchone()
    if row is None or row["worker"] != worker:
        return True
    return bool(row["cancel_requested"])


def finish(
    conn: Connection,
    job_id: UUID,
    worker: str,
    status: JobStatus,
    *,
    result: dict[str, Any] | None = None,
    error_code: str | None = None,
    error: str | None = None,
) -> bool:
    return (
        conn.execute(
            "UPDATE jobs SET status = %s, result = %s, error_code = %s, error = %s, lease_until = NULL, "
            "finished_at = clock_timestamp(), updated_at = clock_timestamp() "
            "WHERE id = %s AND status = 'running' AND worker = %s",
            (status.value, Jsonb(result) if result is not None else None, error_code, error, job_id, worker),
        ).rowcount
        == 1
    )


def requeue(conn: Connection, job_id: UUID, worker: str, delay_seconds: float, error_code: str, error: str) -> bool:
    return (
        conn.execute(
            "UPDATE jobs SET status = 'queued', run_after = clock_timestamp() + make_interval(secs => %s), "
            "lease_until = NULL, error_code = %s, error = %s, updated_at = clock_timestamp() "
            "WHERE id = %s AND status = 'running' AND worker = %s",
            (delay_seconds, error_code, error, job_id, worker),
        ).rowcount
        == 1
    )


def request_cancel(conn: Connection, project_id: UUID, job_id: UUID) -> JobView:
    row = conn.execute(
        "UPDATE jobs SET cancel_requested = true, updated_at = clock_timestamp(), "
        "status = CASE WHEN status = 'queued' THEN 'cancelled'::job_status ELSE status END, "
        "finished_at = CASE WHEN status = 'queued' THEN clock_timestamp() ELSE finished_at END "
        f"WHERE id = %s AND project_id = %s RETURNING {_COLUMNS}",
        (job_id, project_id),
    ).fetchone()
    if row is None:
        raise NotFoundError("job not found")
    return _view(row)


def retry(conn: Connection, project_id: UUID, job_id: UUID) -> JobView:
    row = conn.execute(
        "UPDATE jobs SET status = 'queued', attempts = 0, run_after = clock_timestamp(), cancel_requested = false, "
        "finished_at = NULL, lease_until = NULL, worker = NULL, updated_at = clock_timestamp() "
        f"WHERE id = %s AND project_id = %s AND status IN ('failed', 'dead', 'cancelled') RETURNING {_COLUMNS}",
        (job_id, project_id),
    ).fetchone()
    if row is None:
        get_job(conn, project_id, job_id)
        raise ConflictError("only failed, dead or cancelled jobs can be retried")
    return _view(row)
