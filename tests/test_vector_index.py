from __future__ import annotations

import itertools
import uuid
from datetime import UTC, datetime

import pytest
from agentmem_server.config import RetrievalSettings
from agentmem_server.db.pool import connect, vector_param
from agentmem_server.domain.models import ScopeRef, TimeFilter
from agentmem_server.retrieval.search import (
    _indexed_vector_ranked,
    _iterative_vector_ranked,
    _vector_ranked,
    nearest_sql,
    search_facts,
)
from agentmem_server.services.indexing import build_vector_index
from agentmem_server.services.runtime import Runtime
from agentmem_server.store import facts as fact_store
from agentmem_server.store.scopes import Project, ensure_project, resolve_scope, visible_scope_ids
from agentmem_server.store.vector_index import (
    VECTOR_TABLES,
    IndexShape,
    VectorPrecision,
    ensure_index,
    index_name,
    index_state,
    supports_iterative_scan,
)

from .helpers import built_spec, remember

TOPICS = [
    "lives in Hyderabad",
    "works at Express Analytics",
    "prefers green tea",
    "plays chess on weekends",
    "is learning the accordion",
    "drives a blue hatchback",
    "studied machine learning",
    "reads science fiction",
]


def visible_for(runtime: Runtime, project: Project, scope: ScopeRef) -> list[uuid.UUID]:
    with runtime.db.transaction(project.id) as conn:
        return list(visible_scope_ids(conn, resolve_scope(conn, project, scope, create=True)))


def seed(runtime: Runtime, project: Project, people: int) -> None:
    for person in range(people):
        for index, topic in enumerate(TOPICS):
            remember(
                runtime,
                project,
                f"note_{index}",
                value=f"{topic} ({person})",
                subject=f"Person {person}",
                cardinality="many",
            )


def test_index_is_built_once_and_reported_ready(runtime: Runtime):
    spec = built_spec(runtime)
    conn = connect(runtime.settings.database_url, vectors=False)
    try:
        conn.autocommit = True
        assert index_state(conn, spec.name) == "valid"
        assert ensure_index(conn, spec) is False
    finally:
        conn.close()
    assert runtime.vector_indexes.status == "ready"
    assert runtime.vector_indexes.dimensions_for(runtime.embedder.model_id) == spec.dimensions


def test_vector_query_matches_the_index_expression(runtime: Runtime, project: Project):
    seed(runtime, project, 2)
    spec = built_spec(runtime)
    vector = runtime.embedder.embed(["green tea"])[0]
    where, params = fact_store.time_clause(TimeFilter())
    visible = visible_for(runtime, project, ScopeRef(user="hareesh"))
    with runtime.db.snapshot(project.id) as conn:
        conn.execute("SET LOCAL enable_seqscan = off")
        conn.execute("SET LOCAL enable_sort = off")
        plan = conn.execute(
            b"EXPLAIN " + nearest_sql(spec.model, spec.shape, where).as_bytes(conn),
            [list(vector), list(vector), 40, visible, *params, 10],
        ).fetchall()
    text = "\n".join(str(next(iter(row.values()))) for row in plan)
    assert f"Index Scan using {spec.name}" in text


def test_indexed_search_returns_the_same_facts_as_an_exact_scan(isolated_runtime: Runtime):
    runtime = isolated_runtime
    with runtime.db.transaction(system=True) as conn:
        project = ensure_project(conn, "alone")
    seed(runtime, project, 6)
    visible = visible_for(runtime, project, ScopeRef(user="hareesh"))
    shape = runtime.vector_indexes.shape_for(runtime.embedder.model_id)
    assert shape is not None
    settings = runtime.settings.retrieval
    for query in ["green tea", "chess on weekends", "Person 3 accordion", "blue car"]:
        vector = runtime.embedder.embed([query])[0]
        with runtime.db.snapshot(project.id) as conn:
            exact = _vector_ranked(
                conn, visible, fact_store.fact_clause(TimeFilter()), runtime.embedder.model_id, vector, 20
            )
            indexed = _indexed_vector_ranked(
                conn,
                visible,
                fact_store.fact_clause(TimeFilter()),
                runtime.embedder.model_id,
                vector,
                20,
                shape,
                settings,
            )
            distances = {
                row["fact_id"]: row["distance"]
                for row in conn.execute(
                    "SELECT fact_id, embedding <=> %s::vector AS distance FROM fact_embeddings "
                    "WHERE fact_id = ANY(%s) AND model = %s",
                    (vector_param(vector), list({*exact, *(indexed or [])}), runtime.embedder.model_id),
                ).fetchall()
            }
        assert indexed is not None
        assert len(indexed) == len(exact) == 20
        boundary = max(distances[fact_id] for fact_id in exact)
        within = [fact_id for fact_id in indexed if distances[fact_id] <= boundary + 1e-6]
        assert len(within) >= 18


