from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from agentmem_server.db.pool import Connection
from agentmem_server.domain.errors import NotFoundError
from agentmem_server.domain.models import (
    EntityRef,
    EpisodeView,
    FactView,
    Model,
    OperationView,
    ScopeRef,
    SourceView,
    TimeFilter,
)
from agentmem_server.services.runtime import Runtime
from agentmem_server.store import facts as fact_store
from agentmem_server.store.entities import get_entity
from agentmem_server.store.episodes import get_episode
from agentmem_server.store.log import operation_from_row
from agentmem_server.store.scopes import Project, resolve_scope, visible_scope_ids


class TombstoneView(Model):
    id: UUID
    erasure_id: UUID
    target_kind: str
    target_id: UUID
    lineage_id: UUID | None
    subject_id: UUID | None
    predicate: str | None
    erased_at: datetime


class FactHistory(Model):
    lineage_id: UUID
    versions: list[FactView]
    operations: list[OperationView]
    sources: list[SourceView]
    tombstones: list[TombstoneView]


class EntityTimeline(Model):
    entity: EntityRef
    facts: list[FactView]
    tombstones: list[TombstoneView]


class FactProvenance(Model):
    fact: FactView
    sources: list[SourceView]
    episodes: list[EpisodeView]
    operations: list[OperationView]


class RunSummary(Model):
    run_id: str
    parent_run_id: str | None
    children: int
    first_at: datetime
    last_at: datetime
    max_step: int | None
    reads: int
    operations: int


class ReadView(Model):
    id: UUID
    query: str
    as_of: datetime | None
    known_at: datetime | None
    at: datetime
    facts: list[FactView]
    missing_fact_ids: list[UUID]


class StepView(Model):
    run_id: str
    step: int
    steps: list[int]
    at: datetime
    known: list[FactView]
    reads: list[ReadView]
    operations: list[OperationView]
    added: list[FactView]
    removed: list[FactView]


def _tombstone(row: dict[str, Any]) -> TombstoneView:
    return TombstoneView(
        id=row["id"],
        erasure_id=row["erasure_id"],
        target_kind=row["target_kind"],
        target_id=row["target_id"],
        lineage_id=row["lineage_id"],
        subject_id=row["subject_id"],
        predicate=row["predicate"],
        erased_at=row["erased_at"],
    )


def _operations_for(conn: Connection, project_id: UUID, fact_ids: Sequence[UUID]) -> list[OperationView]:
    if not fact_ids:
        return []
    rows = conn.execute(
        "SELECT * FROM operations WHERE project_id = %s AND fact_ids && %s::uuid[] ORDER BY seq",
        (project_id, list(fact_ids)),
    ).fetchall()
    return [operation_from_row(row) for row in rows]


