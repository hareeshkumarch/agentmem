from __future__ import annotations

import math
import unicodedata
from collections.abc import Callable, Mapping, Sequence, Sized
from datetime import datetime
from functools import partial
from typing import Any
from uuid import UUID

from psycopg import sql

from agentmem_server.config import RetrievalSettings
from agentmem_server.db.pool import Connection, vector_param
from agentmem_server.domain.models import FactFilter, FactView, TimeFilter
from agentmem_server.domain.reads import SearchHit
from agentmem_server.retrieval.fusion import FusedCandidate, recency_factor, reciprocal_rank_fusion
from agentmem_server.retrieval.lexical import text_ranked
from agentmem_server.retrieval.relevance import significant
from agentmem_server.store import facts as fact_store
from agentmem_server.store.entities import entities_named_in
from agentmem_server.store.predicates import predicate_name
from agentmem_server.store.vector_index import FACT_VECTORS, IndexShape, estimated_rows
from agentmem_server.telemetry import tracer


def query_terms(text: str) -> list[str]:
    terms: list[str] = []
    current: list[str] = []
    for char in unicodedata.normalize("NFKC", text).lower():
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


def visible_embeddings(conn: Connection, model: str) -> int:
    row = conn.execute("SELECT count(*) AS n FROM fact_embeddings WHERE model = %s", (model,)).fetchone()
    return int(row["n"]) if row is not None else 0


def nearest_sql(model: str, shape: IndexShape, where: str) -> sql.Composed:
    return sql.SQL(
        "WITH nearest AS ("
        " SELECT fe.fact_id, fe.embedding::{cast} <=> %s::{cast} AS distance"
        " FROM fact_embeddings fe WHERE fe.model = {model}"
        " ORDER BY fe.embedding::{cast} <=> %s::{cast} LIMIT %s"
        "), hits AS ("
        " SELECT f.id, n.distance FROM nearest n JOIN facts f ON f.id = n.fact_id"
        " WHERE f.scope_id = ANY(%s) AND {where} ORDER BY n.distance, f.id LIMIT %s"
        ") SELECT (SELECT count(*) FROM nearest) AS fetched,"
        " coalesce((SELECT array_agg(id ORDER BY distance, id) FROM hits), '{{}}'::uuid[]) AS ids"
    ).format(cast=shape.cast, model=sql.Literal(model), where=sql.SQL(where))


def iterative_nearest_sql(model: str, shape: IndexShape, where: str) -> sql.Composed:
    return sql.SQL(
        "WITH nearest AS MATERIALIZED ("
        " SELECT fe.fact_id, fe.embedding::{cast} <=> %s::{cast} AS distance"
        " FROM fact_embeddings fe JOIN facts f ON f.id = fe.fact_id"
        " WHERE fe.model = {model} AND f.scope_id = ANY(%s) AND {where}"
        " ORDER BY fe.embedding::{cast} <=> %s::{cast} LIMIT %s"
        ") SELECT fact_id FROM nearest ORDER BY distance, fact_id"
    ).format(cast=shape.cast, model=sql.Literal(model), where=sql.SQL(where))


def _iterative_vector_ranked(
    conn: Connection,
    visible: Sequence[UUID],
    clause: fact_store.Clause,
    model: str,
    vector: Sequence[float],
    limit: int,
    shape: IndexShape,
    settings: RetrievalSettings,
) -> list[UUID] | None:
    if len(vector) != shape.dimensions:
        return None
    conn.execute(
        "SELECT set_config('hnsw.iterative_scan', %s, true), set_config('hnsw.ef_search', %s, true),"
        " set_config('hnsw.max_scan_tuples', %s, true)",
        (
            settings.hnsw_iterative_scan,
            str(settings.hnsw_iterative_ef_search),
            str(settings.hnsw_max_scan_tuples),
        ),
    )
    rows = conn.execute(
        iterative_nearest_sql(model, shape, clause.where),
        [vector_param(vector), list(visible), *clause.params, vector_param(vector), limit],
    ).fetchall()
    ids: list[UUID] = [row["fact_id"] for row in rows]
    return ids if len(ids) >= limit else None


