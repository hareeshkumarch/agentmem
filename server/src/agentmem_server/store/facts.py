from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from agentmem_server.db.pool import Connection, fetch_one, vector_param
from agentmem_server.domain.enums import (
    Cardinality,
    ClaimOrigin,
    DisplayStatus,
    EndReason,
    FactStatus,
    TimePrecision,
    ValueType,
)
from agentmem_server.domain.errors import ConflictError, NotFoundError
from agentmem_server.domain.models import EntityRef, FactFilter, FactObjectView, FactView, SourceView, TimeFilter
from agentmem_server.domain.values import ScalarValue, display_value

FACT_SELECT = (
    "SELECT f.*, s.name AS subject_name, s.type AS subject_type, "
    "o.name AS object_name, o.type AS object_type FROM facts f "
    "JOIN entities s ON s.id = f.subject_id LEFT JOIN entities o ON o.id = f.object_entity_id"
)


@dataclass(frozen=True)
class NewFact:
    lineage_id: UUID | None
    project_id: UUID
    scope_id: UUID
    subject_id: UUID
    predicate: str
    cardinality: Cardinality
    object_entity_id: UUID | None
    object_value: ScalarValue | None
    value_type: ValueType
    statement: str
    confidence: float
    trust: int
    status: FactStatus
    valid_from: datetime | None
    valid_to: datetime | None
    valid_from_precision: TimePrecision
    origin: ClaimOrigin
    first_observed_at: datetime
    end_reason: EndReason | None = None


def display_status(
    status: FactStatus,
    end_reason: EndReason | None,
    superseded_at: datetime | None = None,
    believed_at: datetime | None = None,
) -> DisplayStatus:
    if status is FactStatus.RETRACTED:
        return DisplayStatus.RETRACTED
    if superseded_at is not None and (believed_at is None or superseded_at <= believed_at):
        return DisplayStatus.SUPERSEDED
    if status is FactStatus.CONTESTED:
        return DisplayStatus.CONTESTED
    if status is FactStatus.ENDED:
        return DisplayStatus.ENDED
    if end_reason in {EndReason.SUPERSEDED, EndReason.RESTATED}:
        return DisplayStatus.SUPERSEDED
    if end_reason is EndReason.EXPIRED:
        return DisplayStatus.EXPIRED
    if end_reason is EndReason.NEGATED:
        return DisplayStatus.ENDED
    return DisplayStatus.ACTIVE


def fact_from_row(row: dict[str, Any], believed_at: datetime | None = None) -> FactView:
    value_type = ValueType(row["value_type"])
    status = FactStatus(row["status"])
    end_reason = EndReason(row["end_reason"]) if row["end_reason"] is not None else None
    if value_type is ValueType.ENTITY:
        obj = FactObjectView(
            value_type=value_type,
            entity=EntityRef(id=row["object_entity_id"], name=row["object_name"], type=row["object_type"]),
            display=row["object_name"],
        )
    else:
        value: ScalarValue = row["object_value"]
        obj = FactObjectView(value_type=value_type, value=value, display=display_value(value_type, value))
    return FactView(
        id=row["id"],
        lineage_id=row["lineage_id"],
        scope_id=row["scope_id"],
        subject=EntityRef(id=row["subject_id"], name=row["subject_name"], type=row["subject_type"]),
        predicate=row["predicate"],
        cardinality=Cardinality(row["cardinality"]),
        object=obj,
        statement=row["statement"],
        confidence=float(row["confidence"]),
        trust=int(row["trust"]),
        status=status,
        end_reason=end_reason,
        display_status=display_status(status, end_reason, row["superseded_at"], believed_at),
        valid_from=row["valid_from"],
        valid_to=row["valid_to"],
        valid_from_precision=TimePrecision(row["valid_from_precision"]),
        recorded_at=row["recorded_at"],
        superseded_at=row["superseded_at"],
        superseded_by=row["superseded_by"],
        last_confirmed_at=row["last_confirmed_at"],
        reinforcement_count=int(row["reinforcement_count"]),
        origin=ClaimOrigin(row["origin"]),
    )


