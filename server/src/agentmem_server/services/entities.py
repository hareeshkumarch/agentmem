from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from agentmem_server.db.pool import Connection
from agentmem_server.domain.entities import (
    AliasEdit,
    DistinctPair,
    DistinctResult,
    EntityCandidate,
    EntityChange,
    EntityEdit,
    EntityProfile,
    MergeResult,
    SplitResult,
)
from agentmem_server.domain.enums import OperationKind
from agentmem_server.domain.errors import ConflictError, NotFoundError, ValidationFailedError
from agentmem_server.domain.models import EntityRef, ScopeRef, TimeFilter
from agentmem_server.domain.values import normalize_text
from agentmem_server.services.runtime import Runtime
from agentmem_server.store import facts as fact_store
from agentmem_server.store.entities import (
    add_alias,
    entity_view,
    follow_merges,
    get_entity,
    other_owners,
    remove_alias,
    store_embedding,
)
from agentmem_server.store.log import WriteContext, record_operation
from agentmem_server.store.scopes import Project, resolve_visible, visible_scope_ids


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
        with self._rt.db.read(project.id) as conn:
            visible = resolve_visible(conn, project, scope, create=False)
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
            with self._rt.db.transaction(project.id, exclusive=True) as conn:
                visible = resolve_visible(conn, project, scope, create=False)
                source = get_entity(conn, source_id, visible)
                target = get_entity(conn, target_id, visible)
                source_scope = _refuse_wider(conn, visible, source_id, source.name)
                if _scope_of(conn, target_id) not in visible_scope_ids(conn, source_scope):
                    raise ConflictError(
                        f"{target.name} is not visible where {source.name} is used; "
                        f"merge {target.name} into {source.name} instead"
                    )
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
                    kind=OperationKind.ENTITY_MERGE,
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
            with self._rt.db.transaction(project.id, exclusive=True) as conn:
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
                    kind=OperationKind.ENTITY_SPLIT,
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

    def edit(self, project: Project, entity_id: UUID, edit: EntityEdit, ctx: WriteContext) -> EntityChange:
        name = " ".join(edit.name.split()) if edit.name is not None else None
        if name is not None and not normalize_text(name):
            raise ValidationFailedError("an entity name cannot be blank")
        if name is None and edit.type is None:
            raise ValidationFailedError("give a new name, a new type or both")
        vector = self._rt.embed_many([name])[name] if name is not None else None
        with self._rt.db.transaction(project.id, exclusive=True) as conn:
            visible = resolve_visible(conn, project, edit.scope, create=False)
            before = entity_view(conn, entity_id, visible)
            _refuse_wider(conn, visible, entity_id, before.name)
            if name is not None:
                _refuse_taken(conn, visible, name, entity_id)
            new_name = name if name is not None else before.name
            new_type = edit.type if edit.type is not None else before.type
            if new_name == before.name and new_type == before.type:
                return ctx.finish(conn, EntityChange(operation_id=None, entity=before))
            conn.execute("UPDATE entities SET name = %s, type = %s WHERE id = %s", (new_name, new_type, entity_id))
            if name is not None and vector is not None:
                add_alias(conn, entity_id, before.scope_id, name)
                store_embedding(conn, entity_id, self._rt.embedder.model_id, vector)
            operation_id = record_operation(
                conn,
                project_id=project.id,
                scope_id=before.scope_id,
                kind=OperationKind.ENTITY_RENAME,
                rule=f"entity_rename: {before.name} is now {new_name}",
                ctx=ctx,
                payload={
                    "entity_id": str(entity_id),
                    "name": [before.name, new_name],
                    "type": [before.type, new_type],
                },
            )
            return ctx.finish(
                conn, EntityChange(operation_id=operation_id, entity=entity_view(conn, entity_id, visible))
            )

    def add_alias(self, project: Project, entity_id: UUID, edit: AliasEdit, ctx: WriteContext) -> EntityChange:
        alias = _clean_alias(edit.alias)
        with self._rt.db.transaction(project.id, exclusive=True) as conn:
            visible = resolve_visible(conn, project, edit.scope, create=False)
            before = entity_view(conn, entity_id, visible)
            _refuse_wider(conn, visible, entity_id, before.name)
            if normalize_text(alias) in {normalize_text(item) for item in before.aliases}:
                return ctx.finish(conn, EntityChange(operation_id=None, entity=before))
            _refuse_taken(conn, visible, alias, entity_id)
            add_alias(conn, entity_id, before.scope_id, alias)
            operation_id = record_operation(
                conn,
                project_id=project.id,
                scope_id=before.scope_id,
                kind=OperationKind.ENTITY_ALIAS,
                rule=f"entity_alias: {before.name} is also called {alias}",
                ctx=ctx,
                payload={"entity_id": str(entity_id), "added": alias},
            )
            return ctx.finish(
                conn, EntityChange(operation_id=operation_id, entity=entity_view(conn, entity_id, visible))
            )

    def remove_alias(self, project: Project, entity_id: UUID, edit: AliasEdit, ctx: WriteContext) -> EntityChange:
        alias = _clean_alias(edit.alias)
        with self._rt.db.transaction(project.id, exclusive=True) as conn:
            visible = resolve_visible(conn, project, edit.scope, create=False)
            before = entity_view(conn, entity_id, visible)
            _refuse_wider(conn, visible, entity_id, before.name)
            if normalize_text(alias) == normalize_text(before.name):
                raise ValidationFailedError("an entity's own name stays one of its aliases; rename it first")
            removed = remove_alias(conn, entity_id, alias)
            if removed is None:
                raise NotFoundError(f"{alias} is not an alias of {before.name}")
            operation_id = record_operation(
                conn,
                project_id=project.id,
                scope_id=before.scope_id,
                kind=OperationKind.ENTITY_ALIAS,
                rule=f"entity_alias: {before.name} is no longer called {removed}",
                ctx=ctx,
                payload={"entity_id": str(entity_id), "removed": removed},
            )
            return ctx.finish(
                conn, EntityChange(operation_id=operation_id, entity=entity_view(conn, entity_id, visible))
            )

    def keep_apart(self, project: Project, pair: DistinctPair, ctx: WriteContext) -> DistinctResult:
        if pair.entity_id == pair.candidate_id:
            raise ValidationFailedError("an entity cannot be kept apart from itself")
        with self._rt.db.transaction(project.id) as conn:
            visible = resolve_visible(conn, project, pair.scope, create=False)
            entity = get_entity(conn, pair.entity_id, visible)
            candidate = get_entity(conn, pair.candidate_id, visible)
            removed = conn.execute(
                "DELETE FROM entity_candidates WHERE (entity_id = %s AND candidate_id = %s) "
                "OR (entity_id = %s AND candidate_id = %s)",
                (entity.id, candidate.id, candidate.id, entity.id),
            ).rowcount
            if removed == 0:
                raise NotFoundError("these two entities are not waiting for review as a pair")
            operation_id = record_operation(
                conn,
                project_id=project.id,
                scope_id=None,
                kind=OperationKind.ENTITY_DISTINCT,
                rule=f"entity_distinct: {entity.name} and {candidate.name} are different",
                ctx=ctx,
                payload={"entity_id": str(entity.id), "candidate_id": str(candidate.id)},
            )
            return ctx.finish(conn, DistinctResult(operation_id=operation_id, entity=entity, candidate=candidate))

    def profile(
        self, project: Project, scope: ScopeRef, entity_id: UUID, time: TimeFilter, limit: int
    ) -> EntityProfile:
        with self._rt.db.snapshot(project.id) as conn:
            visible = resolve_visible(conn, project, scope, create=False)
            survivor = follow_merges(conn, entity_id, visible)
            if survivor is None:
                raise NotFoundError("entity not found in this scope")
            facts = fact_store.query_facts(
                conn, visible, time, entity_id=survivor.id, predicate=None, statuses=None, limit=limit + 1, offset=0
            )
            view = entity_view(conn, survivor.id, visible)
        shown = facts[:limit]
        return EntityProfile(
            entity=view,
            as_of=time.as_of,
            known_at=time.known_at,
            facts=[fact for fact in shown if fact.subject.id == survivor.id],
            mentioned_in=[fact for fact in shown if fact.subject.id != survivor.id],
            more=len(facts) > limit,
        )


def _scope_of(conn: Connection, entity_id: UUID) -> UUID:
    row = conn.execute("SELECT scope_id FROM entities WHERE id = %s", (entity_id,)).fetchone()
    if row is None:
        raise NotFoundError("entity not found in this scope")
    scope_id: UUID = row["scope_id"]
    return scope_id


def _refuse_wider(conn: Connection, visible: list[UUID], entity_id: UUID, name: str) -> UUID:
    scope_id = _scope_of(conn, entity_id)
    if scope_id != visible[0]:
        raise ConflictError(
            f"{name} belongs to a wider scope that other users and agents share; change it from that scope"
        )
    return scope_id


def _clean_alias(alias: str) -> str:
    clean = " ".join(alias.split())
    if not normalize_text(clean):
        raise ValidationFailedError("an alias cannot be blank")
    return clean


def _refuse_taken(conn: Connection, visible: list[UUID], name: str, entity_id: UUID) -> None:
    owners = other_owners(conn, visible, name, entity_id)
    if owners:
        raise ConflictError(
            f"{name} already names {owners[0].name} ({owners[0].id}); merge the two entities if they are the same"
        )