def _indexed_vector_ranked(
    conn: Connection,
    visible: Sequence[UUID],
    clause: fact_store.Clause,
    model: str,
    vector: Sequence[float],
    limit: int,
    shape: IndexShape,
    settings: RetrievalSettings,
) -> list[UUID] | None:
    if len(vector) != shape.dimensions:
        return None
    where, params = clause.where, list(clause.params)
    fetch = limit * settings.vector_overfetch
    while True:
        window = min(fetch, settings.hnsw_max_ef_search)
        conn.execute(sql.SQL("SET LOCAL hnsw.ef_search = {}").format(sql.Literal(window)))
        row = conn.execute(
            nearest_sql(model, shape, where),
            [vector_param(vector), vector_param(vector), window, list(visible), *params, limit],
        ).fetchone()
        if row is None:
            return None
        ids: list[UUID] = list(row["ids"])
        if len(ids) >= limit or (row["fetched"] < window and row["fetched"] >= visible_embeddings(conn, model)):
            return ids
        if window >= settings.hnsw_max_ef_search:
            return None
        projected = math.ceil(limit * window / len(ids)) if ids else 0
        fetch = max(window * settings.vector_overfetch_growth, projected)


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


def _linked_ranked(
    conn: Connection,
    visible: Sequence[UUID],
    clause: fact_store.Clause,
    targets: Sequence[UUID],
    query: str,
    limit: int,
) -> list[tuple[UUID, UUID]]:
    where, params = clause.where, list(clause.params)
    rows = conn.execute(
        "SELECT f.id, f.subject_id FROM facts f WHERE f.scope_id = ANY(%s) AND f.subject_id = ANY(%s) AND "
        f"{where} ORDER BY array_position(%s::uuid[], f.subject_id), word_similarity(%s, f.statement) DESC, "
        "f.last_confirmed_at DESC, f.id LIMIT %s",
        [list(visible), list(targets), *params, list(targets), query, limit],
    ).fetchall()
    return [(row["id"], row["subject_id"]) for row in rows]


def _without_chance_matches(
    conn: Connection,
    visible: Sequence[UUID],
    model: str,
    vector: Sequence[float],
    ranked: Mapping[str, list[UUID]],
    settings: RetrievalSettings,
) -> list[UUID]:
    lexical = {fact_id for name, found in ranked.items() if name != "vector" for fact_id in found}
    alone = [fact_id for fact_id in ranked["vector"] if fact_id not in lexical]
    with tracer.start_as_current_span("agentmem.search.relevance") as span:
        kept = significant(
            conn,
            visible,
            model,
            vector,
            alone,
            sample=settings.relevance_null_sample,
            false_hits=settings.relevance_false_hits,
            min_sample=settings.statistics_min_sample,
        )
        span.set_attribute("agentmem.relevance.dropped", len(alone) - len(kept))
    return [fact_id for fact_id in ranked["vector"] if fact_id in lexical or fact_id in kept]


def _follow_links(
    conn: Connection,
    visible: Sequence[UUID],
    clause: fact_store.Clause,
    query: str,
    pool: int,
    seeds: Sequence[tuple[UUID, float]],
    fields: dict[UUID, fact_store.RankFields],
    fused: dict[UUID, FusedCandidate],
    bonus: dict[UUID, float],
    settings: RetrievalSettings,
) -> set[UUID]:
    expanded = {fields[fact_id].subject_id for fact_id, _ in seeds}
    reached_entities: set[UUID] = set()
    frontier = list(seeds)
    for _ in range(settings.link_hops):
        strength: dict[UUID, float] = {}
        for fact_id, weight in frontier:
            target = fields[fact_id].object_entity_id
            if target is not None and target not in expanded and target not in strength:
                strength[target] = weight
        if not strength:
            return reached_entities
        expanded.update(strength)
        reached_entities.update(strength)
        targets = sorted(strength, key=lambda entity: (-strength[entity], str(entity)))
        linked = _traced_channel(
            "linked",
            partial(_linked_ranked, visible=visible, clause=clause, targets=targets, query=query, limit=pool),
        )(conn)
        fields.update(fact_store.rank_fields(conn, [fact_id for fact_id, _ in linked if fact_id not in fields]))
        reached: list[tuple[UUID, float]] = []
        for fact_id, subject_id in linked:
            gained = settings.link_damping * strength[subject_id]
            bonus[fact_id] = max(bonus.get(fact_id, 0.0), gained)
            candidate = fused.setdefault(fact_id, FusedCandidate(fact_id))
            if "linked" not in candidate.matched_by:
                candidate.matched_by.append("linked")
            reached.append((fact_id, gained))
        frontier = sorted(reached, key=lambda pair: -pair[1])[: settings.link_seed_facts]
    return reached_entities


