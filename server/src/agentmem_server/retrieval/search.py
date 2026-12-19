from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from psycopg import sql

from agentmem_server.config import RetrievalSettings
from agentmem_server.db.pool import Connection, vector_param
from agentmem_server.domain.models import FactFilter, FactView, Model, TimeFilter
from agentmem_server.retrieval.fusion import recency_factor, reciprocal_rank_fusion
from agentmem_server.store import facts as fact_store
from agentmem_server.store.entities import entities_named_in
from agentmem_server.store.predicates import predicate_name


class SearchHit(Model):
    fact: FactView
    score: float
    matched_by: list[str]


def query_terms(text: str) -> list[str]:
    terms: list[str] = []
    current: list[str] = []
    for char in text.casefold():
        if char.isalnum():
            current.append(char)
        elif current:
            terms.append("".join(current))
            current = []
    if current:
        terms.append("".join(current))
    return list(dict.fromkeys(terms))


def _vector_ranked(
    conn: Connection,
    visible: Sequence[UUID],
    clause: fact_store.Clause,
    model: str,
    vector: Sequence[float],
    limit: int,
) -> list[UUID]:
    where, params = clause.where, list(clause.params)
    rows = conn.execute(
        "SELECT f.id FROM facts f JOIN fact_embeddings fe ON fe.fact_id = f.id AND fe.model = %s "
        f"WHERE f.scope_id = ANY(%s) AND {where} ORDER BY fe.embedding <=> %s::vector, f.id LIMIT %s",
        [model, list(visible), *params, vector_param(vector), limit],
    ).fetchall()
    return [row["id"] for row in rows]


def estimated_embeddings(conn: Connection) -> float:
    row = conn.execute(
        "SELECT greatest(reltuples, 0) AS rows FROM pg_class WHERE oid = 'fact_embeddings'::regclass"
    ).fetchone()
    return float(row["rows"]) if row is not None else 0.0


def nearest_sql(model: str, dimensions: int, where: str) -> sql.Composed:
    return sql.SQL(
        "WITH nearest AS ("
        " SELECT fe.fact_id, fe.embedding::vector({dims}) <=> %s::vector({dims}) AS distance"
        " FROM fact_embeddings fe WHERE fe.model = {model}"
        " ORDER BY fe.embedding::vector({dims}) <=> %s::vector({dims}) LIMIT %s"
        "), hits AS ("
        " SELECT f.id, n.distance FROM nearest n JOIN facts f ON f.id = n.fact_id"
        " WHERE f.scope_id = ANY(%s) AND {where} ORDER BY n.distance, f.id LIMIT %s"
        ") SELECT (SELECT count(*) FROM nearest) AS fetched,"
        " coalesce((SELECT array_agg(id ORDER BY distance, id) FROM hits), '{{}}'::uuid[]) AS ids"
    ).format(dims=sql.Literal(dimensions), model=sql.Literal(model), where=sql.SQL(where))


def _indexed_vector_ranked(
    conn: Connection,
    visible: Sequence[UUID],
    clause: fact_store.Clause,
    model: str,
    vector: Sequence[float],
    limit: int,
    dimensions: int,
    settings: RetrievalSettings,
) -> list[UUID] | None:
    if len(vector) != dimensions:
        return None
    where, params = clause.where, list(clause.params)
    fetch = limit * settings.vector_overfetch
    while True:
        window = min(fetch, settings.hnsw_max_ef_search)
        conn.execute(sql.SQL("SET LOCAL hnsw.ef_search = {}").format(sql.Literal(window)))
        row = conn.execute(
            nearest_sql(model, dimensions, where),
            [vector_param(vector), vector_param(vector), window, list(visible), *params, limit],
        ).fetchone()
        if row is None:
            return None
        ids: list[UUID] = list(row["ids"])
        if len(ids) >= limit or row["fetched"] < window:
            return ids
        if window >= settings.hnsw_max_ef_search:
            return None
        projected = math.ceil(limit * window / len(ids)) if ids else 0
        fetch = max(window * settings.vector_overfetch_growth, projected)


def _text_ranked(
    conn: Connection, visible: Sequence[UUID], clause: fact_store.Clause, terms: Sequence[str], limit: int
) -> list[UUID]:
    if not terms:
        return []
    where, params = clause.where, list(clause.params)
    tsquery = " | ".join(f"'{term}'" for term in terms)
    rows = conn.execute(
        "SELECT f.id FROM facts f, to_tsquery('simple', %s) q "
        f"WHERE f.scope_id = ANY(%s) AND {where} AND to_tsvector('simple', f.statement) @@ q "
        "ORDER BY ts_rank_cd(to_tsvector('simple', f.statement), q) DESC, f.id LIMIT %s",
        [tsquery, list(visible), *params, limit],
    ).fetchall()
    return [row["id"] for row in rows]


