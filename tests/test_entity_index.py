from __future__ import annotations

import uuid
from dataclasses import replace

from agentmem_server.domain.models import ScopeRef
from agentmem_server.services.indexing import index_spec
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.entities import _semantic_exact, _semantic_indexed, entities_named_in
from agentmem_server.store.scopes import Project, ensure_project, resolve_scope, visible_scope_ids
from agentmem_server.store.vector_index import ENTITY_VECTORS, index_state

from .helpers import remember

NAMES = ["Lena Novak", "Ivan Novak", "Hyderabad Office", "Coimbatore Campus", "Blue Hatchback", "Green Tea Shop"]


def visible_for(runtime: Runtime, project: Project) -> list[uuid.UUID]:
    with runtime.db.transaction(project.id) as conn:
        return list(visible_scope_ids(conn, resolve_scope(conn, project, ScopeRef(user="hareesh"), create=True)))


def fresh_project(runtime: Runtime) -> Project:
    with runtime.db.transaction(system=True) as conn:
        return ensure_project(conn, "entities-" + uuid.uuid4().hex)


def test_entity_embeddings_have_their_own_index(runtime: Runtime):
    spec = index_spec(runtime, ENTITY_VECTORS)
    assert spec.name.startswith("entity_embeddings_hnsw_")
    with runtime.db.snapshot(system=True) as conn:
        assert index_state(conn, spec.name) == "valid"
    assert runtime.vector_indexes.dimensions_for(runtime.embedder.model_id, ENTITY_VECTORS) == spec.dimensions
    assert runtime.entity_thresholds.index is not None


def test_indexed_entity_candidates_match_an_exact_scan(runtime: Runtime):
    project = fresh_project(runtime)
    for round_number in range(5):
        for name in NAMES:
            remember(runtime, project, "note", value=f"seen {round_number}", subject=f"{name} {round_number}")
    visible = visible_for(runtime, project)
    thresholds = replace(runtime.entity_thresholds, review_embedding=0.0, semantic_limit=8)
    window = thresholds.index
    assert window is not None
    for query in ["lena novak", "green tea", "office in hyderabad"]:
        vector = runtime.embedder.embed([query])[0]
        with runtime.db.snapshot(system=True) as conn:
            exact = _semantic_exact(conn, visible, runtime.embedder.model_id, vector, thresholds)
            indexed = _semantic_indexed(conn, visible, runtime.embedder.model_id, vector, thresholds, window)
        assert indexed is not None
        assert len(indexed) == len(exact) == 8
        boundary = min(score for _, score in exact)
        assert sum(1 for _, score in indexed if score >= boundary - 1e-6) >= 7


def test_indexed_entity_candidates_stop_at_the_similarity_floor(runtime: Runtime):
    project = fresh_project(runtime)
    for name in NAMES:
        remember(runtime, project, "note", value="seen", subject=name)
    visible = visible_for(runtime, project)
    thresholds = replace(runtime.entity_thresholds, review_embedding=0.999, semantic_limit=5)
    window = thresholds.index
    assert window is not None
    vector = runtime.embedder.embed(["something unrelated entirely"])[0]
    with runtime.db.snapshot(system=True) as conn:
        indexed = _semantic_indexed(conn, visible, runtime.embedder.model_id, vector, thresholds, window)
        exact = _semantic_exact(conn, visible, runtime.embedder.model_id, vector, thresholds)
    assert indexed == exact == []


def test_crowded_index_falls_back_to_an_exact_scan(runtime: Runtime):
    crowded = fresh_project(runtime)
    small = fresh_project(runtime)
    for index in range(40):
        remember(runtime, crowded, "note", value="seen", subject=f"Lena Novak {index}")
    remember(runtime, small, "note", value="seen", subject="Lena Nowak")
    visible = visible_for(runtime, small)
    thresholds = replace(runtime.entity_thresholds, review_embedding=0.0, semantic_limit=1)
    window = thresholds.index
    assert window is not None
    tight = replace(window, overfetch=1, max_ef_search=10)
    vector = runtime.embedder.embed(["lena novak"])[0]
    with runtime.db.snapshot(system=True) as conn:
        assert _semantic_indexed(conn, visible, runtime.embedder.model_id, vector, thresholds, tight) is None
        found = _semantic_exact(conn, visible, runtime.embedder.model_id, vector, thresholds)
    assert len(found) == 1


def test_mentioned_entities_are_found_by_word_similarity(runtime: Runtime):
    project = fresh_project(runtime)
    remember(runtime, project, "note", value="seen", subject="Lena Novak")
    remember(runtime, project, "note", value="seen", subject="Ivan Petrov")
    visible = visible_for(runtime, project)
    with runtime.db.snapshot(system=True) as conn:
        found = entities_named_in(conn, visible, "what does lena novak like", 0.6, numbers_must_match=False)
        names = conn.execute("SELECT name FROM entities WHERE id = ANY(%s)", (found,)).fetchall()
    assert [row["name"] for row in names] == ["Lena Novak"]
