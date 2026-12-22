from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg import sql

from agentmem_server.db.pool import Connection, fetch_one, vector_param
from agentmem_server.domain.errors import NotFoundError, ValidationFailedError
from agentmem_server.domain.models import EntityRef, EntityView
from agentmem_server.domain.values import normalize_text, number_tokens, stable_lock_key
from agentmem_server.store.vector_index import ENTITY_VECTORS, IndexShape, estimated_rows

SHORT_ALIAS_TRIGRAMS = 4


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
    semantic_limit: int = 50
    index: VectorWindow | None = None


@dataclass(frozen=True)
class VectorWindow:
    shape: IndexShape
    min_rows: int
    overfetch: int
    growth: int
    max_ef_search: int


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


def _semantic_exact(
    conn: Connection, visible: Sequence[UUID], model: str, vector: Sequence[float], thresholds: EntityThresholds
) -> list[tuple[UUID, float]]:
    rows = conn.execute(
        "SELECT ee.entity_id, 1 - (ee.embedding <=> %(vector)s::vector) AS similarity FROM entity_embeddings ee"
        " JOIN entities e ON e.id = ee.entity_id"
        " WHERE e.scope_id = ANY(%(visible)s) AND e.merged_into IS NULL AND ee.model = %(model)s"
        " AND ee.embedding <=> %(vector)s::vector <= %(distance)s"
        " ORDER BY ee.embedding <=> %(vector)s::vector, ee.entity_id LIMIT %(limit)s",
        {
            "vector": vector_param(vector),
            "visible": list(visible),
            "model": model,
            "distance": 1 - thresholds.review_embedding,
            "limit": thresholds.semantic_limit,
        },
    ).fetchall()
    return [(row["entity_id"], float(row["similarity"])) for row in rows]


def _visible_entity_embeddings(conn: Connection, model: str) -> int:
    row = conn.execute("SELECT count(*) AS n FROM entity_embeddings WHERE model = %s", (model,)).fetchone()
    return int(row["n"]) if row is not None else 0


def _semantic_indexed(
    conn: Connection,
    visible: Sequence[UUID],
    model: str,
    vector: Sequence[float],
    thresholds: EntityThresholds,
    window: VectorWindow,
) -> list[tuple[UUID, float]] | None:
    if len(vector) != window.shape.dimensions:
        return None
    query = sql.SQL(
        "WITH nearest AS ("
        " SELECT ee.entity_id, ee.embedding::{cast} <=> %(vector)s::{cast} AS distance"
        " FROM entity_embeddings ee WHERE ee.model = {model}"
        " ORDER BY ee.embedding::{cast} <=> %(vector)s::{cast} LIMIT %(window)s"
        "), hits AS ("
        " SELECT n.entity_id, n.distance FROM nearest n JOIN entities e ON e.id = n.entity_id"
        " WHERE e.scope_id = ANY(%(visible)s) AND e.merged_into IS NULL AND n.distance <= %(distance)s"
        " ORDER BY n.distance, n.entity_id LIMIT %(limit)s"
        ") SELECT (SELECT count(*) FROM nearest) AS fetched, (SELECT max(distance) FROM nearest) AS farthest,"
        " coalesce((SELECT array_agg(entity_id ORDER BY distance, entity_id) FROM hits), '{{}}'::uuid[]) AS ids,"
        " coalesce((SELECT array_agg(1 - distance ORDER BY distance, entity_id) FROM hits), '{{}}'::float8[])"
        " AS similarities"
    ).format(cast=window.shape.cast, model=sql.Literal(model))
    max_distance = 1 - thresholds.review_embedding
    fetch = thresholds.semantic_limit * window.overfetch
    while True:
        size = min(fetch, window.max_ef_search)
        conn.execute(sql.SQL("SET LOCAL hnsw.ef_search = {}").format(sql.Literal(size)))
        row = conn.execute(
            query,
            {
                "vector": vector_param(vector),
                "window": size,
                "visible": list(visible),
                "distance": max_distance,
                "limit": thresholds.semantic_limit,
            },
        ).fetchone()
        if row is None:
            return None
        found = list(zip(row["ids"], (float(value) for value in row["similarities"]), strict=True))
        exhausted = row["fetched"] < size and row["fetched"] >= _visible_entity_embeddings(conn, model)
        beyond = row["farthest"] is not None and float(row["farthest"]) > max_distance
        if len(found) >= thresholds.semantic_limit or exhausted or beyond:
            return found
        if size >= window.max_ef_search:
            return None
        fetch = size * window.growth


