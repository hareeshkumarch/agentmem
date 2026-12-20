from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb
from pydantic import Field, model_validator

from agentmem_server.db.pool import Connection, fetch_one, vector_param
from agentmem_server.domain.enums import EraseTargetKind, OperationKind, ValueType
from agentmem_server.domain.errors import NotFoundError, ValidationFailedError
from agentmem_server.domain.fingerprints import (
    FenceKind,
    claim_fingerprint,
    entity_fingerprint,
    episode_fingerprint,
    statement_fingerprint,
)
from agentmem_server.domain.models import Model, ScopeRef
from agentmem_server.domain.values import content_hash, display_value, normalize_text
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.fences import add_fences
from agentmem_server.store.log import WriteContext, record_operation
from agentmem_server.store.scopes import Project, resolve_scope, subtree_scope_ids, visible_scope_ids
from agentmem_server.telemetry import traced

LIMITATIONS = (
    "Database backups and replicas taken before the erase still hold the data until they rotate out.",
    "Text already sent to an extraction or embedding provider may remain in that provider's logs.",
    "Copies the calling application made of retrieved memory are outside this store.",
)


class EraseRequest(Model):
    target: EraseTargetKind
    fact_id: UUID | None = None
    entity_id: UUID | None = None
    episode_id: UUID | None = None
    text: str | None = Field(default=None, min_length=1, max_length=10_000)
    reason: str = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def _target_matches(self) -> EraseRequest:
        required = {
            EraseTargetKind.FACT: self.fact_id,
            EraseTargetKind.ENTITY: self.entity_id,
            EraseTargetKind.EPISODE: self.episode_id,
            EraseTargetKind.TEXT: self.text,
            EraseTargetKind.SCOPE: True,
        }
        if required[self.target] is None:
            raise ValueError(f"erase target {self.target.value!r} needs its identifier")
        return self


class ProbeSeverity(StrEnum):
    REQUIRED = "required"
    ADVISORY = "advisory"


@dataclass(frozen=True)
class Probe:
    text: str
    source: str
    severity: ProbeSeverity


@dataclass
class ErasePlan:
    scope_id: UUID
    scan_scopes: list[UUID]
    fact_ids: set[UUID] = field(default_factory=set)
    entity_ids: set[UUID] = field(default_factory=set)
    target_entity_ids: set[UUID] = field(default_factory=set)
    delete_episode_ids: set[UUID] = field(default_factory=set)
    redactions: dict[UUID, list[tuple[int, int]]] = field(default_factory=dict)
    scope_ids: list[UUID] = field(default_factory=list)
    probes: list[Probe] = field(default_factory=list)


class PlannedFact(Model):
    id: UUID
    lineage_id: UUID
    statement: str
    predicate: str
    valid_from: datetime | None
    valid_to: datetime | None


class PlannedEntity(Model):
    id: UUID
    name: str
    orphaned: bool


class PlannedEpisode(Model):
    id: UUID
    kind: str
    action: str
    excerpt: str


class ErasePreview(Model):
    target: EraseTargetKind
    facts: list[PlannedFact]
    entities: list[PlannedEntity]
    episodes: list[PlannedEpisode]
    scopes: list[UUID]
    reads_to_redact: int
    probe_count: int
    limitations: list[str]


class ProbeResult(Model):
    probe_hash: str
    source: str
    severity: ProbeSeverity
    hits: dict[str, int]
    vector_hits: int


class EraseReport(Model):
    erasure_id: UUID
    target: EraseTargetKind
    verified: bool
    deleted: dict[str, int]
    redacted: dict[str, int]
    leftover_rows: dict[str, int]
    probes: list[ProbeResult]
    advisory_hits: int
    scanned_scopes: int
    limitations: list[str]
    erased_at: datetime


def find_all_casefold(haystack: str, needle: str) -> list[tuple[int, int]]:
    target = needle.casefold()
    width = len(needle)
    if width == 0:
        return []
    spans: list[tuple[int, int]] = []
    index = 0
    while index + width <= len(haystack):
        if haystack[index : index + width].casefold() == target:
            spans.append((index, index + width))
            index += width
        else:
            index += 1
    return spans