def _traced_channel[T: Sized](name: str, task: Callable[[Connection], T]) -> Callable[[Connection], T]:
    def run_channel(channel: Connection) -> T:
        with tracer.start_as_current_span("agentmem.search.channel") as span:
            span.set_attribute("agentmem.channel", name)
            found = task(channel)
            span.set_attribute("agentmem.channel.results", len(found))
            return found

    return run_channel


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
    numbers_must_match: bool,
    index: IndexShape | None = None,
    iterative_scan: bool = False,
    filters: FactFilter | None = None,
    distinct: bool = True,
    run: Callable[[Mapping[str, Callable[[Connection], list[UUID]]]], dict[str, list[UUID]]] | None = None,
) -> list[SearchHit]:
    pool = max(settings.candidate_pool, k)
    predicates = [predicate_name(name) for name in filters.predicates or []] if filters is not None else []
    clause = fact_store.fact_clause(time, filters, predicates=predicates)

    def vector_channel(channel: Connection) -> list[UUID]:
        if vector is None:
            return []
        found: list[UUID] | None = None
        if index is not None and estimated_rows(channel, FACT_VECTORS) >= settings.vector_index_min_rows:
            ranked = _iterative_vector_ranked if iterative_scan else _indexed_vector_ranked
            found = ranked(channel, visible, clause, model, vector, pool, index, settings)
        if found is None:
            found = _vector_ranked(channel, visible, clause, model, vector, pool)
        return found

    grounded: dict[str, bool] = {}
    named: dict[str, list[UUID]] = {}

    def entity_channel(channel: Connection) -> list[UUID]:
        found = entities_named_in(
            channel, visible, query, settings.entity_match_threshold, numbers_must_match=numbers_must_match
        )
        grounded["entity"] = bool(found)
        named["entities"] = found
        return _entity_ranked(channel, visible, clause, found, query, pool)

    def text_channel(channel: Connection) -> list[UUID]:
        found = text_ranked(
            channel,
            visible,
            clause,
            query_terms(query),
            sample=settings.text_sample,
            common_share=settings.text_common_share,
            min_sample=settings.statistics_min_sample,
            per_term=max(settings.text_term_candidates, pool),
            limit=pool,
        )
        grounded["text"] = found.grounded
        return found.ids

    channels: dict[str, Callable[[Connection], list[UUID]]] = {
        "vector": vector_channel,
        "text": text_channel,
        "entity": entity_channel,
    }
    if settings.fuzzy_statements:
        channels["fuzzy"] = lambda channel: _fuzzy_ranked(
            channel, visible, clause, query, settings.fuzzy_threshold, pool
        )
    traced = {name: _traced_channel(name, task) for name, task in channels.items()}
    ranked = run(traced) if run is not None else {name: task(conn) for name, task in traced.items()}
    if not any(grounded.values()):
        ranked["text"] = []
    if vector is not None and settings.relevance_null_sample > 0:
        ranked["vector"] = _without_chance_matches(conn, visible, model, vector, ranked, settings)
    fused = reciprocal_rank_fusion(ranked, settings.rrf_k)
    named_entities = named.get("entities", []) if settings.anchor_to_named_entities else []
    return _ranked_hits(
        conn, visible, clause, query, pool, k, fused, named_entities, settings, reference_time, distinct
    )


