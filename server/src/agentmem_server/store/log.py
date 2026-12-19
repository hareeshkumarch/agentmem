from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb
from pydantic import BaseModel

from agentmem_server.db.pool import Connection, fetch_one
from agentmem_server.domain.models import OperationView
from agentmem_server.store.idempotency import IdempotencyClaim, remember_result


@dataclass(frozen=True)
class WriteContext:
    actor: str = "api"
    run_id: str | None = None
    step: int | None = None
    idempotency: IdempotencyClaim | None = None

    def finish[T: BaseModel](self, conn: Connection, result: T) -> T:
        remember_result(conn, self.idempotency, result)
        return result


def record_operation(
    conn: Connection,
    *,
    project_id: UUID,
    scope_id: UUID | None,
    kind: str,
    rule: str,
    ctx: WriteContext,
    fact_ids: Sequence[UUID] = (),
    payload: dict[str, Any] | None = None,
) -> UUID:
    row = fetch_one(
        conn,
        "INSERT INTO operations (project_id, scope_id, kind, actor, run_id, step, rule, fact_ids, payload) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            project_id,
            scope_id,
            kind,
            ctx.actor,
            ctx.run_id,
            ctx.step,
            rule,
            list(fact_ids),
            Jsonb(payload or {}),
        ),
    )
    operation_id: UUID = row["id"]
    return operation_id


def record_read(
    conn: Connection,
    *,
    project_id: UUID,
    scope_id: UUID,
    ctx: WriteContext,
    query: str,
    as_of: datetime | None,
    known_at: datetime | None,
    fact_ids: Sequence[UUID],
) -> UUID:
    row = fetch_one(
        conn,
        "INSERT INTO reads (project_id, scope_id, run_id, step, query, as_of, known_at, returned_fact_ids) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (project_id, scope_id, ctx.run_id, ctx.step, query, as_of, known_at, list(fact_ids)),
    )
    read_id: UUID = row["id"]
    return read_id


def operation_from_row(row: dict[str, Any]) -> OperationView:
    return OperationView(
        id=row["id"],
        seq=row["seq"],
        scope_id=row["scope_id"],
        kind=row["kind"],
        actor=row["actor"],
        run_id=row["run_id"],
        step=row["step"],
        rule=row["rule"],
        fact_ids=list(row["fact_ids"]),
        payload=row["payload"],
        at=row["at"],
    )
