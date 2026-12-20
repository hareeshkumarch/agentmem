from __future__ import annotations

import random
import uuid

import pytest
from agentmem_server.config import RetrievalSettings
from agentmem_server.domain.enums import EraseTargetKind
from agentmem_server.domain.values import normalize_text
from agentmem_server.services.entities import EntityService
from agentmem_server.services.erase import EraseRequest, EraseService
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.entities import entities_named_in
from agentmem_server.store.log import WriteContext
from agentmem_server.store.scopes import Project, ensure_project, resolve_scope, visible_scope_ids
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from .helpers import USER, remember

WORDS = [
    "lena",
    "novak",
    "ana",
    "anand",
    "hyderabad",
    "office",
    "café",
    "o'neil",
    "42",
    "4242",
    "blue",
    "bluebird",
    "x",
]


def visible_for(runtime: Runtime, project: Project) -> list[uuid.UUID]:
    with runtime.db.transaction(project.id) as conn:
        return list(visible_scope_ids(conn, resolve_scope(conn, project, USER, create=True)))


def reference(
    runtime: Runtime, project: Project, visible: list[uuid.UUID], text: str, threshold: float
) -> set[uuid.UUID]:
    with runtime.db.snapshot(project.id) as conn:
        rows = conn.execute(
            "SELECT DISTINCT a.entity_id FROM entity_aliases a JOIN entities e ON e.id = a.entity_id "
            "WHERE a.scope_id = ANY(%s) AND e.merged_into IS NULL AND word_similarity(a.alias_norm, %s) >= %s",
            (visible, normalize_text(text), threshold),
        ).fetchall()
    return {row["entity_id"] for row in rows}


def postings_match_aliases(runtime: Runtime, project: Project) -> bool:
    with runtime.db.snapshot(project.id) as conn:
        row = conn.execute(
            "SELECT"
            " (SELECT count(*) FROM ("
            "   SELECT a.entity_id, a.alias_norm, g.trigram, cardinality(show_trgm(a.alias_norm)) AS n"
            "   FROM entity_aliases a CROSS JOIN LATERAL unnest(show_trgm(a.alias_norm)) AS g (trigram)"
            "   EXCEPT SELECT entity_id, alias_norm, trigram, trigrams FROM entity_alias_trigrams) missing) AS missing,"
            " (SELECT count(*) FROM ("
            "   SELECT entity_id, alias_norm, trigram, trigrams FROM entity_alias_trigrams"
            "   EXCEPT SELECT a.entity_id, a.alias_norm, g.trigram, cardinality(show_trgm(a.alias_norm))"
            "   FROM entity_aliases a CROSS JOIN LATERAL unnest(show_trgm(a.alias_norm)) AS g (trigram)) extra)"
            " AS extra"
        ).fetchone()
    assert row is not None
    return row["missing"] == 0 and row["extra"] == 0


@pytest.fixture(scope="module")
def named(runtime: Runtime) -> tuple[Project, list[uuid.UUID]]:
    with runtime.db.transaction(system=True) as conn:
        project = ensure_project(conn, "names-" + uuid.uuid4().hex)
    rng = random.Random(7)
    for index in range(60):
        name = " ".join(rng.choice(WORDS) for _ in range(rng.randint(1, 3)))
        remember(runtime, project, "note", value=f"seen {index}", subject=name)
    return project, visible_for(runtime, project)


@settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    words=st.lists(st.sampled_from([*WORDS, "where", "does", "lenna", "novk", "hyd"]), min_size=1, max_size=7),
    threshold=st.sampled_from([0.3, 0.5, 0.6, 0.75, 0.9, 1.0]),
)
def test_name_lookup_matches_a_full_word_similarity_scan(
    runtime: Runtime, named: tuple[Project, list[uuid.UUID]], words: list[str], threshold: float
) -> None:
    project, visible = named
    text = " ".join(words)
    with runtime.db.snapshot(project.id) as conn:
        found = set(entities_named_in(conn, visible, text, threshold))
    assert found == reference(runtime, project, visible, text, threshold)


def test_name_lookup_uses_the_trigram_postings(runtime: Runtime, named: tuple[Project, list[uuid.UUID]]) -> None:
    project, visible = named
    assert postings_match_aliases(runtime, project)
    with runtime.db.snapshot(project.id) as conn:
        assert set(entities_named_in(conn, visible, "where does lena novak live", 0.6))


def test_postings_follow_merges_splits_and_erasure(runtime: Runtime) -> None:
    with runtime.db.transaction(system=True) as conn:
        project = ensure_project(conn, "names-" + uuid.uuid4().hex)
    remember(runtime, project, "lives_in", "Pune", subject="Priya")
    remember(runtime, project, "works_at", "Acme", subject="Priyanka")
    service = EntityService(runtime)
    [pair] = service.candidates(project, USER, None)
    merged = service.merge(project, USER, pair.entity.id, pair.candidate.id, WriteContext())
    assert postings_match_aliases(runtime, project)
    visible = visible_for(runtime, project)
    with runtime.db.snapshot(project.id) as conn:
        assert entities_named_in(conn, visible, "what about priyanka", 0.6) == [pair.candidate.id]

    service.split(project, merged.operation_id, WriteContext())
    assert postings_match_aliases(runtime, project)
    with runtime.db.snapshot(project.id) as conn:
        assert set(entities_named_in(conn, visible, "what about priyanka", 0.6)) == {pair.entity.id, pair.candidate.id}

    EraseService(runtime).erase(
        project, USER, EraseRequest(target=EraseTargetKind.ENTITY, entity_id=pair.entity.id), WriteContext()
    )
    assert postings_match_aliases(runtime, project)
    with runtime.db.snapshot(project.id) as conn:
        assert entities_named_in(conn, visible, "what about priyanka", 0.6) == [pair.candidate.id]


def test_name_lookup_stays_inside_the_project(runtime: Runtime, named: tuple[Project, list[uuid.UUID]]) -> None:
    _, visible = named
    with runtime.db.transaction(system=True) as conn:
        other = ensure_project(conn, "names-" + uuid.uuid4().hex)
    with runtime.db.snapshot(other.id) as conn:
        assert conn.execute("SELECT count(*) AS n FROM entity_alias_trigrams").fetchone() == {"n": 0}
        assert entities_named_in(conn, visible, "lena novak", 0.3) == []


def test_threshold_must_be_positive() -> None:
    with pytest.raises(ValueError) as error:
        RetrievalSettings(entity_match_threshold=0.0)
    assert "greater than 0" in str(error.value)
