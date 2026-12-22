from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from agentmem_server.db.pool import Connection
from agentmem_server.domain.errors import ValidationFailedError

JOB_KEY_PREFIX = "agentmem-job:"


@dataclass(frozen=True)
class IdempotencyClaim:
    project_id: UUID
    key: str
    request_hash: str
    retention_hours: int
    status_code: int = 200


@dataclass(frozen=True)
class StoredResponse:
    status_code: int
    body: dict[str, Any]


class IdempotencyRaceError(Exception):
    def __init__(self, claim: IdempotencyClaim) -> None:
        super().__init__("another request with this idempotency key finished first")
        self.claim = claim


def lookup(conn: Connection, claim: IdempotencyClaim) -> StoredResponse | None:
    row = conn.execute(
        "SELECT request_hash, status_code, response FROM idempotency_keys "
        "WHERE project_id = %s AND key = %s AND created_at > now() - make_interval(hours => %s)",
        (claim.project_id, claim.key, claim.retention_hours),
    ).fetchone()
    if row is None:
        return None
    if row["request_hash"] != claim.request_hash:
        raise ValidationFailedError("this Idempotency-Key was already used for a different request")
    return StoredResponse(status_code=int(row["status_code"]), body=row["response"])


def remember_result(conn: Connection, claim: IdempotencyClaim | None, result: BaseModel) -> None:
    if claim is None:
        return
    conn.execute(
        "DELETE FROM idempotency_keys WHERE project_id = %s AND key = %s "
        "AND created_at <= now() - make_interval(hours => %s)",
        (claim.project_id, claim.key, claim.retention_hours),
    )
    try:
        with conn.transaction():
            conn.execute(
                "INSERT INTO idempotency_keys (project_id, key, request_hash, status_code, response) "
                "VALUES (%s, %s, %s, %s, %s)",
                (
                    claim.project_id,
                    claim.key,
                    claim.request_hash,
                    claim.status_code,
                    Jsonb(result.model_dump(mode="json")),
                ),
            )
    except psycopg.errors.UniqueViolation as exc:
        raise IdempotencyRaceError(claim) from exc


def purge_expired(conn: Connection, project_id: UUID, retention_hours: int) -> int:
    return conn.execute(
        "DELETE FROM idempotency_keys WHERE project_id = %s AND created_at <= now() - make_interval(hours => %s)",
        (project_id, retention_hours),
    ).rowcount
