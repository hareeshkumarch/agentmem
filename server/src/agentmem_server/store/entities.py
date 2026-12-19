from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from agentmem_server.db.pool import Connection, fetch_one
from agentmem_server.domain.errors import NotFoundError, ValidationFailedError
from agentmem_server.domain.models import EntityRef, EntityView
from agentmem_server.domain.values import normalize_text, stable_lock_key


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


def _type_compatible(wanted: str | None, actual: str | None) -> bool:
    return wanted is None or actual is None or normalize_text(wanted) == normalize_text(actual)


def _ref(row: dict[str, Any]) -> EntityRef:
    return EntityRef(id=row["id"], name=row["name"], type=row["type"])


def get_entity(conn: Connection, entity_id: UUID, visible: Sequence[UUID]) -> EntityRef:
    row = conn.execute(
        "SELECT id, name, type FROM entities WHERE id = %s AND scope_id = ANY(%s)", (entity_id, list(visible))
    ).fetchone()
    if row is None:
        raise NotFoundError("entity not found in this scope")
    return _ref(row)


def _exact(conn: Connection, visible: Sequence[UUID], alias_norm: str) -> list[dict[str, Any]]:
    return conn.execute(
        "SELECT DISTINCT e.id, e.name, e.type, e.created_at FROM entity_aliases a "
        "JOIN entities e ON e.id = a.entity_id "
        "WHERE a.scope_id = ANY(%s) AND a.alias_norm = %s ORDER BY e.created_at",
        (list(visible), alias_norm),
    ).fetchall()


def _trigram(conn: Connection, visible: Sequence[UUID], alias_norm: str, threshold: float) -> list[dict[str, Any]]:
    return conn.execute(
        "SELECT e.id, e.name, e.type, max(similarity(a.alias_norm, %s)) AS score "
        "FROM entity_aliases a JOIN entities e ON e.id = a.entity_id "
        "WHERE a.scope_id = ANY(%s) AND similarity(a.alias_norm, %s) >= %s "
        "GROUP BY e.id, e.name, e.type ORDER BY score DESC, e.id LIMIT 10",
        (alias_norm, list(visible), alias_norm, threshold),
    ).fetchall()


def _by_embedding(
    conn: Connection, visible: Sequence[UUID], model: str, vector: Sequence[float], threshold: float
) -> list[dict[str, Any]]:
    return conn.execute(
        "SELECT e.id, e.name, e.type, 1 - (ee.embedding <=> %s::vector) AS score "
        "FROM entity_embeddings ee JOIN entities e ON e.id = ee.entity_id "
        "WHERE e.scope_id = ANY(%s) AND ee.model = %s AND 1 - (ee.embedding <=> %s::vector) >= %s "
        "ORDER BY score DESC, e.id LIMIT 10",
        (list(vector), list(visible), model, list(vector), threshold),
    ).fetchall()


def _embedding_scores(conn: Connection, ids: Sequence[UUID], model: str, vector: Sequence[float]) -> dict[UUID, float]:
    rows = conn.execute(
        "SELECT entity_id, 1 - (embedding <=> %s::vector) AS score FROM entity_embeddings "
        "WHERE entity_id = ANY(%s) AND model = %s",
        (list(vector), list(ids), model),
    ).fetchall()
    return {row["entity_id"]: float(row["score"]) for row in rows}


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
    if len(exact) == 1:
        return EntityMatch(_ref(exact[0]), "alias", 1.0, created=False)
    if len(exact) > 1:
        typed = [row for row in exact if entity_type is not None and row["type"] is not None]
        pool = typed or exact
        scores = _embedding_scores(conn, [row["id"] for row in pool], model, vector)
        best = max(pool, key=lambda row: (scores.get(row["id"], -1.0), -row["created_at"].timestamp()))
        return EntityMatch(_ref(best), "alias_ambiguous", scores.get(best["id"], 1.0), created=False)
    fuzzy = [
        row
        for row in _trigram(conn, visible, alias_norm, thresholds.trigram)
        if _type_compatible(entity_type, row["type"])
    ]
    if fuzzy:
        return EntityMatch(_ref(fuzzy[0]), "trigram", float(fuzzy[0]["score"]), created=False)
    semantic = [
        row
        for row in _by_embedding(conn, visible, model, vector, thresholds.embedding)
        if _type_compatible(entity_type, row["type"])
    ]
    if semantic:
        add_alias(conn, semantic[0]["id"], write_scope, clean)
        return EntityMatch(_ref(semantic[0]), "embedding", float(semantic[0]["score"]), created=False)
    created = create_entity(conn, write_scope, clean, entity_type, model, vector)
    return EntityMatch(created, "created", 1.0, created=True)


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
        (row["id"], model, list(vector)),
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
        f"WHERE e.scope_id = ANY(%s){filter_sql} "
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
        "WHERE a.scope_id = ANY(%s) AND word_similarity(a.alias_norm, %s) >= %s",
        (list(visible), normalized, threshold),
    ).fetchall()
    return [row["entity_id"] for row in rows]
