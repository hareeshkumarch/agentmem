from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from uuid import UUID

from agentmem_server.db.pool import Connection
from agentmem_server.domain.fingerprints import FenceKind


@dataclass(frozen=True)
class FenceHit:
    kind: FenceKind
    erasure_id: UUID


def add_fences(
    conn: Connection,
    *,
    erasure_id: UUID,
    project_id: UUID,
    entries: Iterable[tuple[UUID, FenceKind, str]],
) -> int:
    written = 0
    for scope_id, kind, digest in dict.fromkeys(entries):
        written += conn.execute(
            "INSERT INTO erase_fences (erasure_id, project_id, scope_id, kind, digest) VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT (project_id, scope_id, kind, digest) DO NOTHING",
            (erasure_id, project_id, scope_id, kind.value, digest),
        ).rowcount
    return written


def find_fences(
    conn: Connection, project_id: UUID, visible: Sequence[UUID], checks: Iterable[tuple[FenceKind, str]]
) -> list[FenceHit]:
    pairs = list(dict.fromkeys(checks))
    if not pairs:
        return []
    rows = conn.execute(
        "SELECT DISTINCT kind, erasure_id FROM erase_fences WHERE project_id = %s AND scope_id = ANY(%s) "
        "AND (kind, digest) IN (SELECT * FROM unnest(%s::text[], %s::text[]))",
        (project_id, list(visible), [kind.value for kind, _ in pairs], [digest for _, digest in pairs]),
    ).fetchall()
    return [FenceHit(FenceKind(row["kind"]), row["erasure_id"]) for row in rows]
