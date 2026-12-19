from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg

from agentmem_server.db.pool import Connection, fetch_one, vector_param
from agentmem_server.domain.enums import Cardinality, PredicateOrigin
from agentmem_server.domain.errors import ConflictError, NotFoundError, ValidationFailedError
from agentmem_server.domain.models import PredicateView
from agentmem_server.domain.values import normalize_identifier

_COLUMNS = "name, cardinality, ttl, description, origin, created_at, updated_at"


def predicate_name(raw: str) -> str:
    name = normalize_identifier(raw)
    if not name:
        raise ValidationFailedError(f"predicate name {raw!r} has no letters or digits")
    return name


def _view(row: dict[str, Any]) -> PredicateView:
    ttl: timedelta | None = row["ttl"]
    return PredicateView(
        name=row["name"],
        cardinality=Cardinality(row["cardinality"]),
        ttl_seconds=ttl.total_seconds() if ttl is not None else None,
        description=row["description"],
        origin=PredicateOrigin(row["origin"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def get_predicate(conn: Connection, project_id: UUID, name: str) -> PredicateView | None:
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM predicates WHERE project_id = %s AND name = %s", (project_id, name)
    ).fetchone()
    return _view(row) if row is not None else None


def require_predicate(conn: Connection, project_id: UUID, name: str) -> PredicateView:
    found = get_predicate(conn, project_id, name)
    if found is None:
        raise NotFoundError(f"predicate {name!r} is not registered")
    return found


def list_predicates(conn: Connection, project_id: UUID) -> list[PredicateView]:
    rows = conn.execute(
        f"SELECT {_COLUMNS} FROM predicates WHERE project_id = %s ORDER BY name", (project_id,)
    ).fetchall()
    return [_view(row) for row in rows]


def register_predicate(
    conn: Connection,
    *,
    project_id: UUID,
    name: str,
    cardinality: Cardinality,
    ttl_seconds: float | None,
    description: str,
    origin: PredicateOrigin,
    model: str,
    vector: Sequence[float],
) -> PredicateView:
    ttl = timedelta(seconds=ttl_seconds) if ttl_seconds is not None else None
    if ttl is not None and ttl <= timedelta(0):
        raise ValidationFailedError("ttl_seconds must be positive")
    conn.execute(
        "INSERT INTO predicates (project_id, name, cardinality, ttl, description, origin) "
        "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (project_id, name) DO NOTHING",
        (project_id, name, cardinality.value, ttl, description, origin.value),
    )
    conn.execute(
        "INSERT INTO predicate_embeddings (project_id, name, model, embedding) VALUES (%s, %s, %s, %s::vector) "
        "ON CONFLICT (project_id, name, model) DO NOTHING",
        (project_id, name, model, vector_param(vector)),
    )
    return require_predicate(conn, project_id, name)


def update_predicate(
    conn: Connection,
    *,
    project_id: UUID,
    name: str,
    cardinality: Cardinality | None,
    ttl_seconds: float | None,
    clear_ttl: bool,
    description: str | None,
) -> PredicateView:
    current = require_predicate(conn, project_id, name)
    new_ttl: timedelta | None
    if clear_ttl:
        new_ttl = None
    elif ttl_seconds is not None:
        if ttl_seconds <= 0:
            raise ValidationFailedError("ttl_seconds must be positive")
        new_ttl = timedelta(seconds=ttl_seconds)
    else:
        new_ttl = timedelta(seconds=current.ttl_seconds) if current.ttl_seconds is not None else None
    new_cardinality = cardinality or current.cardinality
    try:
        with conn.transaction():
            fetch_one(
                conn,
                "UPDATE predicates SET cardinality = %s, ttl = %s, description = %s, origin = 'declared', "
                "updated_at = now() WHERE project_id = %s AND name = %s RETURNING name",
                (
                    new_cardinality.value,
                    new_ttl,
                    description if description is not None else current.description,
                    project_id,
                    name,
                ),
            )
            if new_cardinality is not current.cardinality:
                conn.execute(
                    "UPDATE facts SET cardinality = %s WHERE project_id = %s AND predicate = %s",
                    (new_cardinality.value, project_id, name),
                )
    except psycopg.errors.ExclusionViolation as exc:
        raise ConflictError(
            f"predicate {name!r} cannot become single-valued: some subjects have overlapping current values"
        ) from exc
    return require_predicate(conn, project_id, name)


def nearest_predicate(
    conn: Connection, project_id: UUID, model: str, vector: Sequence[float], threshold: float
) -> PredicateView | None:
    row = conn.execute(
        f"SELECT {', '.join('p.' + column.strip() for column in _COLUMNS.split(','))}, "
        "1 - (pe.embedding <=> %s::vector) AS score FROM predicate_embeddings pe "
        "JOIN predicates p ON p.project_id = pe.project_id AND p.name = pe.name "
        "WHERE pe.project_id = %s AND pe.model = %s AND 1 - (pe.embedding <=> %s::vector) >= %s "
        "ORDER BY score DESC LIMIT 1",
        (vector_param(vector), project_id, model, vector_param(vector), threshold),
    ).fetchone()
    return _view(row) if row is not None else None