def merge_spans(spans: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def redact(content: str, spans: Sequence[tuple[int, int]], fill: str) -> str:
    pieces: list[str] = []
    cursor = 0
    for start, end in merge_spans(spans):
        pieces.append(content[cursor:start])
        pieces.append(fill * (end - start))
        cursor = end
    pieces.append(content[cursor:])
    return "".join(pieces)


class EraseService:
    def __init__(self, runtime: Runtime) -> None:
        self._rt = runtime

    def preview(self, project: Project, scope: ScopeRef, request: EraseRequest) -> ErasePreview:
        with self._rt.db.connection(project.id) as conn:
            plan = self._plan(conn, project, scope, request)
            preview = self._describe(conn, project, request, plan)
            conn.rollback()
            return preview

    @traced("agentmem.erase")
    def erase(self, project: Project, scope: ScopeRef, request: EraseRequest, ctx: WriteContext) -> EraseReport:
        with self._rt.db.transaction(project.id) as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (hash_lock(project.id),))
            plan = self._plan(conn, project, scope, request)
            deleted, redacted, erasure_id, erased_ids = self._execute(conn, project, request, plan, ctx)
        vectors = self._probe_vectors(plan.probes)
        with self._rt.db.transaction(project.id) as conn:
            report = self._verify(conn, project, request, plan, erasure_id, erased_ids, deleted, redacted, vectors)
            conn.execute(
                "UPDATE erasures SET verified = %s, report = %s WHERE id = %s",
                (report.verified, Jsonb(report.model_dump(mode="json")), erasure_id),
            )
            return ctx.finish(conn, report)

    def get_report(self, project: Project, erasure_id: UUID) -> EraseReport:
        with self._rt.db.connection(project.id) as conn:
            row = conn.execute(
                "SELECT report FROM erasures WHERE id = %s AND project_id = %s", (erasure_id, project.id)
            ).fetchone()
            conn.rollback()
        if row is None:
            raise NotFoundError("erasure not found")
        return EraseReport.model_validate(row["report"])

    def _probe_vectors(self, probes: Sequence[Probe]) -> dict[str, Sequence[float]]:
        texts = [probe.text for probe in probes if probe.severity is ProbeSeverity.REQUIRED]
        return self._rt.embed_many(texts) if texts else {}

    def _plan(self, conn: Connection, project: Project, scope: ScopeRef, request: EraseRequest) -> ErasePlan:
        scope_id = resolve_scope(conn, project, scope, create=False)
        visible = visible_scope_ids(conn, scope_id)
        subtree = subtree_scope_ids(conn, scope_id)
        reachable = list(dict.fromkeys([*visible, *subtree]))
        plan = ErasePlan(scope_id=scope_id, scan_scopes=list(subtree))
        min_len = self._rt.settings.erase.min_probe_length
        if request.target is EraseTargetKind.SCOPE:
            return self._plan_scope(conn, plan, project, scope_id, subtree)
        if request.target is EraseTargetKind.FACT:
            row = conn.execute(
                "SELECT lineage_id FROM facts WHERE id = %s AND scope_id = ANY(%s)",
                (request.fact_id, reachable),
            ).fetchone()
            if row is None:
                raise NotFoundError("fact not found in this scope")
            ids = conn.execute("SELECT id FROM facts WHERE lineage_id = %s", (row["lineage_id"],)).fetchall()
            plan.fact_ids.update(item["id"] for item in ids)
        elif request.target is EraseTargetKind.ENTITY:
            entity = conn.execute(
                "SELECT id, name FROM entities WHERE id = %s AND scope_id = ANY(%s)",
                (request.entity_id, reachable),
            ).fetchone()
            if entity is None:
                raise NotFoundError("entity not found in this scope")
            plan.entity_ids.add(entity["id"])
            plan.target_entity_ids.add(entity["id"])
            for alias in conn.execute(
                "SELECT alias FROM entity_aliases WHERE entity_id = %s", (entity["id"],)
            ).fetchall():
                plan.probes.append(Probe(alias["alias"], "entity_name", ProbeSeverity.REQUIRED))
            ids = conn.execute(
                "SELECT id FROM facts WHERE subject_id = %s OR object_entity_id = %s",
                (entity["id"], entity["id"]),
            ).fetchall()
            plan.fact_ids.update(item["id"] for item in ids)
        elif request.target is EraseTargetKind.EPISODE:
            episode = conn.execute(
                "SELECT id, content FROM episodes WHERE id = %s AND scope_id = ANY(%s)",
                (request.episode_id, reachable),
            ).fetchone()
            if episode is None:
                raise NotFoundError("episode not found in this scope")
            plan.delete_episode_ids.add(episode["id"])
            plan.probes.append(Probe(episode["content"], "episode_content", ProbeSeverity.REQUIRED))
        else:
            text = (request.text or "").strip()
            if len(text) < min_len:
                raise ValidationFailedError(f"text erase needs at least {min_len} characters")
            self._plan_text(conn, plan, subtree, text)
        self._cascade(conn, plan)
        return plan

    def _plan_scope(
        self, conn: Connection, plan: ErasePlan, project: Project, scope_id: UUID, subtree: list[UUID]
    ) -> ErasePlan:
        plan.scope_ids = [item for item in subtree if item != project.root_scope_id]
        plan.fact_ids.update(
            row["id"] for row in conn.execute("SELECT id FROM facts WHERE scope_id = ANY(%s)", (subtree,)).fetchall()
        )
        plan.entity_ids.update(
            row["id"] for row in conn.execute("SELECT id FROM entities WHERE scope_id = ANY(%s)", (subtree,)).fetchall()
        )
        plan.delete_episode_ids.update(
            row["id"] for row in conn.execute("SELECT id FROM episodes WHERE scope_id = ANY(%s)", (subtree,)).fetchall()
        )
        if scope_id == project.root_scope_id:
            plan.scope_ids = [item for item in subtree if item != scope_id]
        return plan

    def _plan_text(self, conn: Connection, plan: ErasePlan, subtree: list[UUID], text: str) -> None:
        plan.probes.append(Probe(text, "text", ProbeSeverity.REQUIRED))
        plan.fact_ids.update(
            row["id"]
            for row in conn.execute(
                "SELECT id FROM facts WHERE scope_id = ANY(%s) AND (strpos(lower(statement), lower(%s)) > 0 "
                "OR strpos(lower(coalesce(object_value #>> '{}', '')), lower(%s)) > 0)",
                (subtree, text, text),
            ).fetchall()
        )
        for row in conn.execute(
            "SELECT DISTINCT e.id FROM entities e JOIN entity_aliases a ON a.entity_id = e.id "
            "WHERE e.scope_id = ANY(%s) AND strpos(a.alias_norm, %s) > 0",
            (subtree, normalize_text(text)),
        ).fetchall():
            plan.entity_ids.add(row["id"])
            plan.target_entity_ids.add(row["id"])
        if plan.entity_ids:
            plan.fact_ids.update(
                row["id"]
                for row in conn.execute(
                    "SELECT id FROM facts WHERE subject_id = ANY(%s) OR object_entity_id = ANY(%s)",
                    (list(plan.entity_ids), list(plan.entity_ids)),
                ).fetchall()
            )
        for row in conn.execute(
            "SELECT id, content FROM episodes WHERE scope_id = ANY(%s) AND strpos(lower(content), lower(%s)) > 0",
            (subtree, text),
        ).fetchall():
            spans = find_all_casefold(row["content"], text)
            if spans:
                plan.redactions.setdefault(row["id"], []).extend(spans)

    def _cascade(self, conn: Connection, plan: ErasePlan) -> None:
        while True:
            before = (len(plan.fact_ids), len(plan.delete_episode_ids), len(plan.entity_ids))
            if plan.fact_ids:
                lineages = conn.execute(
                    "SELECT DISTINCT lineage_id FROM facts WHERE id = ANY(%s)", (list(plan.fact_ids),)
                ).fetchall()
                plan.fact_ids.update(
                    row["id"]
                    for row in conn.execute(
                        "SELECT id FROM facts WHERE lineage_id = ANY(%s)",
                        ([row["lineage_id"] for row in lineages],),
                    ).fetchall()
                )
            if plan.delete_episode_ids:
                orphaned = conn.execute(
                    "SELECT fs.fact_id FROM fact_sources fs GROUP BY fs.fact_id "
                    "HAVING bool_and(fs.episode_id = ANY(%s)) AND bool_or(fs.episode_id = ANY(%s))",
                    (list(plan.delete_episode_ids), list(plan.delete_episode_ids)),
                ).fetchall()
                plan.fact_ids.update(row["fact_id"] for row in orphaned)
            if plan.fact_ids:
                episodes = conn.execute(
                    "SELECT e.id, e.content, bool_and(fs.fact_id = ANY(%s)) AS only_erased "
                    "FROM episodes e JOIN fact_sources fs ON fs.episode_id = e.id "
                    "WHERE e.id IN (SELECT episode_id FROM fact_sources WHERE fact_id = ANY(%s)) GROUP BY e.id",
                    (list(plan.fact_ids), list(plan.fact_ids)),
                ).fetchall()
                for episode in episodes:
                    if episode["only_erased"]:
                        if episode["id"] not in plan.delete_episode_ids:
                            plan.delete_episode_ids.add(episode["id"])
                            plan.probes.append(Probe(episode["content"], "episode_content", ProbeSeverity.REQUIRED))
                        continue
                    spans = conn.execute(
                        "SELECT span_start, span_end FROM fact_sources WHERE episode_id = %s AND fact_id = ANY(%s)",
                        (episode["id"], list(plan.fact_ids)),
                    ).fetchall()
                    if any(span["span_start"] is None for span in spans):
                        plan.redactions[episode["id"]] = [(0, len(episode["content"]))]
                    else:
                        plan.redactions.setdefault(episode["id"], []).extend(
                            (span["span_start"], span["span_end"]) for span in spans
                        )
            after = (len(plan.fact_ids), len(plan.delete_episode_ids), len(plan.entity_ids))
            if after == before:
                break
        for episode_id in plan.delete_episode_ids:
            plan.redactions.pop(episode_id, None)
        self._orphans(conn, plan)
        self._fact_probes(conn, plan)
        self._span_probes(conn, plan)

    def _orphans(self, conn: Connection, plan: ErasePlan) -> None:
        if not plan.fact_ids:
            return
        rows = conn.execute(
            "SELECT DISTINCT e.id, e.name FROM entities e WHERE e.id IN ("
            " SELECT subject_id FROM facts WHERE id = ANY(%s)"
            " UNION SELECT object_entity_id FROM facts WHERE id = ANY(%s) AND object_entity_id IS NOT NULL) "
            "AND NOT EXISTS (SELECT 1 FROM facts f WHERE (f.subject_id = e.id OR f.object_entity_id = e.id) "
            "AND NOT (f.id = ANY(%s)))",
            (list(plan.fact_ids), list(plan.fact_ids), list(plan.fact_ids)),
        ).fetchall()
        for row in rows:
            if row["id"] in plan.entity_ids:
                continue
            plan.entity_ids.add(row["id"])
            plan.probes.append(Probe(row["name"], "orphaned_entity_name", ProbeSeverity.ADVISORY))

    def _fact_probes(self, conn: Connection, plan: ErasePlan) -> None:
        if not plan.fact_ids:
            return
        for row in conn.execute(
            "SELECT DISTINCT statement, value_type, object_value #>> '{}' AS value FROM facts WHERE id = ANY(%s)",
            (list(plan.fact_ids),),
        ).fetchall():
            plan.probes.append(Probe(row["statement"], "fact_statement", ProbeSeverity.REQUIRED))
            if row["value"] is not None and row["value_type"] in {"string", "date"}:
                plan.probes.append(Probe(row["value"], "fact_value", ProbeSeverity.ADVISORY))

    def _span_probes(self, conn: Connection, plan: ErasePlan) -> None:
        min_len = self._rt.settings.erase.min_probe_length
        for episode_id, spans in plan.redactions.items():
            row = fetch_one(conn, "SELECT content FROM episodes WHERE id = %s", (episode_id,))
            for start, end in merge_spans(spans):
                excerpt = row["content"][start:end].strip()
                if len(excerpt) >= min_len:
                    plan.probes.append(Probe(excerpt, "source_span", ProbeSeverity.REQUIRED))
        unique: dict[tuple[str, str], Probe] = {}
        for probe in plan.probes:
            if len(probe.text.strip()) >= min_len:
                unique.setdefault((probe.text, probe.source), probe)
        plan.probes = list(unique.values())

    def _describe(self, conn: Connection, project: Project, request: EraseRequest, plan: ErasePlan) -> ErasePreview:
        facts = conn.execute(
            "SELECT id, lineage_id, statement, predicate, valid_from, valid_to FROM facts WHERE id = ANY(%s) "
            "ORDER BY recorded_at",
            (list(plan.fact_ids),),
        ).fetchall()
        referenced = {
            row["id"]
            for row in conn.execute(
                "SELECT DISTINCT unnest(ARRAY[subject_id, object_entity_id]) AS id FROM facts WHERE id = ANY(%s)",
                (list(plan.fact_ids),),
            ).fetchall()
        }
        entities = conn.execute(
            "SELECT id, name FROM entities WHERE id = ANY(%s) ORDER BY name", (list(plan.entity_ids),)
        ).fetchall()
        episode_ids = list(plan.delete_episode_ids | set(plan.redactions))
        episodes = conn.execute(
            "SELECT id, kind, content FROM episodes WHERE id = ANY(%s) ORDER BY occurred_at", (episode_ids,)
        ).fetchall()
        reads = self._reads_to_redact(conn, project, plan)
        return ErasePreview(
            target=request.target,
            facts=[PlannedFact(**row) for row in facts],
            entities=[
                PlannedEntity(
                    id=row["id"],
                    name=row["name"],
                    orphaned=row["id"] in referenced and request.target is not EraseTargetKind.ENTITY,
                )
                for row in entities
            ],
            episodes=[
                PlannedEpisode(
                    id=row["id"],
                    kind=row["kind"],
                    action="delete" if row["id"] in plan.delete_episode_ids else "redact",
                    excerpt=row["content"][:280],
                )
                for row in episodes
            ],
            scopes=plan.scope_ids,
            reads_to_redact=len(reads),
            probe_count=len(plan.probes),
            limitations=list(LIMITATIONS),
        )

    def _reads_to_redact(self, conn: Connection, project: Project, plan: ErasePlan) -> list[UUID]:
        texts = [probe.text for probe in plan.probes]
        found: set[UUID] = set()
        if plan.fact_ids:
            found.update(
                row["id"]
                for row in conn.execute(
                    "SELECT id FROM reads WHERE project_id = %s AND returned_fact_ids && %s::uuid[]",
                    (project.id, list(plan.fact_ids)),
                ).fetchall()
            )
        for text in texts:
            found.update(
                row["id"]
                for row in conn.execute(
                    "SELECT id FROM reads WHERE project_id = %s AND scope_id = ANY(%s) "
                    "AND strpos(lower(query), lower(%s)) > 0",
                    (project.id, plan.scan_scopes, text),
                ).fetchall()
            )
        return list(found)

    def _execute(
        self, conn: Connection, project: Project, request: EraseRequest, plan: ErasePlan, ctx: WriteContext
    ) -> tuple[dict[str, int], dict[str, int], UUID, dict[str, set[UUID]]]:
        fill = self._rt.settings.erase.redaction_fill
        target_ref = _target_ref(request)
        erasure = fetch_one(
            conn,
            "INSERT INTO erasures (project_id, scope_id, target_kind, target_ref, reason, verified, report, "
            "run_id, step) "
            "VALUES (%s, %s, %s, %s, %s, false, '{}'::jsonb, %s, %s) RETURNING id",
            (
                project.id,
                plan.scope_id,
                request.target.value,
                target_ref,
                request.reason,
                ctx.run_id,
                ctx.step,
            ),
        )
        erasure_id: UUID = erasure["id"]
        fact_rows = conn.execute(
            "SELECT id, lineage_id, scope_id, subject_id, predicate, statement FROM facts WHERE id = ANY(%s)",
            (list(plan.fact_ids),),
        ).fetchall()
        for row in fact_rows:
            self._tombstone(
                conn,
                erasure_id,
                project,
                row["scope_id"],
                "fact",
                row["id"],
                row["statement"],
                lineage_id=row["lineage_id"],
                subject_id=row["subject_id"],
                predicate=row["predicate"],
            )
        entity_rows = conn.execute(
            "SELECT id, scope_id, name FROM entities WHERE id = ANY(%s)", (list(plan.entity_ids),)
        ).fetchall()
        for row in entity_rows:
            self._tombstone(
                conn,
                erasure_id,
                project,
                row["scope_id"],
                "entity",
                row["id"],
                row["name"],
                subject_id=row["id"],
            )
        episode_rows = conn.execute(
            "SELECT id, scope_id, content FROM episodes WHERE id = ANY(%s)", (list(plan.delete_episode_ids),)
        ).fetchall()
        for row in episode_rows:
            self._tombstone(conn, erasure_id, project, row["scope_id"], "episode", row["id"], row["content"])
        add_fences(
            conn,
            erasure_id=erasure_id,
            project_id=project.id,
            entries=self._fence_entries(conn, project, request, plan),
        )
        reads = self._reads_to_redact(conn, project, plan)
        deleted = {
            "facts": conn.execute("DELETE FROM facts WHERE id = ANY(%s)", (list(plan.fact_ids),)).rowcount,
            "entities": conn.execute("DELETE FROM entities WHERE id = ANY(%s)", (list(plan.entity_ids),)).rowcount,
            "episodes": conn.execute(
                "DELETE FROM episodes WHERE id = ANY(%s)", (list(plan.delete_episode_ids),)
            ).rowcount,
            "scopes": 0,
        }
        redacted = {"episodes": 0, "reads": 0}
        for episode_id, spans in plan.redactions.items():
            episode_row = conn.execute(
                "SELECT content FROM episodes WHERE id = %s FOR UPDATE", (episode_id,)
            ).fetchone()
            if episode_row is None:
                continue
            conn.execute(
                "UPDATE episodes SET content = %s, redacted_at = now() WHERE id = %s",
                (redact(episode_row["content"], spans, fill), episode_id),
            )
            redacted["episodes"] += 1
        for read_id in reads:
            row = fetch_one(conn, "SELECT query FROM reads WHERE id = %s FOR UPDATE", (read_id,))
            query = row["query"]
            for probe in plan.probes:
                query = redact(query, find_all_casefold(query, probe.text), fill)
            conn.execute(
                "UPDATE reads SET query = %s, returned_fact_ids = ARRAY(SELECT unnest(returned_fact_ids) "
                "EXCEPT SELECT unnest(%s::uuid[])) WHERE id = %s",
                (query, list(plan.fact_ids), read_id),
            )
            redacted["reads"] += 1
        if plan.scope_ids:
            deleted["scopes"] = conn.execute("DELETE FROM scopes WHERE id = ANY(%s)", (plan.scope_ids,)).rowcount
        record_operation(
            conn,
            project_id=project.id,
            scope_id=plan.scope_id if plan.scope_id not in plan.scope_ids else None,
            kind=OperationKind.ERASE.value,
            rule=f"erase: {request.target.value} requested",
            ctx=ctx,
            fact_ids=sorted(plan.fact_ids),
            payload={"erasure_id": str(erasure_id), "deleted": deleted, "redacted": redacted},
        )
        erased_ids = {
            "facts": set(plan.fact_ids),
            "entities": set(plan.entity_ids),
            "episodes": set(plan.delete_episode_ids),
            "scopes": set(plan.scope_ids),
        }
        return deleted, redacted, erasure_id, erased_ids

    def _fence_entries(
        self, conn: Connection, project: Project, request: EraseRequest, plan: ErasePlan
    ) -> list[tuple[UUID, FenceKind, str]]:
        entries: list[tuple[UUID, FenceKind, str]] = []
        if request.target is EraseTargetKind.SCOPE:
            parent = conn.execute("SELECT parent_id FROM scopes WHERE id = %s", (plan.scope_id,)).fetchone()
            fence_scope = parent["parent_id"] if parent is not None and parent["parent_id"] else plan.scope_id
            for row in conn.execute(
                "SELECT content FROM episodes WHERE id = ANY(%s)", (list(plan.delete_episode_ids),)
            ).fetchall():
                entries.append((fence_scope, FenceKind.EPISODE, episode_fingerprint(row["content"])))
            return entries
        for row in conn.execute(
            "SELECT f.scope_id, f.statement, f.predicate, f.value_type, f.object_value, s.name AS subject_name, "
            "o.name AS object_name FROM facts f JOIN entities s ON s.id = f.subject_id "
            "LEFT JOIN entities o ON o.id = f.object_entity_id WHERE f.id = ANY(%s)",
            (list(plan.fact_ids),),
        ).fetchall():
            entries.append((row["scope_id"], FenceKind.STATEMENT, statement_fingerprint(row["statement"])))
            value_type = ValueType(row["value_type"])
            shown = (
                row["object_name"] if value_type is ValueType.ENTITY else display_value(value_type, row["object_value"])
            )
            entries.append(
                (row["scope_id"], FenceKind.CLAIM, claim_fingerprint(row["subject_name"], row["predicate"], shown))
            )
        for row in conn.execute(
            "SELECT a.scope_id, a.alias FROM entity_aliases a WHERE a.entity_id = ANY(%s)",
            (list(plan.target_entity_ids),),
        ).fetchall():
            entries.append((row["scope_id"], FenceKind.ENTITY, entity_fingerprint(row["alias"])))
        episode_ids = list(plan.delete_episode_ids | set(plan.redactions))
        for row in conn.execute("SELECT scope_id, content FROM episodes WHERE id = ANY(%s)", (episode_ids,)).fetchall():
            entries.append((row["scope_id"], FenceKind.EPISODE, episode_fingerprint(row["content"])))
        return entries

    def _tombstone(
        self,
        conn: Connection,
        erasure_id: UUID,
        project: Project,
        scope_id: UUID | None,
        kind: str,
        target_id: UUID,
        content: str,
        *,
        lineage_id: UUID | None = None,
        subject_id: UUID | None = None,
        predicate: str | None = None,
    ) -> None:
        conn.execute(
            "INSERT INTO tombstones (erasure_id, project_id, scope_id, target_kind, target_id, lineage_id, subject_id, "
            "predicate, content_hash) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                erasure_id,
                project.id,
                scope_id,
                kind,
                target_id,
                lineage_id,
                subject_id,
                predicate,
                content_hash(content),
            ),
        )

    def _verify(
        self,
        conn: Connection,
        project: Project,
        request: EraseRequest,
        plan: ErasePlan,
        erasure_id: UUID,
        erased_ids: dict[str, set[UUID]],
        deleted: dict[str, int],
        redacted: dict[str, int],
        vectors: dict[str, Sequence[float]],
    ) -> EraseReport:
        leftovers = {
            "facts": _count(conn, "SELECT count(*) AS n FROM facts WHERE id = ANY(%s)", erased_ids["facts"]),
            "fact_embeddings": _count(
                conn, "SELECT count(*) AS n FROM fact_embeddings WHERE fact_id = ANY(%s)", erased_ids["facts"]
            ),
            "fact_sources": _count(
                conn, "SELECT count(*) AS n FROM fact_sources WHERE fact_id = ANY(%s)", erased_ids["facts"]
            ),
            "entities": _count(conn, "SELECT count(*) AS n FROM entities WHERE id = ANY(%s)", erased_ids["entities"]),
            "entity_embeddings": _count(
                conn,
                "SELECT count(*) AS n FROM entity_embeddings WHERE entity_id = ANY(%s)",
                erased_ids["entities"],
            ),
            "episodes": _count(conn, "SELECT count(*) AS n FROM episodes WHERE id = ANY(%s)", erased_ids["episodes"]),
            "scopes": _count(conn, "SELECT count(*) AS n FROM scopes WHERE id = ANY(%s)", erased_ids["scopes"]),
        }
        surviving_scopes = [
            row["id"]
            for row in conn.execute(
                "SELECT id FROM scopes WHERE id = ANY(%s)",
                (list(dict.fromkeys([*plan.scan_scopes, plan.scope_id])),),
            ).fetchall()
        ]
        results: list[ProbeResult] = []
        threshold = self._rt.settings.erase.vector_probe_threshold
        model = self._rt.embedder.model_id
        for probe in plan.probes:
            hits = {
                "facts": _probe_count(
                    conn,
                    "SELECT count(*) AS n FROM facts WHERE scope_id = ANY(%s) AND "
                    "(strpos(lower(statement), lower(%s)) > 0 "
                    "OR strpos(lower(coalesce(object_value #>> '{}', '')), lower(%s)) > 0)",
                    (surviving_scopes, probe.text, probe.text),
                ),
                "entities": _probe_count(
                    conn,
                    "SELECT count(*) AS n FROM entity_aliases WHERE scope_id = ANY(%s) AND strpos(alias_norm, %s) > 0",
                    (surviving_scopes, normalize_text(probe.text)),
                ),
                "episodes": _probe_count(
                    conn,
                    "SELECT count(*) AS n FROM episodes WHERE scope_id = ANY(%s) "
                    "AND strpos(lower(content), lower(%s)) > 0",
                    (surviving_scopes, probe.text),
                ),
                "reads": _probe_count(
                    conn,
                    "SELECT count(*) AS n FROM reads WHERE project_id = %s AND strpos(lower(query), lower(%s)) > 0",
                    (project.id, probe.text),
                ),
                "operations": _probe_count(
                    conn,
                    "SELECT count(*) AS n FROM operations WHERE project_id = %s "
                    "AND strpos(lower(payload::text), lower(%s)) > 0",
                    (project.id, probe.text),
                ),
            }
            vector_hits = 0
            vector = vectors.get(probe.text)
            if vector is not None:
                vector_hits = _probe_count(
                    conn,
                    "SELECT count(*) AS n FROM fact_embeddings fe JOIN facts f ON f.id = fe.fact_id "
                    "WHERE f.scope_id = ANY(%s) AND fe.model = %s AND 1 - (fe.embedding <=> %s::vector) >= %s",
                    (surviving_scopes, model, vector_param(vector), threshold),
                )
            results.append(
                ProbeResult(
                    probe_hash=content_hash(probe.text),
                    source=probe.source,
                    severity=probe.severity,
                    hits={table: count for table, count in hits.items() if count},
                    vector_hits=vector_hits,
                )
            )
        required_clean = all(
            not result.hits and result.vector_hits == 0
            for result in results
            if result.severity is ProbeSeverity.REQUIRED
        )
        advisory_hits = sum(
            sum(result.hits.values()) for result in results if result.severity is ProbeSeverity.ADVISORY
        )
        erased_at = fetch_one(conn, "SELECT erased_at FROM erasures WHERE id = %s", (erasure_id,))["erased_at"]
        return EraseReport(
            erasure_id=erasure_id,
            target=request.target,
            verified=required_clean and not any(leftovers.values()),
            deleted=deleted,
            redacted=redacted,
            leftover_rows={table: count for table, count in leftovers.items() if count},
            probes=results,
            advisory_hits=advisory_hits,
            scanned_scopes=len(surviving_scopes),
            limitations=list(LIMITATIONS),
            erased_at=erased_at,
        )


def _target_ref(request: EraseRequest) -> str:
    if request.target is EraseTargetKind.FACT:
        return str(request.fact_id)
    if request.target is EraseTargetKind.ENTITY:
        return str(request.entity_id)
    if request.target is EraseTargetKind.EPISODE:
        return str(request.episode_id)
    if request.target is EraseTargetKind.TEXT:
        return "sha256:" + content_hash(request.text)
    return "scope"


def _count(conn: Connection, query: str, ids: set[UUID]) -> int:
    if not ids:
        return 0
    return int(fetch_one(conn, query, (list(ids),))["n"])


def _probe_count(conn: Connection, query: str, params: tuple[Any, ...]) -> int:
    return int(fetch_one(conn, query, params)["n"])


def hash_lock(project_id: UUID) -> int:
    return int.from_bytes(project_id.bytes[:8], "big", signed=True)