def _ranked_hits(
    conn: Connection,
    visible: Sequence[UUID],
    clause: fact_store.Clause,
    query: str,
    pool: int,
    k: int,
    fused: dict[UUID, FusedCandidate],
    named_entities: Sequence[UUID],
    settings: RetrievalSettings,
    reference_time: datetime,
    distinct: bool,
) -> list[SearchHit]:
    fields = fact_store.rank_fields(conn, list(fused))
    bonus: dict[UUID, float] = {}
    direct_names = set(named_entities)
    anchors = set(direct_names)

    def score(fact_id: UUID) -> float:
        found = fields[fact_id]
        direct = fused[fact_id].rrf if fact_id in fused else 0.0
        return (
            direct
            + bonus.get(fact_id, 0.0)
            + settings.confidence_weight * found.confidence
            + settings.recency_weight
            * recency_factor(found.last_confirmed_at, reference_time, settings.recency_half_life_days)
        )

    def anchored(fact_id: UUID) -> bool:
        found = fields[fact_id]
        return found.subject_id in anchors or found.object_entity_id in direct_names

    def order(fact_id: UUID) -> tuple[bool, float, str]:
        return (not anchored(fact_id), -score(fact_id), str(fact_id))

    if settings.link_seed_facts > 0:
        ordered = sorted((fact_id for fact_id in fused if fact_id in fields), key=order)
        seeds = [(fact_id, fused[fact_id].rrf) for fact_id in ordered[: settings.link_seed_facts]]
        if direct_names:
            seeds = [(fact_id, weight) for fact_id, weight in seeds if anchored(fact_id)]
        reached = _follow_links(conn, visible, clause, query, pool, seeds, fields, fused, bonus, settings)
        if direct_names:
            anchors.update(reached)
    ranked_ids = sorted((fact_id for fact_id in fused if fact_id in fields), key=order)
    scored = [(score(fact_id), fact_id) for fact_id in ranked_ids]
    chosen = _distinct(scored, fields) if distinct else scored
    top = chosen[:k]
    views = {view.id: view for view in fact_store.get_facts(conn, [fact_id for _, fact_id in top])}
    return [
        SearchHit(fact=views[fact_id], score=score, matched_by=fused[fact_id].matched_by, anchored=anchored(fact_id))
        for score, fact_id in top
        if fact_id in views
    ]


def _distinct(
    scored: Sequence[tuple[float, UUID]], fields: Mapping[UUID, fact_store.RankFields]
) -> list[tuple[float, UUID]]:
    seen: set[tuple[Any, ...]] = set()
    kept: list[tuple[float, UUID]] = []
    for pair in scored:
        key = fields[pair[1]].sameness
        if key in seen:
            continue
        seen.add(key)
        kept.append(pair)
    return kept


def predecessors(conn: Connection, facts: Sequence[FactView], time: TimeFilter) -> dict[UUID, dict[str, Any]]:
    wanted = [fact for fact in facts if fact.valid_from is not None and fact.cardinality.value == "one"]
    if not wanted:
        return {}
    where, params = fact_store.time_clause(TimeFilter(known_at=time.known_at, include_history=True))
    rows = conn.execute(
        "SELECT w.fact_id, p.object_value, p.value_type, p.object_name, p.valid_to "
        "FROM unnest(%s::uuid[], %s::uuid[], %s::uuid[], %s::text[], %s::timestamptz[])"
        " AS w (fact_id, scope_id, subject_id, predicate, valid_from) "
        "CROSS JOIN LATERAL ("
        " SELECT f.object_value, f.value_type, o.name AS object_name, f.valid_to FROM facts f"
        " LEFT JOIN entities o ON o.id = f.object_entity_id"
        " WHERE f.scope_id = w.scope_id AND f.subject_id = w.subject_id AND f.predicate = w.predicate"
        f" AND f.valid_to = w.valid_from AND f.status = 'asserted' AND {where} ORDER BY f.id LIMIT 1) p",
        [
            [fact.id for fact in wanted],
            [fact.scope_id for fact in wanted],
            [fact.subject.id for fact in wanted],
            [fact.predicate for fact in wanted],
            [fact.valid_from for fact in wanted],
            *params,
        ],
    ).fetchall()
    return {
        row["fact_id"]: {key: row[key] for key in ("object_value", "value_type", "object_name", "valid_to")}
        for row in rows
    }
