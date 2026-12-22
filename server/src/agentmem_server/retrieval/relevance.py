from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from agentmem_server.db.pool import Connection, vector_param
from agentmem_server.store.vector_index import FACT_VECTORS, estimated_rows


@dataclass(frozen=True)
class Background:
    mean: float
    spread: float
    size: int
    searched: float

    def floor(self, false_hits: float, min_sample: int) -> float | None:
        if self.size < max(min_sample, 2):
            return None
        tail = min(false_hits / max(self.searched, float(self.size)), 0.5)
        return self.mean + statistics.NormalDist().inv_cdf(1.0 - tail) * self.spread


def background(
    conn: Connection, visible: Sequence[UUID], model: str, vector: Sequence[float], sample: int
) -> Background:
    rows = conn.execute(
        "SELECT 1 - (fe.embedding <=> %s::vector) AS similarity FROM ("
        " SELECT x.id FROM unnest(%s::uuid[]) AS s (id) CROSS JOIN LATERAL ("
        "  SELECT f.id, f.recorded_at FROM facts f WHERE f.scope_id = s.id ORDER BY f.recorded_at DESC LIMIT %s) x"
        " ORDER BY x.recorded_at DESC LIMIT %s) n"
        " JOIN fact_embeddings fe ON fe.fact_id = n.id AND fe.model = %s",
        [vector_param(vector), list(visible), sample, sample, model],
    ).fetchall()
    values = [float(row["similarity"]) for row in rows]
    covered_everything = len(values) < sample
    return Background(
        mean=statistics.fmean(values) if values else 0.0,
        spread=statistics.stdev(values) if len(values) > 1 else 0.0,
        size=len(values),
        searched=float(len(values)) if covered_everything else estimated_rows(conn, FACT_VECTORS),
    )


def similarities(conn: Connection, model: str, vector: Sequence[float], fact_ids: Sequence[UUID]) -> dict[UUID, float]:
    if not fact_ids:
        return {}
    rows = conn.execute(
        "SELECT fe.fact_id, 1 - (fe.embedding <=> %s::vector) AS similarity FROM fact_embeddings fe"
        " WHERE fe.model = %s AND fe.fact_id = ANY(%s)",
        [vector_param(vector), model, list(fact_ids)],
    ).fetchall()
    return {row["fact_id"]: float(row["similarity"]) for row in rows}


def significant(
    conn: Connection,
    visible: Sequence[UUID],
    model: str,
    vector: Sequence[float],
    fact_ids: Sequence[UUID],
    *,
    sample: int,
    false_hits: float,
    min_sample: int,
) -> set[UUID]:
    if not fact_ids:
        return set()
    floor = background(conn, visible, model, vector, sample).floor(false_hits, min_sample)
    if floor is None:
        return set(fact_ids)
    found = similarities(conn, model, vector, fact_ids)
    return {fact_id for fact_id in fact_ids if found.get(fact_id, float("-inf")) > floor}