def time_clause(time: TimeFilter, alias: str = "f") -> tuple[str, list[Any]]:
    clauses: list[str] = [f"{alias}.status IN ('asserted', 'contested')"]
    params: list[Any] = []
    if time.known_at is not None:
        clauses.append(f"{alias}.recorded_at <= %s AND ({alias}.superseded_at IS NULL OR {alias}.superseded_at > %s)")
        params.extend([time.known_at, time.known_at])
    else:
        clauses.append(f"{alias}.superseded_at IS NULL")
    if not time.include_history:
        instant = time.as_of or time.known_at
        if instant is None:
            clauses.append(
                f"({alias}.valid_from IS NULL OR {alias}.valid_from <= now()) "
                f"AND ({alias}.valid_to IS NULL OR {alias}.valid_to > now())"
            )
        else:
            clauses.append(
                f"(({alias}.valid_from IS NULL AND ({alias}.first_observed_at IS NULL "
                f"OR {alias}.first_observed_at <= %s OR {alias}.valid_to <= {alias}.first_observed_at)) "
                f"OR {alias}.valid_from <= %s) "
                f"AND ({alias}.valid_to IS NULL OR {alias}.valid_to > %s)"
            )
            params.extend([instant, instant, instant])
    return " AND ".join(clauses), params


MERGED_CHAIN = (
    "ARRAY(WITH RECURSIVE chain (id, merged_into) AS ("
    "SELECT id, merged_into FROM entities WHERE id = ANY(%s) "
    "UNION SELECT e.id, e.merged_into FROM entities e JOIN chain c ON e.id = c.merged_into) SELECT id FROM chain)"
)


@dataclass(frozen=True)
class Clause:
    where: str
    params: list[Any]


def fact_clause(
    time: TimeFilter, filters: FactFilter | None = None, alias: str = "f", predicates: Sequence[str] | None = None
) -> Clause:
    where, params = time_clause(time, alias)
    parts = [where]
    if predicates:
        parts.append(f"{alias}.predicate = ANY(%s)")
        params.append(list(predicates))
    if filters is not None and filters.entity_ids:
        parts.append(f"({alias}.subject_id = ANY({MERGED_CHAIN}) OR {alias}.object_entity_id = ANY({MERGED_CHAIN}))")
        params.extend([list(filters.entity_ids), list(filters.entity_ids)])
    if filters is not None and filters.statuses:
        parts.append(f"{alias}.status = ANY(%s::fact_status[])")
        params.append([status.value for status in filters.statuses])
    return Clause(" AND ".join(parts), params)


def lock_current(conn: Connection, scope_id: UUID, subject_id: UUID, predicate: str) -> list[dict[str, Any]]:
    return conn.execute(
        "SELECT id, lineage_id, object_entity_id, object_value, value_type, trust, confidence, status, "
        "valid_from, valid_to, end_reason, origin, recorded_at FROM facts "
        "WHERE scope_id = %s AND subject_id = %s AND predicate = %s "
        "AND superseded_at IS NULL AND status <> 'retracted' ORDER BY valid_from NULLS FIRST FOR UPDATE",
        (scope_id, subject_id, predicate),
    ).fetchall()


def write_stamp(conn: Connection, locked: Sequence[Mapping[str, Any]]) -> datetime:
    row = fetch_one(conn, "SELECT clock_timestamp() AS now")
    stamp: datetime = row["now"]
    for item in locked:
        floor: datetime = item["recorded_at"] + timedelta(microseconds=1)
        stamp = max(stamp, floor)
    return stamp


def insert_fact(conn: Connection, fact: NewFact, stamp: datetime) -> UUID:
    row = fetch_one(
        conn,
        "INSERT INTO facts (lineage_id, project_id, scope_id, subject_id, predicate, cardinality, object_entity_id, "
        "object_value, value_type, statement, confidence, trust, status, valid_from, valid_to, valid_from_precision, "
        "origin, recorded_at, last_confirmed_at, end_reason, first_observed_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "RETURNING id",
        (
            fact.lineage_id or uuid4(),
            fact.project_id,
            fact.scope_id,
            fact.subject_id,
            fact.predicate,
            fact.cardinality.value,
            fact.object_entity_id,
            Jsonb(fact.object_value) if fact.object_value is not None else None,
            fact.value_type.value,
            fact.statement,
            fact.confidence,
            fact.trust,
            fact.status.value,
            fact.valid_from,
            fact.valid_to,
            fact.valid_from_precision.value,
            fact.origin.value,
            stamp,
            stamp,
            fact.end_reason.value if fact.end_reason is not None else None,
            fact.first_observed_at,
        ),
    )
    fact_id: UUID = row["id"]
    return fact_id


