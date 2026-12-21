from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb
from pydantic import BaseModel

from agentmem_server.db.pool import Connection, fetch_one
from agentmem_server.domain.enums import OperationKind
from agentmem_server.domain.errors import ConflictError, ValidationFailedError
from agentmem_server.domain.models import OperationView
from agentmem_server.store.idempotency import IdempotencyClaim, remember_result


@dataclass(frozen=True)
class WriteContext:
    actor: str = "api"
    run_id: str | None = None
    step: int | None = None
    idempotency: IdempotencyClaim | None = None
    parent_run_id: str | None = None

    def finish[T: BaseModel](self, conn: Connection, result: T) -> T:
        remember_result(conn, self.idempotency, result)
        return result


def register_run(conn: Connection, project_id: UUID, ctx: WriteContext) -> None:
    if ctx.run_id is None:
        if ctx.parent_run_id is not None:
            raise ValidationFailedError("a parent run needs a run id too")
        return
    if ctx.parent_run_id == ctx.run_id:
        raise ValidationFailedError("a run cannot be its own parent")
    conn.execute(
        "INSERT INTO runs (project_id, run_id, parent_run_id) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
        (project_id, ctx.run_id, ctx.parent_run_id),
    )
    if ctx.parent_run_id is None:
        return
    row = fetch_one(
        conn,
        "WITH RECURSIVE chain AS ("
        " SELECT run_id, parent_run_id, 1 AS depth FROM runs WHERE project_id = %s AND run_id = %s"
        " UNION ALL SELECT r.run_id, r.parent_run_id, c.depth + 1 FROM runs r JOIN chain c"
        " ON r.project_id = %s AND r.run_id = c.parent_run_id WHERE c.depth < 1000"
        ") SELECT (SELECT parent_run_id FROM runs WHERE project_id = %s AND run_id = %s) AS current_parent,"
        " EXISTS (SELECT 1 FROM chain WHERE run_id = %s) AS loops",
        (project_id, ctx.parent_run_id, project_id, project_id, ctx.run_id, ctx.run_id),
    )
    current = row["current_parent"]
    if current is not None and current != ctx.parent_run_id:
        raise ConflictError(f"run {ctx.run_id!r} already belongs to parent run {current!r}")
    if row["loops"]:
        raise ConflictError(f"making {ctx.parent_run_id!r} the parent of {ctx.run_id!r} would create a loop")
    if current is None:
        conn.execute(
            "UPDATE runs SET parent_run_id = %s WHERE project_id = %s AND run_id = %s AND parent_run_id IS NULL",
            (ctx.parent_run_id, project_id, ctx.run_id),
        )


def record_operation(
    conn: Connection,
    *,
    project_id: UUID,
    scope_id: UUID | None,
    kind: OperationKind,
    rule: str,
    ctx: WriteContext,
    fact_ids: Sequence[UUID] = (),
    payload: dict[str, Any] | None = None,
) -> UUID:
    register_run(conn, project_id, ctx)
    row = fetch_one(
        conn,
        "INSERT INTO operations (project_id, scope_id, kind, actor, run_id, step, rule, fact_ids, payload) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            project_id,
            scope_id,
            kind.value,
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