def _semantic(
    conn: Connection, visible: Sequence[UUID], model: str, vector: Sequence[float], thresholds: EntityThresholds
) -> list[tuple[UUID, float]]:
    window = thresholds.index
    if window is not None and estimated_rows(conn, ENTITY_VECTORS) >= window.min_rows:
        found = _semantic_indexed(conn, visible, model, vector, thresholds, window)
        if found is not None:
            return found
    return _semantic_exact(conn, visible, model, vector, thresholds)


def _candidates(
    conn: Connection,
    visible: Sequence[UUID],
    alias_norm: str,
    model: str,
    vector: Sequence[float],
    thresholds: EntityThresholds,
) -> list[_Candidate]:
    semantic = _semantic(conn, visible, model, vector, thresholds)
    rows = conn.execute(
        "WITH wanted AS (SELECT show_trgm(%(alias)s) AS grams),"
        " shared AS MATERIALIZED ("
        " SELECT t.entity_id, t.alias_norm FROM entity_alias_trigrams t, wanted w"
        " WHERE t.trigram = ANY(w.grams) AND t.scope_id = ANY(%(visible)s)"
        " GROUP BY t.entity_id, t.alias_norm, t.trigrams, w.grams"
        " HAVING count(*)::real / (t.trigrams + cardinality(w.grams) - count(*))::real >= %(trigram)s"
        "), lexical AS ("
        " SELECT s.entity_id, max(similarity(s.alias_norm, %(alias)s)) AS trigram FROM shared s"
        " WHERE similarity(s.alias_norm, %(alias)s) >= %(trigram)s GROUP BY s.entity_id"
        "), semantic AS ("
        " SELECT s.entity_id, s.embedding FROM unnest(%(ids)s::uuid[], %(scores)s::float8[]) AS s(entity_id, embedding)"
        "), found AS (SELECT entity_id FROM lexical UNION SELECT entity_id FROM semantic"
        ") SELECT e.id, e.name, e.type, coalesce(l.trigram, 0) AS trigram, coalesce(s.embedding, 0) AS embedding,"
        " (SELECT array_agg(x.alias_norm) FROM entity_aliases x WHERE x.entity_id = e.id) AS aliases"
        " FROM found JOIN entities e ON e.id = found.entity_id"
        " LEFT JOIN lexical l ON l.entity_id = e.id LEFT JOIN semantic s ON s.entity_id = e.id"
        " WHERE e.merged_into IS NULL",
        {
            "alias": alias_norm,
            "visible": list(visible),
            "trigram": thresholds.review_trigram,
            "ids": [entity_id for entity_id, _ in semantic],
            "scores": [score for _, score in semantic],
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


def _exact_matches(
    conn: Connection, visible: Sequence[UUID], alias_norm: str, entity_type: str | None
) -> list[dict[str, Any]]:
    exact = [row for row in _exact(conn, visible, alias_norm) if _type_compatible(entity_type, row["type"])]
    if entity_type is not None and len(exact) > 1:
        typed = [row for row in exact if row["type"] is not None]
        return typed or exact
    return exact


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
    unlocked = _exact_matches(conn, visible, alias_norm, entity_type)
    if len(unlocked) == 1:
        return EntityMatch(_ref(unlocked[0]), "alias", 1.0, created=False)
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (stable_lock_key("entity", str(write_scope), alias_norm),))
    exact = _exact_matches(conn, visible, alias_norm, entity_type)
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


def follow_merges(conn: Connection, entity_id: UUID, visible: Sequence[UUID]) -> EntityRef | None:
    row = conn.execute(
        "WITH RECURSIVE chain AS ("
        " SELECT id, name, type, scope_id, merged_into FROM entities WHERE id = %s"
        " UNION"
        " SELECT e.id, e.name, e.type, e.scope_id, e.merged_into FROM entities e"
        " JOIN chain c ON e.id = c.merged_into"
        ") SELECT id, name, type FROM chain WHERE merged_into IS NULL AND scope_id = ANY(%s)",
        (entity_id, list(visible)),
    ).fetchone()
    return _ref(row) if row is not None else None


def create_distinct_entity(
    conn: Connection,
    *,
    write_scope: UUID,
    visible: Sequence[UUID],
    name: str,
    entity_type: str | None,
    model: str,
    vector: Sequence[float],
) -> EntityRef:
    clean = " ".join(name.split())
    alias_norm = normalize_text(clean)
    if not alias_norm:
        raise ValidationFailedError("entity names cannot be empty")
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (stable_lock_key("entity", str(write_scope), alias_norm),))
    namesakes = _exact(conn, visible, alias_norm)
    created = create_entity(conn, write_scope, clean, entity_type, model, vector)
    record_candidates(conn, created.id, [(row["id"], "alias", 1.0) for row in namesakes])
    return created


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
    store_embedding(conn, row["id"], model, vector)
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


