from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from agentmem_server.db.pool import Connection, fetch_one, vector_param
from agentmem_server.domain.errors import NotFoundError, ValidationFailedError
from agentmem_server.domain.models import EntityRef, EntityView
from agentmem_server.domain.values import normalize_text, number_tokens, stable_lock_key


@dataclass(frozen=True)
class EntityMatch:
    entity: EntityRef
    method: str
    score: float
    created: bool


@dataclass(frozen=True)
class EntityThresholds:
    trigram: float
    embedding: float
    margin: float
    review_trigram: float
    review_embedding: float
    numbers_must_match: bool = True


@dataclass(frozen=True)
class _Candidate:
    row: dict[str, Any]
    trigram: float
    embedding: float
    thresholds: EntityThresholds

    @property
    def strength(self) -> float:
        return max(self.trigram / self.thresholds.trigram, self.embedding / self.thresholds.embedding)

    @property
    def method(self) -> str:
        return (
            "trigram"
            if self.trigram / self.thresholds.trigram >= self.embedding / self.thresholds.embedding
            else "embedding"
        )

    @property
    def score(self) -> float:
        return self.trigram if self.method == "trigram" else self.embedding


def _type_compatible(wanted: str | None, actual: str | None) -> bool:
    return wanted is None or actual is None or normalize_text(wanted) == normalize_text(actual)


def _ref(row: dict[str, Any]) -> EntityRef:
    return EntityRef(id=row["id"], name=row["name"], type=row["type"])


def get_entity(conn: Connection, entity_id: UUID, visible: Sequence[UUID]) -> EntityRef:
    row = conn.execute(
        "SELECT id, name, type FROM entities WHERE id = %s AND scope_id = ANY(%s) AND merged_into IS NULL",
        (entity_id, list(visible)),
    ).fetchone()
    if row is None:
        raise NotFoundError("entity not found in this scope")
    return _ref(row)


def _exact(conn: Connection, visible: Sequence[UUID], alias_norm: str) -> list[dict[str, Any]]:
    return conn.execute(
        "SELECT DISTINCT e.id, e.name, e.type, e.created_at FROM entity_aliases a "
        "JOIN entities e ON e.id = a.entity_id "
        "WHERE a.scope_id = ANY(%s) AND a.alias_norm = %s AND e.merged_into IS NULL ORDER BY e.created_at",
        (list(visible), alias_norm),
    ).fetchall()


def _candidates(
    conn: Connection,
    visible: Sequence[UUID],
    alias_norm: str,
    model: str,
    vector: Sequence[float],
    thresholds: EntityThresholds,
) -> list[_Candidate]:
    rows = conn.execute(
        "WITH lexical AS ("
        " SELECT a.entity_id, max(similarity(a.alias_norm, %(alias)s)) AS trigram FROM entity_aliases a"
        " WHERE a.scope_id = ANY(%(visible)s) AND similarity(a.alias_norm, %(alias)s) >= %(review_trigram)s"
        " GROUP BY a.entity_id"
        "), semantic AS ("
        " SELECT ee.entity_id, 1 - (ee.embedding <=> %(vector)s::vector) AS embedding FROM entity_embeddings ee"
        " JOIN entities e ON e.id = ee.entity_id"
        " WHERE e.scope_id = ANY(%(visible)s) AND ee.model = %(model)s"
        " AND 1 - (ee.embedding <=> %(vector)s::vector) >= %(review_embedding)s"
        ") SELECT e.id, e.name, e.type, coalesce(l.trigram, 0) AS trigram, coalesce(s.embedding, 0) AS embedding,"
        " (SELECT array_agg(x.alias_norm) FROM entity_aliases x WHERE x.entity_id = e.id) AS aliases"
        " FROM entities e LEFT JOIN lexical l ON l.entity_id = e.id LEFT JOIN semantic s ON s.entity_id = e.id"
        " WHERE (l.entity_id IS NOT NULL OR s.entity_id IS NOT NULL) AND e.merged_into IS NULL",
        {
            "alias": alias_norm,
            "visible": list(visible),
            "review_trigram": thresholds.review_trigram,
            "vector": vector_param(vector),
            "model": model,
            "review_embedding": thresholds.review_embedding,
        },
    ).fetchall()
    wanted = number_tokens(alias_norm)
    found = [
        _Candidate(row, float(row["trigram"]), float(row["embedding"]), thresholds)
        for row in rows
        if not thresholds.numbers_must_match
        or any(number_tokens(alias) == wanted for alias in (row["aliases"] or [row["name"]]))
    ]
    return sorted(found, key=lambda candidate: (-candidate.strength, str(candidate.row["id"])))


