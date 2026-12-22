from __future__ import annotations

import random
import uuid
from dataclasses import replace

import pytest
from agentmem_server.config import RetrievalSettings
from agentmem_server.domain.enums import EraseTargetKind
from agentmem_server.domain.erasure import EraseRequest
from agentmem_server.domain.values import normalize_text
from agentmem_server.services.entities import EntityService
from agentmem_server.services.erasure import EraseService
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.entities import SHORT_ALIAS_TRIGRAMS, _candidates, entities_named_in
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
            "WHERE a.scope_id = ANY(%s) AND e.merged_into IS NULL AND CASE"
            " WHEN cardinality(show_trgm(a.alias_norm)) <= %s THEN strict_word_similarity(a.alias_norm, %s)"
            " ELSE word_similarity(a.alias_norm, %s) END >= %s",
            (visible, SHORT_ALIAS_TRIGRAMS, normalize_text(text), normalize_text(text), threshold),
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
        found = set(entities_named_in(conn, visible, text, threshold, numbers_must_match=False))
    assert found == reference(runtime, project, visible, text, threshold)


def test_name_lookup_uses_the_trigram_postings(runtime: Runtime, named: tuple[Project, list[uuid.UUID]]) -> None:
    project, visible = named
    assert postings_match_aliases(runtime, project)
    with runtime.db.snapshot(project.id) as conn:
        assert set(entities_named_in(conn, visible, "where does lena novak live", 0.6, numbers_must_match=False))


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
        assert entities_named_in(conn, visible, "what about priyanka", 0.6, numbers_must_match=False) == [
            pair.candidate.id
        ]

    service.split(project, merged.operation_id, WriteContext())
    assert postings_match_aliases(runtime, project)
    with runtime.db.snapshot(project.id) as conn:
        assert set(entities_named_in(conn, visible, "what about priyanka", 0.6, numbers_must_match=False)) == {
            pair.entity.id,
            pair.candidate.id,
        }

    EraseService(runtime).erase(
        project, USER, EraseRequest(target=EraseTargetKind.ENTITY, entity_id=pair.entity.id), WriteContext()
    )
    assert postings_match_aliases(runtime, project)
    with runtime.db.snapshot(project.id) as conn:
        assert entities_named_in(conn, visible, "what about priyanka", 0.6, numbers_must_match=False) == [
            pair.candidate.id
        ]


def test_name_lookup_stays_inside_the_project(runtime: Runtime, named: tuple[Project, list[uuid.UUID]]) -> None:
    _, visible = named
    with runtime.db.transaction(system=True) as conn:
        other = ensure_project(conn, "names-" + uuid.uuid4().hex)
    with runtime.db.snapshot(other.id) as conn:
        assert conn.execute("SELECT count(*) AS n FROM entity_alias_trigrams").fetchone() == {"n": 0}
        assert entities_named_in(conn, visible, "lena novak", 0.3, numbers_must_match=False) == []


def test_threshold_must_be_positive() -> None:
    with pytest.raises(ValueError) as error:
        RetrievalSettings(entity_match_threshold=0.0)
    assert "greater than 0" in str(error.value)


def test_names_with_numbers_need_the_same_numbers_in_the_query(runtime: Runtime) -> None:
    with runtime.db.transaction(system=True) as conn:
        project = ensure_project(conn, "names-" + uuid.uuid4().hex)
    remember(runtime, project, "capacity", value=40, subject="Room 101")
    remember(runtime, project, "capacity", value=12, subject="Room 102")
    remember(runtime, project, "capacity", value=90, subject="Main Hall")
    visible = visible_for(runtime, project)
    with runtime.db.snapshot(project.id) as conn:
        strict = entities_named_in(conn, visible, "is room 101 free", 0.6, numbers_must_match=True)
        loose = entities_named_in(conn, visible, "is room 101 free", 0.6, numbers_must_match=False)
        hall = entities_named_in(conn, visible, "main hall for 101 people", 0.6, numbers_must_match=True)
    assert len(strict) == 1
    assert len(loose) == 2
    assert len(hall) == 1