def new_version(
    conn: Connection,
    fact_id: UUID,
    *,
    status: FactStatus,
    valid_to: datetime | None,
    end_reason: EndReason | None,
    stamp: datetime,
) -> UUID:
    closed = conn.execute(
        "UPDATE facts SET superseded_at = %s WHERE id = %s AND superseded_at IS NULL", (stamp, fact_id)
    ).rowcount
    if closed != 1:
        raise ConflictError("the fact changed while this write was running")
    row = fetch_one(
        conn,
        "INSERT INTO facts (lineage_id, project_id, scope_id, subject_id, predicate, cardinality, object_entity_id, "
        "object_value, value_type, statement, confidence, trust, status, end_reason, valid_from, valid_to, "
        "valid_from_precision, last_confirmed_at, reinforcement_count, origin, recorded_at, first_observed_at) "
        "SELECT lineage_id, project_id, scope_id, subject_id, predicate, cardinality, object_entity_id, object_value, "
        "value_type, statement, confidence, trust, %s, %s, valid_from, %s, valid_from_precision, last_confirmed_at, "
        "reinforcement_count, origin, %s, first_observed_at FROM facts WHERE id = %s RETURNING id",
        (status.value, end_reason.value if end_reason is not None else None, valid_to, stamp, fact_id),
    )
    version_id: UUID = row["id"]
    conn.execute("UPDATE facts SET superseded_by = %s WHERE id = %s", (version_id, fact_id))
    conn.execute(
        "INSERT INTO fact_embeddings (fact_id, model, embedding) SELECT %s, model, embedding "
        "FROM fact_embeddings WHERE fact_id = %s",
        (version_id, fact_id),
    )
    conn.execute(
        "INSERT INTO fact_sources (fact_id, episode_id, span_start, span_end, extractor_version, created_at) "
        "SELECT %s, episode_id, span_start, span_end, extractor_version, created_at FROM fact_sources "
        "WHERE fact_id = %s",
        (version_id, fact_id),
    )
    return version_id


def reinforce(conn: Connection, fact_id: UUID, confidence: float, stamp: datetime, observed_at: datetime) -> None:
    conn.execute(
        "UPDATE facts SET confidence = %s, last_confirmed_at = greatest(last_confirmed_at, %s), "
        "first_observed_at = least(coalesce(first_observed_at, %s), %s), "
        "reinforcement_count = reinforcement_count + 1 WHERE id = %s",
        (confidence, stamp, observed_at, observed_at, fact_id),
    )


def add_source(
    conn: Connection,
    fact_id: UUID,
    episode_id: UUID,
    span: tuple[int, int] | None,
    extractor_version: str,
) -> None:
    conn.execute(
        "INSERT INTO fact_sources (fact_id, episode_id, span_start, span_end, extractor_version) "
        "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (fact_id, episode_id) DO NOTHING",
        (fact_id, episode_id, span[0] if span else None, span[1] if span else None, extractor_version),
    )


def add_embedding(conn: Connection, fact_id: UUID, model: str, vector: Sequence[float]) -> None:
    conn.execute(
        "INSERT INTO fact_embeddings (fact_id, model, embedding) VALUES (%s, %s, %s::vector) "
        "ON CONFLICT (fact_id, model) DO UPDATE SET embedding = EXCLUDED.embedding",
        (fact_id, model, vector_param(vector)),
    )


def get_fact(conn: Connection, fact_id: UUID, visible: Sequence[UUID]) -> FactView:
    row = conn.execute(f"{FACT_SELECT} WHERE f.id = %s AND f.scope_id = ANY(%s)", (fact_id, list(visible))).fetchone()
    if row is None:
        raise NotFoundError("fact not found in this scope")
    return fact_from_row(row)


@dataclass(frozen=True)
class RankFields:
    id: UUID
    confidence: float
    last_confirmed_at: datetime
    subject_id: UUID
    object_entity_id: UUID | None
    sameness: tuple[Any, ...]


def rank_fields(conn: Connection, fact_ids: Sequence[UUID]) -> dict[UUID, RankFields]:
    if not fact_ids:
        return {}
    rows = conn.execute(
        "SELECT f.id, f.confidence, f.last_confirmed_at, f.subject_id, f.predicate, f.value_type, f.object_value,"
        " f.object_entity_id,"
        " o.name AS object_name, f.valid_from, f.valid_to, f.status FROM facts f"
        " LEFT JOIN entities o ON o.id = f.object_entity_id WHERE f.id = ANY(%s)",
        (list(fact_ids),),
    ).fetchall()
    fields: dict[UUID, RankFields] = {}
    for row in rows:
        value_type = ValueType(row["value_type"])
        shown = row["object_name"] if value_type is ValueType.ENTITY else display_value(value_type, row["object_value"])
        fields[row["id"]] = RankFields(
            id=row["id"],
            confidence=float(row["confidence"]),
            last_confirmed_at=row["last_confirmed_at"],
            subject_id=row["subject_id"],
            object_entity_id=row["object_entity_id"],
            sameness=(
                row["subject_id"],
                row["predicate"],
                shown,
                row["valid_from"],
                row["valid_to"],
                FactStatus(row["status"]),
            ),
        )
    return fields