def _fuzzy_ranked(
    conn: Connection, visible: Sequence[UUID], clause: fact_store.Clause, query: str, threshold: float, limit: int
) -> list[UUID]:
    where, params = clause.where, list(clause.params)
    conn.execute(sql.SQL("SET LOCAL pg_trgm.word_similarity_threshold = {}").format(sql.Literal(threshold)))
    rows = conn.execute(
        "SELECT f.id FROM facts f "
        f"WHERE f.scope_id = ANY(%s) AND {where} AND %s <%% f.statement "
        "ORDER BY word_similarity(%s, f.statement) DESC, f.id LIMIT %s",
        [list(visible), *params, query, query, limit],
    ).fetchall()
    return [row["id"] for row in rows]


def _entity_ranked(
    conn: Connection,
    visible: Sequence[UUID],
    clause: fact_store.Clause,
    entity_ids: Sequence[UUID],
    query: str,
    limit: int,
) -> list[UUID]:
    if not entity_ids:
        return []
    where, params = clause.where, list(clause.params)
    rows = conn.execute(
        "SELECT f.id FROM facts f WHERE f.scope_id = ANY(%s) AND "
        f"(f.subject_id = ANY(%s) OR f.object_entity_id = ANY(%s)) AND {where} "
        "ORDER BY word_similarity(%s, f.statement) DESC, f.last_confirmed_at DESC, f.id LIMIT %s",
        [list(visible), list(entity_ids), list(entity_ids), *params, query, limit],
    ).fetchall()
    return [row["id"] for row in rows]


def search_facts(
    conn: Connection,
    *,
    visible: Sequence[UUID],
    query: str,
    time: TimeFilter,
    k: int,
    model: str,
    vector: Sequence[float] | None,
    settings: RetrievalSettings,
    reference_time: datetime,
    index_dimensions: int | None = None,
    filters: FactFilter | None = None,
    distinct: bool = True,
) -> list[SearchHit]:
    pool = max(settings.candidate_pool, k)
    predicates = [predicate_name(name) for name in filters.predicates or []] if filters is not None else []
    clause = fact_store.fact_clause(time, filters, predicates=predicates)
    entity_ids = entities_named_in(conn, visible, query, settings.entity_match_threshold)
    vector_ids: list[UUID] | None = None
    if vector is not None:
        if index_dimensions is not None and estimated_embeddings(conn) >= settings.vector_index_min_rows:
            vector_ids = _indexed_vector_ranked(conn, visible, clause, model, vector, pool, index_dimensions, settings)
        if vector_ids is None:
            vector_ids = _vector_ranked(conn, visible, clause, model, vector, pool)
    ranked = {
        "vector": vector_ids or [],
        "text": _text_ranked(conn, visible, clause, query_terms(query), pool),
        "fuzzy": _fuzzy_ranked(conn, visible, clause, query, settings.fuzzy_threshold, pool),
        "entity": _entity_ranked(conn, visible, clause, entity_ids, query, pool),
    }
    fused = reciprocal_rank_fusion(ranked, settings.rrf_k)
    views = {view.id: view for view in fact_store.get_facts(conn, list(fused))}
    hits: list[SearchHit] = []
    for fact_id, candidate in fused.items():
        view = views.get(fact_id)
        if view is None:
            continue
        nudged = (
            candidate.rrf
            + settings.confidence_weight * view.confidence
            + settings.recency_weight
            * recency_factor(view.last_confirmed_at, reference_time, settings.recency_half_life_days)
        )
        hits.append(SearchHit(fact=view, score=nudged, matched_by=candidate.matched_by))
    hits.sort(key=lambda hit: (-hit.score, str(hit.fact.id)))
    if distinct:
        hits = _distinct(hits)
    return hits[:k]


def _distinct(hits: Sequence[SearchHit]) -> list[SearchHit]:
    seen: set[tuple[Any, ...]] = set()
    kept: list[SearchHit] = []
    for hit in hits:
        fact = hit.fact
        key = (fact.subject.id, fact.predicate, fact.object.display, fact.valid_from, fact.valid_to, fact.status)
        if key in seen:
            continue
        seen.add(key)
        kept.append(hit)
    return kept


def predecessors(conn: Connection, facts: Sequence[FactView], time: TimeFilter) -> dict[UUID, dict[str, Any]]:
    found: dict[UUID, dict[str, Any]] = {}
    for fact in facts:
        if fact.valid_from is None or fact.cardinality.value != "one":
            continue
        where, params = fact_store.time_clause(TimeFilter(known_at=time.known_at, include_history=True))
        row = conn.execute(
            "SELECT f.object_value, f.value_type, o.name AS object_name, f.valid_to FROM facts f "
            "LEFT JOIN entities o ON o.id = f.object_entity_id "
            f"WHERE f.scope_id = %s AND f.subject_id = %s AND f.predicate = %s AND f.valid_to = %s "
            f"AND f.status = 'asserted' AND {where} LIMIT 1",
            [fact.scope_id, fact.subject.id, fact.predicate, fact.valid_from, *params],
        ).fetchone()
        if row is not None:
            found[fact.id] = row
    return found