def test_search_falls_back_to_exact_when_other_projects_crowd_the_index(runtime: Runtime):
    with runtime.db.transaction(system=True) as conn:
        crowded = ensure_project(conn, "crowded-" + uuid.uuid4().hex)
        small = ensure_project(conn, "small-" + uuid.uuid4().hex)
    for index in range(30):
        remember(runtime, crowded, "drink", value=f"green tea number {index}", subject="Tea Lover", cardinality="many")
    for drink in ["black coffee", "orange juice", "mint lemonade"]:
        remember(runtime, small, "drink", value=drink, subject="Someone", cardinality="many")
    visible = visible_for(runtime, small, ScopeRef(user="hareesh"))
    tight = RetrievalSettings(token_counter="utf8-bytes", candidate_pool=3, vector_overfetch=1, hnsw_max_ef_search=10)
    shape = runtime.vector_indexes.shape_for(runtime.embedder.model_id)
    assert shape is not None
    vector = runtime.embedder.embed(["green tea"])[0]
    with runtime.db.snapshot(system=True) as conn:
        assert (
            _indexed_vector_ranked(
                conn, visible, fact_store.fact_clause(TimeFilter()), runtime.embedder.model_id, vector, 3, shape, tight
            )
            is None
        )
        hits = search_facts(
            conn,
            visible=visible,
            query="green tea",
            time=TimeFilter(),
            k=3,
            model=runtime.embedder.model_id,
            vector=vector,
            settings=tight,
            reference_time=datetime.now(UTC),
            numbers_must_match=True,
            index=shape,
        )
    assert sorted(hit.fact.object.display for hit in hits) == ["black coffee", "mint lemonade", "orange juice"]


def test_wrong_dimensions_skip_the_index(runtime: Runtime, project: Project):
    visible = visible_for(runtime, project, ScopeRef(user="hareesh"))
    with runtime.db.snapshot(project.id) as conn:
        result = _indexed_vector_ranked(
            conn,
            visible,
            fact_store.fact_clause(TimeFilter()),
            runtime.embedder.model_id,
            [0.1, 0.2],
            5,
            IndexShape(3),
            runtime.settings.retrieval,
        )
    assert result is None


def test_invalid_index_is_dropped_and_rebuilt(runtime: Runtime):
    spec = built_spec(runtime)
    conn = connect(runtime.settings.database_url, vectors=False)
    try:
        conn.autocommit = True
        conn.execute(
            "UPDATE pg_index SET indisvalid = false WHERE indexrelid = (SELECT oid FROM pg_class WHERE relname = %s)",
            (spec.name,),
        )
        assert index_state(conn, spec.name) == "invalid"
        assert ensure_index(conn, spec) is True
        assert index_state(conn, spec.name) == "valid"
    finally:
        conn.close()


def test_index_can_be_turned_off(runtime: Runtime):
    off = Runtime(
        db=runtime.db,
        settings=runtime.settings.model_copy(
            update={"retrieval": runtime.settings.retrieval.model_copy(update={"vector_index": "none"})}
        ),
        embedder=runtime.embedder,
        extractor=None,
        counter=runtime.counter,
    )
    assert build_vector_index(off) == []
    assert off.vector_indexes.status == "off"
    assert off.vector_indexes.dimensions_for(off.embedder.model_id) is None


def test_iterative_scan_is_used_when_the_extension_supports_it(runtime: Runtime):
    conn = connect(runtime.settings.database_url, vectors=False)
    try:
        supported = supports_iterative_scan(conn)
    finally:
        conn.close()
    assert runtime.vector_indexes.iterative_scan is supported


