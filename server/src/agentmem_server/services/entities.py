from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from agentmem_server.db.pool import Connection
from agentmem_server.domain.enums import OperationKind
from agentmem_server.domain.errors import ConflictError, NotFoundError, ValidationFailedError
from agentmem_server.domain.models import EntityRef, Model, ScopeRef
from agentmem_server.domain.values import stable_lock_key
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.entities import get_entity
from agentmem_server.store.log import WriteContext, record_operation
from agentmem_server.store.scopes import Project, resolve_scope, visible_scope_ids


class MergeResult(Model):
    operation_id: UUID
    source: EntityRef
    target: EntityRef
    moved_facts: int
    moved_aliases: list[str]


class SplitResult(Model):
    operation_id: UUID
    restored: EntityRef
    moved_facts: int
    restored_aliases: list[str]


class EntityCandidate(Model):
    entity: EntityRef
    candidate: EntityRef
    method: str
    score: float


def _merge_conflicts(conn: Connection, source_id: UUID, target_id: UUID) -> list[str]:
    rows = conn.execute(
        "SELECT DISTINCT a.predicate FROM facts a "
        "JOIN facts b ON a.scope_id = b.scope_id AND a.predicate = b.predicate "
        "WHERE a.subject_id = %s AND b.subject_id = %s AND a.cardinality = 'one' "
        "AND a.status = 'asserted' AND b.status = 'asserted' AND a.superseded_at IS NULL AND b.superseded_at IS NULL "
        "AND tstzrange(a.valid_from, a.valid_to) && tstzrange(b.valid_from, b.valid_to) ORDER BY a.predicate",
        (source_id, target_id),
    ).fetchall()
    return [row["predicate"] for row in rows]