def get_facts(conn: Connection, fact_ids: Sequence[UUID], believed_at: datetime | None = None) -> list[FactView]:
    if not fact_ids:
        return []
    rows = conn.execute(f"{FACT_SELECT} WHERE f.id = ANY(%s)", (list(fact_ids),)).fetchall()
    by_id = {row["id"]: fact_from_row(row, believed_at) for row in rows}
    return [by_id[fact_id] for fact_id in fact_ids if fact_id in by_id]


def lineage_versions(conn: Connection, lineage_id: UUID, visible: Sequence[UUID]) -> list[FactView]:
    rows = conn.execute(
        f"{FACT_SELECT} WHERE f.lineage_id = %s AND f.scope_id = ANY(%s) ORDER BY f.recorded_at, f.id",
        (lineage_id, list(visible)),
    ).fetchall()
    return [fact_from_row(row) for row in rows]


def entity_facts(
    conn: Connection, entity_id: UUID, visible: Sequence[UUID], include_superseded_beliefs: bool
) -> list[FactView]:
    belief = "" if include_superseded_beliefs else " AND f.superseded_at IS NULL"
    rows = conn.execute(
        f"{FACT_SELECT} WHERE (f.subject_id = %s OR f.object_entity_id = %s) AND f.scope_id = ANY(%s){belief} "
        "ORDER BY f.predicate, f.valid_from NULLS FIRST, f.recorded_at",
        (entity_id, entity_id, list(visible)),
    ).fetchall()
    return [fact_from_row(row) for row in rows]


def query_facts(
    conn: Connection,
    visible: Sequence[UUID],
    time: TimeFilter,
    *,
    entity_id: UUID | None,
    predicate: str | None,
    statuses: Sequence[FactStatus] | None,
    limit: int,
    offset: int,
) -> list[FactView]:
    where, params = time_clause(time)
    sql = f"{FACT_SELECT} WHERE f.scope_id = ANY(%s) AND {where}"
    args: list[Any] = [list(visible), *params]
    if entity_id is not None:
        sql += f" AND (f.subject_id = ANY({MERGED_CHAIN}) OR f.object_entity_id = ANY({MERGED_CHAIN}))"
        args.extend([[entity_id], [entity_id]])
    if predicate is not None:
        sql += " AND f.predicate = %s"
        args.append(predicate)
    if statuses:
        sql += " AND f.status = ANY(%s::fact_status[])"
        args.append([status.value for status in statuses])
    sql += " ORDER BY s.name, f.predicate, f.valid_from NULLS FIRST, f.id LIMIT %s OFFSET %s"
    args.extend([limit, offset])
    return [fact_from_row(row, time.known_at) for row in conn.execute(sql, args).fetchall()]


def fact_sources(conn: Connection, fact_id: UUID) -> list[SourceView]:
    return sources_for(conn, [fact_id]).get(fact_id, [])


def sources_for(conn: Connection, fact_ids: Sequence[UUID]) -> dict[UUID, list[SourceView]]:
    if not fact_ids:
        return {}
    rows = conn.execute(
        "SELECT fs.*, e.kind, e.author, e.run_id, e.step, e.occurred_at, e.content, e.redacted_at "
        "FROM fact_sources fs JOIN episodes e ON e.id = fs.episode_id WHERE fs.fact_id = ANY(%s) "
        "ORDER BY fs.fact_id, fs.created_at",
        (list(fact_ids),),
    ).fetchall()
    views: dict[UUID, list[SourceView]] = {}
    for row in rows:
        excerpt: str | None = None
        if row["span_start"] is not None:
            excerpt = row["content"][row["span_start"] : row["span_end"]]
        views.setdefault(row["fact_id"], []).append(
            SourceView(
                episode_id=row["episode_id"],
                kind=row["kind"],
                author=row["author"],
                run_id=row["run_id"],
                step=row["step"],
                occurred_at=row["occurred_at"],
                span_start=row["span_start"],
                span_end=row["span_end"],
                excerpt=excerpt,
                extractor_version=row["extractor_version"],
                redacted=row["redacted_at"] is not None,
            )
        )
    return views