def test_iterative_search_returns_the_same_facts_as_an_exact_scan(isolated_runtime: Runtime):
    runtime = isolated_runtime
    with runtime.db.transaction(system=True) as conn:
        project = ensure_project(conn, "alone")
    if not runtime.vector_indexes.iterative_scan:
        pytest.skip("pgvector before 0.8 has no iterative index scans")
    seed(runtime, project, 6)
    visible = visible_for(runtime, project, ScopeRef(user="hareesh"))
    shape = runtime.vector_indexes.shape_for(runtime.embedder.model_id)
    assert shape is not None
    for query in ["green tea", "chess on weekends", "Person 3 accordion", "blue car"]:
        vector = runtime.embedder.embed([query])[0]
        clause = fact_store.fact_clause(TimeFilter())
        with runtime.db.snapshot(project.id) as conn:
            exact = _vector_ranked(conn, visible, clause, runtime.embedder.model_id, vector, 20)
            iterative = _iterative_vector_ranked(
                conn, visible, clause, runtime.embedder.model_id, vector, 20, shape, runtime.settings.retrieval
            )
            distances = {
                row["fact_id"]: row["distance"]
                for row in conn.execute(
                    "SELECT fact_id, embedding <=> %s::vector AS distance FROM fact_embeddings "
                    "WHERE fact_id = ANY(%s) AND model = %s",
                    (vector_param(vector), list({*exact, *(iterative or [])}), runtime.embedder.model_id),
                ).fetchall()
            }
        assert iterative is not None
        assert len(iterative) == len(exact) == 20
        ordered = [distances[fact_id] for fact_id in iterative]
        assert all(left <= right + 1e-3 for left, right in itertools.pairwise(ordered))
        boundary = max(distances[fact_id] for fact_id in exact)
        assert len([fact_id for fact_id in iterative if distances[fact_id] <= boundary + 1e-6]) >= 18


def test_iterative_search_falls_back_to_exact_when_too_few_facts_match(runtime: Runtime):
    if not runtime.vector_indexes.iterative_scan:
        pytest.skip("pgvector before 0.8 has no iterative index scans")
    with runtime.db.transaction(system=True) as conn:
        crowded = ensure_project(conn, "crowded-" + uuid.uuid4().hex)
        small = ensure_project(conn, "small-" + uuid.uuid4().hex)
    for index in range(30):
        remember(runtime, crowded, "drink", value=f"green tea number {index}", subject="Tea Lover", cardinality="many")
    for drink in ["black coffee", "orange juice", "mint lemonade"]:
        remember(runtime, small, "drink", value=drink, subject="Someone", cardinality="many")
    visible = visible_for(runtime, small, ScopeRef(user="hareesh"))
    capped = RetrievalSettings(token_counter="utf8-bytes", candidate_pool=5, hnsw_max_scan_tuples=10)
    shape = runtime.vector_indexes.shape_for(runtime.embedder.model_id)
    assert shape is not None
    vector = runtime.embedder.embed(["green tea"])[0]
    with runtime.db.snapshot(system=True) as conn:
        assert (
            _iterative_vector_ranked(
                conn, visible, fact_store.fact_clause(TimeFilter()), runtime.embedder.model_id, vector, 5, shape, capped
            )
            is None
        )
        hits = search_facts(
            conn,
            visible=visible,
            query="green tea",
            time=TimeFilter(),
            k=5,
            model=runtime.embedder.model_id,
            vector=vector,
            settings=capped,
            reference_time=datetime.now(UTC),
            numbers_must_match=True,
            index=shape,
            iterative_scan=True,
        )
    assert sorted(hit.fact.object.display for hit in hits) == ["black coffee", "mint lemonade", "orange juice"]


def test_switching_precision_builds_the_new_index_and_drops_the_old(isolated_runtime: Runtime):
    runtime = isolated_runtime
    for precision in ("full", "half"):
        switched = Runtime(
            db=runtime.db,
            settings=runtime.settings.model_copy(
                update={
                    "retrieval": runtime.settings.retrieval.model_copy(update={"vector_index_precision": precision})
                }
            ),
            embedder=runtime.embedder,
            extractor=None,
            counter=runtime.counter,
        )
        build_vector_index(switched)
        shape = switched.vector_indexes.shape_for(runtime.embedder.model_id)
        assert shape is not None and shape.precision is VectorPrecision(precision)
        conn = connect(runtime.settings.database_url, vectors=False)
        try:
            for vectors in VECTOR_TABLES:
                for each in VectorPrecision:
                    state = index_state(conn, index_name(vectors, runtime.embedder.model_id, each))
                    assert state == ("valid" if each is shape.precision else "missing")
        finally:
            conn.close()