class EntityService:
    def __init__(self, runtime: Runtime) -> None:
        self._rt = runtime

    def candidates(self, project: Project, scope: ScopeRef, entity_id: UUID | None) -> list[EntityCandidate]:
        with self._rt.db.connection(project.id) as conn:
            visible = visible_scope_ids(conn, resolve_scope(conn, project, scope, create=False))
            params: list[Any] = [visible, visible]
            filter_sql = ""
            if entity_id is not None:
                filter_sql = " AND (c.entity_id = %s OR c.candidate_id = %s)"
                params.extend([entity_id, entity_id])
            rows = conn.execute(
                "SELECT c.method, c.score, e.id AS e_id, e.name AS e_name, e.type AS e_type, "
                "k.id AS k_id, k.name AS k_name, k.type AS k_type FROM entity_candidates c "
                "JOIN entities e ON e.id = c.entity_id JOIN entities k ON k.id = c.candidate_id "
                "WHERE e.scope_id = ANY(%s) AND k.scope_id = ANY(%s) "
                "AND e.merged_into IS NULL AND k.merged_into IS NULL" + filter_sql + " ORDER BY c.created_at DESC",
                params,
            ).fetchall()
            conn.rollback()
        return [
            EntityCandidate(
                entity=EntityRef(id=row["e_id"], name=row["e_name"], type=row["e_type"]),
                candidate=EntityRef(id=row["k_id"], name=row["k_name"], type=row["k_type"]),
                method=row["method"],
                score=float(row["score"]),
            )
            for row in rows
        ]

    def merge(
        self, project: Project, scope: ScopeRef, source_id: UUID, target_id: UUID, ctx: WriteContext
    ) -> MergeResult:
        if source_id == target_id:
            raise ValidationFailedError("an entity cannot be merged into itself")
        try:
            with self._rt.db.transaction(project.id) as conn:
                visible = visible_scope_ids(conn, resolve_scope(conn, project, scope, create=False))
                source = get_entity(conn, source_id, visible)
                target = get_entity(conn, target_id, visible)
                for entity_id in sorted([source_id, target_id], key=str):
                    conn.execute("SELECT pg_advisory_xact_lock(%s)", (stable_lock_key("merge", str(entity_id)),))
                subject_lineages = [
                    row["lineage_id"]
                    for row in conn.execute(
                        "SELECT DISTINCT lineage_id FROM facts WHERE subject_id = %s", (source_id,)
                    ).fetchall()
                ]
                object_lineages = [
                    row["lineage_id"]
                    for row in conn.execute(
                        "SELECT DISTINCT lineage_id FROM facts WHERE object_entity_id = %s", (source_id,)
                    ).fetchall()
                ]
                conflicts = _merge_conflicts(conn, source_id, target_id)
                if conflicts:
                    raise ConflictError(
                        "merging would leave two current values for "
                        + ", ".join(conflicts)
                        + "; retract or correct one of them first"
                    )
                moved = conn.execute(
                    "UPDATE facts SET subject_id = %s WHERE subject_id = %s", (target_id, source_id)
                ).rowcount
                moved += conn.execute(
                    "UPDATE facts SET object_entity_id = %s WHERE object_entity_id = %s", (target_id, source_id)
                ).rowcount
                existing = {
                    row["alias_norm"]
                    for row in conn.execute(
                        "SELECT alias_norm FROM entity_aliases WHERE entity_id = %s", (target_id,)
                    ).fetchall()
                }
                aliases = conn.execute(
                    "SELECT alias, alias_norm FROM entity_aliases WHERE entity_id = %s", (source_id,)
                ).fetchall()
                moved_aliases = [row["alias_norm"] for row in aliases if row["alias_norm"] not in existing]
                conn.execute(
                    "UPDATE entity_aliases SET entity_id = %s WHERE entity_id = %s AND alias_norm = ANY(%s)",
                    (target_id, source_id, moved_aliases),
                )
                conn.execute("UPDATE entities SET merged_into = %s WHERE id = %s", (target_id, source_id))
                conn.execute(
                    "DELETE FROM entity_candidates WHERE (entity_id = %s AND candidate_id = %s) "
                    "OR (entity_id = %s AND candidate_id = %s)",
                    (source_id, target_id, target_id, source_id),
                )
                operation_id = record_operation(
                    conn,
                    project_id=project.id,
                    scope_id=None,
                    kind=OperationKind.ENTITY_MERGE.value,
                    rule=f"entity_merge: {source.name} merged into {target.name}",
                    ctx=ctx,
                    payload={
                        "source_id": str(source_id),
                        "target_id": str(target_id),
                        "subject_lineages": [str(item) for item in subject_lineages],
                        "object_lineages": [str(item) for item in object_lineages],
                        "aliases": moved_aliases,
                    },
                )
                return ctx.finish(
                    conn,
                    MergeResult(
                        operation_id=operation_id,
                        source=source,
                        target=target,
                        moved_facts=moved,
                        moved_aliases=moved_aliases,
                    ),
                )
        except psycopg.errors.ExclusionViolation as exc:
            raise ConflictError("merging would leave two current values for one predicate") from exc

    def split(self, project: Project, merge_operation_id: UUID, ctx: WriteContext) -> SplitResult:
        try:
            with self._rt.db.transaction(project.id) as conn:
                merge = conn.execute(
                    "SELECT * FROM operations WHERE id = %s AND project_id = %s AND kind = %s FOR UPDATE",
                    (merge_operation_id, project.id, OperationKind.ENTITY_MERGE.value),
                ).fetchone()
                if merge is None:
                    raise NotFoundError("merge operation not found")
                undone = conn.execute(
                    "SELECT 1 FROM operations WHERE project_id = %s AND kind = %s "
                    "AND payload->>'merge_operation_id' = %s",
                    (project.id, OperationKind.ENTITY_SPLIT.value, str(merge_operation_id)),
                ).fetchone()
                if undone is not None:
                    raise ConflictError("this merge was already split")
                payload = merge["payload"]
                source_id = UUID(payload["source_id"])
                target_id = UUID(payload["target_id"])
                source_row = conn.execute(
                    "SELECT id, name, type, merged_into FROM entities WHERE id = %s", (source_id,)
                ).fetchone()
                if source_row is None:
                    raise ConflictError("the merged entity was erased, so the merge cannot be split")
                moved = conn.execute(
                    "UPDATE facts SET subject_id = %s WHERE subject_id = %s AND lineage_id = ANY(%s::uuid[])",
                    (source_id, target_id, payload["subject_lineages"]),
                ).rowcount
                moved += conn.execute(
                    "UPDATE facts SET object_entity_id = %s "
                    "WHERE object_entity_id = %s AND lineage_id = ANY(%s::uuid[])",
                    (source_id, target_id, payload["object_lineages"]),
                ).rowcount
                restored = [
                    row["alias_norm"]
                    for row in conn.execute(
                        "UPDATE entity_aliases SET entity_id = %s WHERE entity_id = %s AND alias_norm = ANY(%s) "
                        "RETURNING alias_norm",
                        (source_id, target_id, payload["aliases"]),
                    ).fetchall()
                ]
                conn.execute("UPDATE entities SET merged_into = NULL WHERE id = %s", (source_id,))
                operation_id = record_operation(
                    conn,
                    project_id=project.id,
                    scope_id=None,
                    kind=OperationKind.ENTITY_SPLIT.value,
                    rule=f"entity_split: {source_row['name']} restored",
                    ctx=ctx,
                    payload={"merge_operation_id": str(merge_operation_id), "source_id": str(source_id)},
                )
                return ctx.finish(
                    conn,
                    SplitResult(
                        operation_id=operation_id,
                        restored=EntityRef(id=source_row["id"], name=source_row["name"], type=source_row["type"]),
                        moved_facts=moved,
                        restored_aliases=restored,
                    ),
                )
        except psycopg.errors.ExclusionViolation as exc:
            raise ConflictError("splitting would leave two current values for one predicate") from exc
