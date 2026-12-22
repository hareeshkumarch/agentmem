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

    def is_common(self, share: float, min_sample: int) -> bool:
        return self.sample >= min_sample and self.docs > share * self.sample


@dataclass(frozen=True)
class TextMatch:
    ids: list[UUID]
    grounded: bool


@dataclass(frozen=True)
class QueryTerms:
    terms: list[TermStats]
    together: int
    share: float
    min_sample: int

    @property
    def informative(self) -> list[TermStats]:
        return [found for found in self.terms if not found.is_common(self.share, self.min_sample)]

    @property
    def common(self) -> list[TermStats]:
        return [found for found in self.terms if found.is_common(self.share, self.min_sample)]

    @property
    def common_words_together_are_informative(self) -> bool:
        common = self.common
        return len(common) > 1 and self.together <= self.share * common[0].sample


def query_terms_in(
    conn: Connection, visible: Sequence[UUID], terms: Sequence[str], sample: int, share: float, min_sample: int
) -> QueryTerms:
    if not terms:
        return QueryTerms(terms=[], together=0, share=share, min_sample=min_sample)
    rows = conn.execute(
        "WITH newest AS MATERIALIZED ("
        " SELECT tsvector_to_array(x.search_vector) AS terms FROM unnest(%s::uuid[]) AS s (id) CROSS JOIN LATERAL ("
        "  SELECT f.search_vector, f.recorded_at FROM facts f WHERE f.scope_id = s.id"
        "  ORDER BY f.recorded_at DESC LIMIT %s) x"
        " ORDER BY x.recorded_at DESC LIMIT %s),"
        " size AS (SELECT count(*) AS n FROM newest),"
        " counted AS MATERIALIZED ("
        "  SELECT t.term, t.ord, (SELECT count(*) FROM newest n WHERE t.term = ANY(n.terms)) AS docs"
        "  FROM unnest(%s::text[]) WITH ORDINALITY AS t (term, ord)),"
        " common AS (SELECT array_agg(c.term) AS terms FROM counted c, size WHERE c.docs > %s * size.n)"
        " SELECT c.term, c.docs, size.n AS sample,"
        " (SELECT count(*) FROM newest n, common m WHERE n.terms @> m.terms) AS together"
        " FROM counted c, size ORDER BY c.ord",
        [list(visible), sample, sample, list(terms), share],
    ).fetchall()
    return QueryTerms(
        terms=[TermStats(term=row["term"], docs=int(row["docs"]), sample=int(row["sample"])) for row in rows],
        together=int(rows[0]["together"]) if rows else 0,
        share=share,
        min_sample=min_sample,
    )


def _scored(
    conn: Connection,
    visible: Sequence[UUID],
    clause: fact_store.Clause,
    seeds: Sequence[TermStats],
    scoring: Sequence[TermStats],
    per_term: int,
    limit: int,
    known: Sequence[UUID] = (),
) -> list[UUID]:
    rows = conn.execute(
        "WITH candidates AS ("
        " SELECT c.id FROM unnest(%s::text[]) AS s (term) CROSS JOIN LATERAL ("
        "  SELECT f.id FROM fact_terms ft JOIN facts f ON f.id = ft.fact_id"
        f"  WHERE ft.term = s.term AND ft.scope_id = ANY(%s) AND {clause.where} LIMIT %s) c"
        " UNION SELECT unnest(%s::uuid[]))"
        " SELECT c.id, scored.score FROM candidates c CROSS JOIN LATERAL ("
        "  SELECT sum(w.weight) AS score FROM unnest(%s::text[], %s::float8[]) AS w (term, weight)"
        "  WHERE EXISTS (SELECT 1 FROM fact_terms ft WHERE ft.fact_id = c.id AND ft.term = w.term)) scored"
        " ORDER BY scored.score DESC, c.id LIMIT %s",
        [
            [stats.term for stats in seeds],
            list(visible),
            *clause.params,
            per_term,
            list(known),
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
        " ORDER BY ft.fact_id LIMIT %s",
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
    min_sample: int,
    per_term: int,
    limit: int,
) -> TextMatch:
    found = query_terms_in(conn, visible, terms, sample, common_share, min_sample)
    informative = found.informative
    if informative:
        together = _all_of(conn, visible, clause, informative, limit) if len(informative) > 1 else []
        ranked = _scored(conn, visible, clause, informative, found.terms, per_term, limit, together)
        if ranked:
            return TextMatch(ranked, grounded=True)
    common = found.common
    if not common:
        return TextMatch([], grounded=False)
    together = _all_of(conn, visible, clause, common, limit)
    if together:
        return TextMatch(together, grounded=found.common_words_together_are_informative)
    return TextMatch(_scored(conn, visible, clause, common, common, limit, limit), grounded=False)
