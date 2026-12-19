from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from agentmem_server.config import RetrievalSettings
from agentmem_server.db.pool import Connection
from agentmem_server.domain.models import FactView, Model, TimeFilter
from agentmem_server.retrieval.fusion import recency_factor, reciprocal_rank_fusion
from agentmem_server.store import facts as fact_store
from agentmem_server.store.entities import entities_named_in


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
    time: TimeFilter,
    model: str,
    vector: Sequence[float],
    limit: int,
) -> list[UUID]:
    where, params = fact_store.time_clause(time)
    rows = conn.execute(
        "SELECT f.id FROM facts f JOIN fact_embeddings fe ON fe.fact_id = f.id AND fe.model = %s "
        f"WHERE f.scope_id = ANY(%s) AND {where} ORDER BY fe.embedding <=> %s::vector, f.id LIMIT %s",
        [model, list(visible), *params, list(vector), limit],
    ).fetchall()
    return [row["id"] for row in rows]


def _text_ranked(
    conn: Connection, visible: Sequence[UUID], time: TimeFilter, terms: Sequence[str], limit: int
) -> list[UUID]:
    if not terms:
        return []
    where, params = fact_store.time_clause(time)
    tsquery = " | ".join(f"'{term}'" for term in terms)
    rows = conn.execute(
        "SELECT f.id FROM facts f, to_tsquery('simple', %s) q "
        f"WHERE f.scope_id = ANY(%s) AND {where} AND to_tsvector('simple', f.statement) @@ q "
        "ORDER BY ts_rank_cd(to_tsvector('simple', f.statement), q) DESC, f.id LIMIT %s",
        [tsquery, list(visible), *params, limit],
    ).fetchall()
    return [row["id"] for row in rows]


def _fuzzy_ranked(
    conn: Connection, visible: Sequence[UUID], time: TimeFilter, query: str, threshold: float, limit: int
) -> list[UUID]:
    where, params = fact_store.time_clause(time)
    rows = conn.execute(
        "SELECT f.id FROM facts f "
        f"WHERE f.scope_id = ANY(%s) AND {where} AND word_similarity(%s, f.statement) >= %s "
        "ORDER BY word_similarity(%s, f.statement) DESC, f.id LIMIT %s",
        [list(visible), *params, query, threshold, query, limit],
    ).fetchall()
    return [row["id"] for row in rows]


def _entity_ranked(
    conn: Connection, visible: Sequence[UUID], time: TimeFilter, entity_ids: Sequence[UUID], query: str, limit: int
) -> list[UUID]:
    if not entity_ids:
        return []
    where, params = fact_store.time_clause(time)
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
    vector: Sequence[float],
    settings: RetrievalSettings,
    reference_time: datetime,
) -> list[SearchHit]:
    pool = max(settings.candidate_pool, k)
    entity_ids = entities_named_in(conn, visible, query, settings.entity_match_threshold)
    ranked = {
        "vector": _vector_ranked(conn, visible, time, model, vector, pool),
        "text": _text_ranked(conn, visible, time, query_terms(query), pool),
        "fuzzy": _fuzzy_ranked(conn, visible, time, query, settings.fuzzy_threshold, pool),
        "entity": _entity_ranked(conn, visible, time, entity_ids, query, pool),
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
    return hits[:k]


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