class InspectService:
    def __init__(self, runtime: Runtime) -> None:
        self._rt = runtime

    def _visible(self, conn: Connection, project: Project, scope: ScopeRef) -> list[UUID]:
        return visible_scope_ids(conn, resolve_scope(conn, project, scope, create=False))

    def fact_history(self, project: Project, scope: ScopeRef, fact_id: UUID) -> FactHistory:
        with self._rt.db.snapshot(project.id) as conn:
            visible = self._visible(conn, project, scope)
            fact = fact_store.get_fact(conn, fact_id, visible)
            versions = fact_store.lineage_versions(conn, fact.lineage_id, visible)
            latest = versions[-1] if versions else fact
            return FactHistory(
                lineage_id=fact.lineage_id,
                versions=versions,
                operations=_operations_for(conn, project.id, [version.id for version in versions]),
                sources=fact_store.fact_sources(conn, latest.id),
                tombstones=[
                    _tombstone(row)
                    for row in conn.execute(
                        "SELECT * FROM tombstones WHERE project_id = %s AND lineage_id = %s ORDER BY erased_at",
                        (project.id, fact.lineage_id),
                    ).fetchall()
                ],
            )

    def provenance(self, project: Project, scope: ScopeRef, fact_id: UUID) -> FactProvenance:
        with self._rt.db.snapshot(project.id) as conn:
            visible = self._visible(conn, project, scope)
            fact = fact_store.get_fact(conn, fact_id, visible)
            sources = fact_store.fact_sources(conn, fact.id)
            episodes = [get_episode(conn, source.episode_id, visible) for source in sources]
            versions = fact_store.lineage_versions(conn, fact.lineage_id, visible)
            return FactProvenance(
                fact=fact,
                sources=sources,
                episodes=episodes,
                operations=_operations_for(conn, project.id, [version.id for version in versions]),
            )

    def entity_timeline(self, project: Project, scope: ScopeRef, entity_id: UUID) -> EntityTimeline:
        with self._rt.db.snapshot(project.id) as conn:
            visible = self._visible(conn, project, scope)
            entity = get_entity(conn, entity_id, visible)
            return EntityTimeline(
                entity=entity,
                facts=fact_store.entity_facts(conn, entity_id, visible, include_superseded_beliefs=True),
                tombstones=[
                    _tombstone(row)
                    for row in conn.execute(
                        "SELECT * FROM tombstones WHERE project_id = %s AND subject_id = %s AND target_kind = 'fact' "
                        "ORDER BY erased_at",
                        (project.id, entity_id),
                    ).fetchall()
                ],
            )

    def operations(
        self,
        project: Project,
        *,
        kind: str | None,
        run_id: str | None,
        rule_prefix: str | None,
        fact_id: UUID | None,
        before_seq: int | None,
        limit: int,
    ) -> list[OperationView]:
        clauses = ["project_id = %s"]
        params: list[Any] = [project.id]
        if kind is not None:
            clauses.append("kind = %s")
            params.append(kind)
        if run_id is not None:
            clauses.append("run_id = %s")
            params.append(run_id)
        if rule_prefix is not None:
            clauses.append("starts_with(rule, %s)")
            params.append(rule_prefix)
        if fact_id is not None:
            clauses.append("%s = ANY(fact_ids)")
            params.append(fact_id)
        if before_seq is not None:
            clauses.append("seq < %s")
            params.append(before_seq)
        params.append(limit)
        with self._rt.db.snapshot(project.id) as conn:
            rows = conn.execute(
                f"SELECT * FROM operations WHERE {' AND '.join(clauses)} ORDER BY seq DESC LIMIT %s", params
            ).fetchall()
        return [operation_from_row(row) for row in rows]

    def runs(self, project: Project, limit: int, parent_run_id: str | None = None) -> list[RunSummary]:
        with self._rt.db.snapshot(project.id) as conn:
            rows = conn.execute(
                "SELECT e.run_id, r.parent_run_id, min(at) AS first_at, max(at) AS last_at, max(step) AS max_step, "
                "count(*) FILTER (WHERE source = 'read') AS reads, "
                "count(*) FILTER (WHERE source = 'op') AS operations, "
                "(SELECT count(*) FROM runs c WHERE c.project_id = %s AND c.parent_run_id = e.run_id) AS children "
                "FROM (SELECT run_id, step, at, 'read' AS source FROM reads "
                "WHERE project_id = %s AND run_id IS NOT NULL "
                "UNION ALL SELECT run_id, step, at, 'op' FROM operations "
                "WHERE project_id = %s AND run_id IS NOT NULL) e "
                "LEFT JOIN runs r ON r.project_id = %s AND r.run_id = e.run_id "
                "WHERE (%s::text IS NULL OR r.parent_run_id = %s) "
                "GROUP BY e.run_id, r.parent_run_id ORDER BY max(at) DESC LIMIT %s",
                (project.id, project.id, project.id, project.id, parent_run_id, parent_run_id, limit),
            ).fetchall()
        return [RunSummary(**row) for row in rows]

    def step(self, project: Project, run_id: str, step: int) -> StepView:
        with self._rt.db.snapshot(project.id) as conn:
            events = conn.execute(
                "SELECT step, at, scope_id FROM reads WHERE project_id = %s AND run_id = %s "
                "UNION ALL SELECT step, at, scope_id FROM operations WHERE project_id = %s AND run_id = %s",
                (project.id, run_id, project.id, run_id),
            ).fetchall()
            if not events:
                raise NotFoundError(f"run {run_id!r} has no recorded reads or writes")
            steps = sorted({row["step"] for row in events if row["step"] is not None})
            at_step = [row["at"] for row in events if row["step"] is not None and row["step"] <= step]
            if not at_step:
                raise NotFoundError(f"run {run_id!r} has nothing recorded at or before step {step}")
            moment: datetime = max(at_step)
            before = [row["at"] for row in events if row["step"] is not None and row["step"] < step]
            previous_moment: datetime | None = max(before) if before else None
            scope_ids = {row["scope_id"] for row in events if row["scope_id"] is not None}
            visible: list[UUID] = []
            for scope_id in scope_ids:
                visible.extend(visible_scope_ids(conn, scope_id))
            visible = list(dict.fromkeys(visible))
            known = self._known(conn, visible, moment)
            previous = self._known(conn, visible, previous_moment) if previous_moment is not None else []
            known_ids = {fact.id for fact in known}
            previous_ids = {fact.id for fact in previous}
            reads = self._reads(conn, project, run_id, step)
            operations = [
                operation_from_row(row)
                for row in conn.execute(
                    "SELECT * FROM operations WHERE project_id = %s AND run_id = %s AND step = %s ORDER BY seq",
                    (project.id, run_id, step),
                ).fetchall()
            ]
            return StepView(
                run_id=run_id,
                step=step,
                steps=steps,
                at=moment,
                known=known,
                reads=reads,
                operations=operations,
                added=[fact for fact in known if fact.id not in previous_ids],
                removed=[fact for fact in previous if fact.id not in known_ids],
            )

    def _known(self, conn: Connection, visible: Sequence[UUID], moment: datetime) -> list[FactView]:
        return fact_store.query_facts(
            conn,
            visible,
            TimeFilter(known_at=moment),
            entity_id=None,
            predicate=None,
            statuses=None,
            limit=10_000,
            offset=0,
        )

    def _reads(self, conn: Connection, project: Project, run_id: str, step: int) -> list[ReadView]:
        rows = conn.execute(
            "SELECT * FROM reads WHERE project_id = %s AND run_id = %s AND step = %s ORDER BY at",
            (project.id, run_id, step),
        ).fetchall()
        views: list[ReadView] = []
        for row in rows:
            ids: list[UUID] = list(row["returned_fact_ids"])
            found = fact_store.get_facts(conn, ids)
            present = {fact.id for fact in found}
            views.append(
                ReadView(
                    id=row["id"],
                    query=row["query"],
                    as_of=row["as_of"],
                    known_at=row["known_at"],
                    at=row["at"],
                    facts=found,
                    missing_fact_ids=[fact_id for fact_id in ids if fact_id not in present],
                )
            )
        return views