def entity_view(conn: Connection, entity_id: UUID, visible: Sequence[UUID]) -> EntityView:
    row = conn.execute(
        "SELECT e.id, e.scope_id, e.name, e.type, e.created_at, "
        "array_agg(a.alias ORDER BY a.alias) FILTER (WHERE a.alias IS NOT NULL) AS aliases "
        "FROM entities e LEFT JOIN entity_aliases a ON a.entity_id = e.id "
        "WHERE e.id = %s AND e.scope_id = ANY(%s) AND e.merged_into IS NULL GROUP BY e.id",
        (entity_id, list(visible)),
    ).fetchone()
    if row is None:
        raise NotFoundError("entity not found in this scope")
    return EntityView(
        id=row["id"],
        scope_id=row["scope_id"],
        name=row["name"],
        type=row["type"],
        aliases=list(row["aliases"] or []),
        created_at=row["created_at"],
    )


def other_owners(conn: Connection, visible: Sequence[UUID], alias: str, entity_id: UUID) -> list[EntityRef]:
    return [_ref(row) for row in _exact(conn, visible, normalize_text(alias)) if row["id"] != entity_id]


def remove_alias(conn: Connection, entity_id: UUID, alias: str) -> str | None:
    row = conn.execute(
        "DELETE FROM entity_aliases WHERE entity_id = %s AND alias_norm = %s RETURNING alias",
        (entity_id, normalize_text(alias)),
    ).fetchone()
    return row["alias"] if row is not None else None


def store_embedding(conn: Connection, entity_id: UUID, model: str, vector: Sequence[float]) -> None:
    conn.execute(
        "INSERT INTO entity_embeddings (entity_id, model, embedding) VALUES (%s, %s, %s::vector) "
        "ON CONFLICT (entity_id, model) DO UPDATE SET embedding = EXCLUDED.embedding",
        (entity_id, model, vector_param(vector)),
    )


def entities_named_in(
    conn: Connection, visible: Sequence[UUID], text: str, threshold: float, *, numbers_must_match: bool
) -> list[UUID]:
    normalized = normalize_text(text)
    if not normalized:
        return []
    rows = conn.execute(
        "WITH shared AS MATERIALIZED ("
        " SELECT t.entity_id, t.alias_norm, t.trigrams FROM entity_alias_trigrams t"
        " WHERE t.trigram = ANY(show_trgm(%(text)s)) AND t.scope_id = ANY(%(visible)s)"
        " GROUP BY t.entity_id, t.alias_norm, t.trigrams"
        " HAVING count(*)::real / t.trigrams::real >= %(threshold)s)"
        " SELECT s.entity_id, s.alias_norm FROM shared s"
        " WHERE CASE WHEN s.trigrams <= %(short)s"
        " THEN strict_word_similarity(s.alias_norm, %(text)s) ELSE word_similarity(s.alias_norm, %(text)s) END"
        " >= %(threshold)s"
        " AND (SELECT e.merged_into IS NULL FROM entities e WHERE e.id = s.entity_id)",
        {"text": normalized, "visible": list(visible), "threshold": threshold, "short": SHORT_ALIAS_TRIGRAMS},
    ).fetchall()
    mentioned = set(number_tokens(normalized))
    named = [
        row["entity_id"] for row in rows if not numbers_must_match or set(number_tokens(row["alias_norm"])) <= mentioned
    ]
    return list(dict.fromkeys(named))