@settings(max_examples=120, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    words=st.lists(st.sampled_from([*WORDS, "lenna", "novk", "hyd", "blu"]), min_size=1, max_size=3),
    threshold=st.sampled_from([0.2, 0.3, 0.4, 0.6, 0.9, 1.0]),
)
def test_resolution_candidates_match_a_full_similarity_scan(
    runtime: Runtime, named: tuple[Project, list[uuid.UUID]], words: list[str], threshold: float
) -> None:
    project, visible = named
    alias = normalize_text(" ".join(words))
    thresholds = replace(
        runtime.entity_thresholds, review_trigram=threshold, review_embedding=2.0, numbers_must_match=False
    )
    vector = runtime.embedder.embed([alias])[0]
    with runtime.db.snapshot(project.id) as conn:
        found = {
            (candidate.row["id"], round(candidate.trigram, 6))
            for candidate in _candidates(conn, visible, alias, runtime.embedder.model_id, vector, thresholds)
            if candidate.trigram > 0
        }
        rows = conn.execute(
            "SELECT a.entity_id, max(similarity(a.alias_norm, %(alias)s)) AS trigram FROM entity_aliases a"
            " JOIN entities e ON e.id = a.entity_id"
            " WHERE a.scope_id = ANY(%(visible)s) AND e.merged_into IS NULL"
            " AND similarity(a.alias_norm, %(alias)s) >= %(threshold)s GROUP BY a.entity_id",
            {"alias": alias, "visible": visible, "threshold": threshold},
        ).fetchall()
    assert found == {(row["entity_id"], round(float(row["trigram"]), 6)) for row in rows}


@pytest.fixture(scope="module")
def crowded(runtime: Runtime) -> tuple[Project, list[uuid.UUID]]:
    with runtime.db.transaction(system=True) as conn:
        project = ensure_project(conn, "names-" + uuid.uuid4().hex)
    for index in range(40):
        remember(runtime, project, "note", value=f"seen {index}", subject=f"Kofi Haddad {index}")
    remember(runtime, project, "note", value="seen", subject="Kofi Haddad")
    remember(runtime, project, "note", value="seen", subject="Al")
    remember(runtime, project, "note", value="seen", subject="Zanele Mbeki")
    return project, visible_for(runtime, project)


def _names(runtime: Runtime, crowded: tuple[Project, list[uuid.UUID]], text: str) -> set[str]:
    project, visible = crowded
    with runtime.db.snapshot(project.id) as conn:
        found = entities_named_in(conn, visible, text, 0.6, numbers_must_match=True)
        rows = conn.execute("SELECT name FROM entities WHERE id = ANY(%s)", (found,)).fetchall()
    return {row["name"] for row in rows}


def test_a_name_made_only_of_common_fragments_is_still_found(
    runtime: Runtime, crowded: tuple[Project, list[uuid.UUID]]
) -> None:
    assert _names(runtime, crowded, "where does kofi haddad live") == {"Kofi Haddad"}


def test_a_name_with_a_number_is_found_among_look_alikes(
    runtime: Runtime, crowded: tuple[Project, list[uuid.UUID]]
) -> None:
    assert _names(runtime, crowded, "where does kofi haddad 37 live") == {"Kofi Haddad 37", "Kofi Haddad"}


def test_a_very_short_name_is_found(runtime: Runtime, crowded: tuple[Project, list[uuid.UUID]]) -> None:
    assert "Al" in _names(runtime, crowded, "ask al about it")


def test_a_rare_name_is_found_next_to_common_ones(runtime: Runtime, crowded: tuple[Project, list[uuid.UUID]]) -> None:
    assert "Zanele Mbeki" in _names(runtime, crowded, "did kofi haddad meet zanele mbeki")


def test_a_query_with_no_name_finds_none(runtime: Runtime, crowded: tuple[Project, list[uuid.UUID]]) -> None:
    assert _names(runtime, crowded, "what is the weather tomorrow") == set()
