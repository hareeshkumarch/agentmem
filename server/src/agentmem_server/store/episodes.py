from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from agentmem_server.db.pool import Connection
from agentmem_server.domain.enums import EpisodeKind
from agentmem_server.domain.errors import NotFoundError
from agentmem_server.domain.models import EpisodeView
from agentmem_server.domain.values import content_hash


@dataclass(frozen=True)
class StoredEpisode:
    id: UUID
    duplicate: bool
    occurred_at: datetime


def episode_hash(kind: EpisodeKind, author: str | None, content: str) -> str:
    return content_hash(kind.value, author, content)


def find_duplicate(conn: Connection, scope_id: UUID, digest: str) -> UUID | None:
    row = conn.execute(
        "SELECT id FROM episodes WHERE scope_id = %s AND content_hash = %s", (scope_id, digest)
    ).fetchone()
    return row["id"] if row is not None else None


def store_episode(
    conn: Connection,
    *,
    scope_id: UUID,
    kind: EpisodeKind,
    author: str | None,
    run_id: str | None,
    step: int | None,
    content: str,
    metadata: dict[str, Any],
    occurred_at: datetime | None,
) -> StoredEpisode:
    digest = episode_hash(kind, author, content)
    row = conn.execute(
        "INSERT INTO episodes (scope_id, kind, author, run_id, step, content, content_hash, metadata, occurred_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, coalesce(%s, now())) "
        "ON CONFLICT (scope_id, content_hash) DO NOTHING RETURNING id, occurred_at",
        (scope_id, kind.value, author, run_id, step, content, digest, Jsonb(metadata), occurred_at),
    ).fetchone()
    if row is not None:
        return StoredEpisode(id=row["id"], duplicate=False, occurred_at=row["occurred_at"])
    existing = conn.execute(
        "SELECT id, occurred_at FROM episodes WHERE scope_id = %s AND content_hash = %s", (scope_id, digest)
    ).fetchone()
    if existing is None:
        raise NotFoundError("episode disappeared during insert")
    return StoredEpisode(id=existing["id"], duplicate=True, occurred_at=existing["occurred_at"])


def _view(row: dict[str, Any]) -> EpisodeView:
    return EpisodeView(
        id=row["id"],
        scope_id=row["scope_id"],
        kind=EpisodeKind(row["kind"]),
        author=row["author"],
        run_id=row["run_id"],
        step=row["step"],
        content=row["content"],
        metadata=row["metadata"],
        occurred_at=row["occurred_at"],
        recorded_at=row["recorded_at"],
        redacted_at=row["redacted_at"],
    )


def get_episode(conn: Connection, episode_id: UUID, visible: Sequence[UUID]) -> EpisodeView:
    row = conn.execute(
        "SELECT * FROM episodes WHERE id = %s AND scope_id = ANY(%s)", (episode_id, list(visible))
    ).fetchone()
    if row is None:
        raise NotFoundError("episode not found in this scope")
    return _view(row)


def list_episodes(
    conn: Connection, visible: Sequence[UUID], run_id: str | None, limit: int, offset: int
) -> list[EpisodeView]:
    params: list[Any] = [list(visible)]
    run_sql = ""
    if run_id is not None:
        run_sql = " AND run_id = %s"
        params.append(run_id)
    params.extend([limit, offset])
    rows = conn.execute(
        f"SELECT * FROM episodes WHERE scope_id = ANY(%s){run_sql} ORDER BY occurred_at DESC, id LIMIT %s OFFSET %s",
        params,
    ).fetchall()
    return [_view(row) for row in rows]
