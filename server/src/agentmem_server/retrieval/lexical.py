from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from agentmem_server.db.pool import Connection
from agentmem_server.store import facts as fact_store


@dataclass(frozen=True)
class TermStats:
    term: str
    docs: int
    sample: int

    @property
    def weight(self) -> float:
        return math.log1p((self.sample - self.docs + 0.5) / (self.docs + 0.5))

    def is_common(self, share: float) -> bool:
        return self.docs > share * self.sample


def term_stats(conn: Connection, visible: Sequence[UUID], terms: Sequence[str], sample: int) -> list[TermStats]:
    if not terms:
        return []
    rows = conn.execute(
        "WITH newest AS MATERIALIZED ("
        " SELECT tsvector_to_array(x.search_vector) AS terms FROM unnest(%s::uuid[]) AS s (id) CROSS JOIN LATERAL ("
        "  SELECT f.search_vector, f.recorded_at FROM facts f WHERE f.scope_id = s.id"
        "  ORDER BY f.recorded_at DESC LIMIT %s) x"
        " ORDER BY x.recorded_at DESC LIMIT %s)"
        " SELECT t.term, (SELECT count(*) FROM newest) AS sample,"
        " (SELECT count(*) FROM newest n WHERE t.term = ANY(n.terms)) AS docs"
        " FROM unnest(%s::text[]) WITH ORDINALITY AS t (term, ord) ORDER BY t.ord",
        [list(visible), sample, sample, list(terms)],
    ).fetchall()
    return [TermStats(term=row["term"], docs=int(row["docs"]), sample=int(row["sample"])) for row in rows]


def _scored(
    conn: Connection,
    visible: Sequence[UUID],
    clause: fact_store.Clause,
    seeds: Sequence[TermStats],
    scoring: Sequence[TermStats],
    per_term: int,
    limit: int,
) -> list[UUID]:
    rows = conn.execute(
        "WITH candidates AS ("
        " SELECT DISTINCT c.id FROM unnest(%s::text[]) AS s (term) CROSS JOIN LATERAL ("
        "  SELECT f.id FROM fact_terms ft JOIN facts f ON f.id = ft.fact_id"
        f"  WHERE ft.term = s.term AND ft.scope_id = ANY(%s) AND {clause.where} LIMIT %s) c)"
        " SELECT c.id, scored.score FROM candidates c CROSS JOIN LATERAL ("
        "  SELECT sum(w.weight) AS score FROM unnest(%s::text[], %s::float8[]) AS w (term, weight)"
        "  WHERE EXISTS (SELECT 1 FROM fact_terms ft WHERE ft.fact_id = c.id AND ft.term = w.term)) scored"
        " ORDER BY scored.score DESC, c.id LIMIT %s",
        [
            [stats.term for stats in seeds],
            list(visible),
            *clause.params,
            per_term,
            [stats.term for stats in scoring],
            [stats.weight for stats in scoring],
            limit,
        ],
    ).fetchall()
    return [row["id"] for row in rows]


def _all_of(
    conn: Connection, visible: Sequence[UUID], clause: fact_store.Clause, terms: Sequence[TermStats], limit: int
) -> list[UUID]:
    rarest, *others = sorted(terms, key=lambda stats: (stats.docs, stats.term))
    rows = conn.execute(
        "SELECT f.id FROM fact_terms ft JOIN facts f ON f.id = ft.fact_id"
        f" WHERE ft.term = %s AND ft.scope_id = ANY(%s) AND {clause.where}"
        " AND (SELECT count(*) FROM fact_terms o WHERE o.fact_id = ft.fact_id AND o.term = ANY(%s)) = %s"
        " LIMIT %s",
        [rarest.term, list(visible), *clause.params, [stats.term for stats in others], len(others), limit],
    ).fetchall()
    return [row["id"] for row in rows]


def text_ranked(
    conn: Connection,
    visible: Sequence[UUID],
    clause: fact_store.Clause,
    terms: Sequence[str],
    *,
    sample: int,
    common_share: float,
    per_term: int,
    limit: int,
) -> list[UUID]:
    stats = term_stats(conn, visible, terms, sample)
    informative = [found for found in stats if not found.is_common(common_share)]
    if informative:
        ranked = _scored(conn, visible, clause, informative, stats, per_term, limit)
        if ranked:
            return ranked
    common = [found for found in stats if found.is_common(common_share)]
    if not common:
        return []
    together = _all_of(conn, visible, clause, common, limit)
    if together or len(common) == 1:
        return together
    return _scored(conn, visible, clause, common, common, limit, limit)