def resolve_or_create_entity(
    conn: Connection,
    *,
    write_scope: UUID,
    visible: Sequence[UUID],
    name: str,
    entity_type: str | None,
    model: str,
    vector: Sequence[float],
    thresholds: EntityThresholds,
) -> EntityMatch:
    clean = " ".join(name.split())
    alias_norm = normalize_text(clean)
    if not alias_norm:
        raise ValidationFailedError("entity names cannot be empty")
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (stable_lock_key("entity", str(write_scope), alias_norm),))
    exact = [row for row in _exact(conn, visible, alias_norm) if _type_compatible(entity_type, row["type"])]
    if entity_type is not None and len(exact) > 1:
        typed = [row for row in exact if row["type"] is not None]
        exact = typed or exact
    if len(exact) == 1:
        return EntityMatch(_ref(exact[0]), "alias", 1.0, created=False)
    if len(exact) > 1:
        created = create_entity(conn, write_scope, clean, entity_type, model, vector)
        record_candidates(conn, created.id, [(row["id"], "alias", 1.0) for row in exact])
        return EntityMatch(created, "created_ambiguous", 0.0, created=True)
    candidates = [
        candidate
        for candidate in _candidates(conn, visible, alias_norm, model, vector, thresholds)
        if _type_compatible(entity_type, candidate.row["type"])
    ]
    best = candidates[0] if candidates else None
    runner_up = candidates[1] if len(candidates) > 1 else None
    if (
        best is not None
        and best.strength >= 1.0
        and (runner_up is None or best.strength - runner_up.strength >= thresholds.margin)
    ):
        add_alias(conn, best.row["id"], write_scope, clean)
        return EntityMatch(_ref(best.row), best.method, best.score, created=False)
    created = create_entity(conn, write_scope, clean, entity_type, model, vector)
    if candidates:
        record_candidates(conn, created.id, [(c.row["id"], c.method, c.score) for c in candidates])
        return EntityMatch(created, "created_ambiguous", 0.0, created=True)
    return EntityMatch(created, "created", 1.0, created=True)


def record_candidates(conn: Connection, entity_id: UUID, candidates: Sequence[tuple[UUID, str, float]]) -> None:
    for candidate_id, method, score in candidates:
        conn.execute(
            "INSERT INTO entity_candidates (entity_id, candidate_id, method, score) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (entity_id, candidate_id) DO NOTHING",
            (entity_id, candidate_id, method, score),
        )


def create_entity(
    conn: Connection, scope_id: UUID, name: str, entity_type: str | None, model: str, vector: Sequence[float]
) -> EntityRef:
    row = fetch_one(
        conn,
        "INSERT INTO entities (scope_id, name, type) VALUES (%s, %s, %s) RETURNING id, name, type",
        (scope_id, name, entity_type),
    )
    add_alias(conn, row["id"], scope_id, name)
    conn.execute(
        "INSERT INTO entity_embeddings (entity_id, model, embedding) VALUES (%s, %s, %s::vector) "
        "ON CONFLICT (entity_id, model) DO UPDATE SET embedding = EXCLUDED.embedding",
        (row["id"], model, vector_param(vector)),
    )
    return _ref(row)


def add_alias(conn: Connection, entity_id: UUID, scope_id: UUID, alias: str) -> None:
    alias_norm = normalize_text(alias)
    if not alias_norm:
        raise ValidationFailedError("aliases cannot be empty")
    conn.execute(
        "INSERT INTO entity_aliases (entity_id, scope_id, alias, alias_norm) VALUES (%s, %s, %s, %s) "
        "ON CONFLICT (entity_id, alias_norm) DO NOTHING",
        (entity_id, scope_id, " ".join(alias.split()), alias_norm),
    )


def list_entities(
    conn: Connection, visible: Sequence[UUID], query: str | None, limit: int, offset: int
) -> list[EntityView]:
    params: list[Any] = [list(visible)]
    filter_sql = ""
    if query is not None and normalize_text(query):
        filter_sql = (
            " AND EXISTS (SELECT 1 FROM entity_aliases a WHERE a.entity_id = e.id AND strpos(a.alias_norm, %s) > 0)"
        )
        params.append(normalize_text(query))
    params.extend([limit, offset])
    rows = conn.execute(
        "SELECT e.id, e.scope_id, e.name, e.type, e.created_at, "
        "coalesce(array_agg(a.alias ORDER BY a.alias) FILTER (WHERE a.alias IS NOT NULL), '{}') AS aliases "
        "FROM entities e LEFT JOIN entity_aliases a ON a.entity_id = e.id "
        f"WHERE e.scope_id = ANY(%s) AND e.merged_into IS NULL{filter_sql} "
        "GROUP BY e.id ORDER BY e.name, e.id LIMIT %s OFFSET %s",
        params,
    ).fetchall()
    return [
        EntityView(
            id=row["id"],
            scope_id=row["scope_id"],
            name=row["name"],
            type=row["type"],
            aliases=list(row["aliases"]),
            created_at=row["created_at"],
        )
        for row in rows
    ]


def entities_named_in(conn: Connection, visible: Sequence[UUID], text: str, threshold: float) -> list[UUID]:
    normalized = normalize_text(text)
    if not normalized:
        return []
    rows = conn.execute(
        "SELECT DISTINCT a.entity_id FROM entity_aliases a JOIN entities e ON e.id = a.entity_id "
        "WHERE a.scope_id = ANY(%s) AND e.merged_into IS NULL AND word_similarity(a.alias_norm, %s) >= %s",
        (list(visible), normalized, threshold),
    ).fetchall()
    return [row["entity_id"] for row in rows]
