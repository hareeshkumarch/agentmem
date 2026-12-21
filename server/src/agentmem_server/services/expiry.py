from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from agentmem_server.db.pool import Connection
from agentmem_server.domain.enums import EndReason, FactStatus, OperationKind
from agentmem_server.domain.models import ScopeRef
from agentmem_server.domain.values import stable_lock_key
from agentmem_server.domain.writes import ExpiryResult
from agentmem_server.services.runtime import Runtime
from agentmem_server.store import facts as fact_store
from agentmem_server.store.idempotency import purge_expired
from agentmem_server.store.log import WriteContext, record_operation
from agentmem_server.store.scopes import Project, resolve_scope, subtree_scope_ids

_DUE = (
    "SELECT f.id, f.scope_id, f.subject_id, f.predicate, "
    "greatest(coalesce(f.valid_from, '-infinity'::timestamptz), f.last_confirmed_at) + p.ttl AS expires_at "
    "FROM facts f JOIN predicates p ON p.project_id = f.project_id AND p.name = f.predicate "
    "WHERE f.project_id = %s AND f.scope_id = ANY(%s) AND p.ttl IS NOT NULL AND f.superseded_at IS NULL "
    "AND f.status = 'asserted' AND f.valid_to IS NULL "
    "AND greatest(coalesce(f.valid_from, '-infinity'::timestamptz), f.last_confirmed_at) + p.ttl <= now() "
    "ORDER BY f.id"
)

_STILL_DUE = (
    "SELECT f.recorded_at, "
    "greatest(coalesce(f.valid_from, '-infinity'::timestamptz), f.last_confirmed_at) + p.ttl AS expires_at "
    "FROM facts f JOIN predicates p ON p.project_id = f.project_id AND p.name = f.predicate "
    "WHERE f.id = %s AND f.superseded_at IS NULL AND f.valid_to IS NULL AND f.status = 'asserted' "
    "AND p.ttl IS NOT NULL "
    "AND greatest(coalesce(f.valid_from, '-infinity'::timestamptz), f.last_confirmed_at) + p.ttl <= now()"
)


def sweep_expired(conn: Connection, project_id: UUID, scope_ids: Sequence[UUID], ctx: WriteContext) -> list[UUID]:
    expired: list[UUID] = []
    for row in conn.execute(_DUE, (project_id, list(scope_ids))).fetchall():
        conn.execute(
            "SELECT pg_advisory_xact_lock(%s)",
            (stable_lock_key("fact", str(row["scope_id"]), str(row["subject_id"]), row["predicate"]),),
        )
        still_due = conn.execute(_STILL_DUE, (row["id"],)).fetchone()
        if still_due is None:
            continue
        version = fact_store.new_version(
            conn,
            row["id"],
            status=FactStatus.ASSERTED,
            valid_to=still_due["expires_at"],
            end_reason=EndReason.EXPIRED,
            stamp=fact_store.write_stamp(conn, [still_due]),
        )
        record_operation(
            conn,
            project_id=project_id,
            scope_id=row["scope_id"],
            kind=OperationKind.EXPIRE,
            rule=f"expire: {row['predicate']} has a time to live",
            ctx=WriteContext(actor="expiry", run_id=ctx.run_id, step=ctx.step, parent_run_id=ctx.parent_run_id),
            fact_ids=[row["id"], version],
            payload={"predicate": row["predicate"], "expires_at": still_due["expires_at"].isoformat()},
        )
        expired.append(row["id"])
    return expired


class ExpiryService:
    def __init__(self, runtime: Runtime) -> None:
        self._rt = runtime

    def expire(self, project: Project, scope: ScopeRef, ctx: WriteContext) -> ExpiryResult:
        with self._rt.db.transaction(project.id) as conn:
            scope_ids = subtree_scope_ids(conn, resolve_scope(conn, project, scope, create=False))
            expired = sweep_expired(conn, project.id, scope_ids, ctx)
            purged = purge_expired(conn, project.id, self._rt.settings.idempotency_retention_hours)
        return ExpiryResult(expired_fact_ids=expired, purged_idempotency_keys=purged)
