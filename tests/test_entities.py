from __future__ import annotations

import pytest
from agentmem_server.domain.errors import ConflictError
from agentmem_server.domain.models import TimeFilter
from agentmem_server.services.entities import EntityService
from agentmem_server.store.log import WriteContext

from .helpers import USER, current, displays, remember


def _subject_ids(runtime, project, predicate):
    return {fact.subject.id for fact in current(runtime, project, predicate)}


def test_exact_alias_reuses_entity(runtime, project):
    remember(runtime, project, "lives_in", "Pune", subject="Priya")
    remember(runtime, project, "works_at", "Acme", subject="priya")
    assert _subject_ids(runtime, project, "lives_in") == _subject_ids(runtime, project, "works_at")


def test_near_name_is_not_merged_and_is_flagged(runtime, project):
    remember(runtime, project, "lives_in", "Pune", subject="Priya")
    remember(runtime, project, "lives_in", "Chennai", subject="Priyanka")
    assert len(_subject_ids(runtime, project, "lives_in")) == 2
    pairs = EntityService(runtime).candidates(project, USER, None)
    assert {(pair.entity.name, pair.candidate.name) for pair in pairs} == {("Priyanka", "Priya")}


def test_clear_fuzzy_match_is_used(runtime, project):
    remember(runtime, project, "lives_in", "Pune", subject="Express Analytics Inc")
    remember(runtime, project, "works_on", "Kainet", subject="Express Analytics Inc.", cardinality="many")
    assert _subject_ids(runtime, project, "lives_in") == _subject_ids(runtime, project, "works_on")


def test_names_with_different_numbers_never_match(runtime, project):
    remember(runtime, project, "capacity", value=40, subject="Room 101")
    remember(runtime, project, "capacity", value=12, subject="Room 102")
    remember(runtime, project, "floor", value=1, subject="room 101")
    assert len(_subject_ids(runtime, project, "capacity")) == 2
    assert _subject_ids(runtime, project, "floor") < _subject_ids(runtime, project, "capacity")
    assert EntityService(runtime).candidates(project, USER, None) == []


def test_number_rule_can_be_switched_off(runtime, project):
    from dataclasses import replace

    from agentmem_server.services.runtime import Runtime

    loose = Runtime(
        db=runtime.db,
        settings=runtime.settings.model_copy(
            update={"resolution": runtime.settings.resolution.model_copy(update={"entity_numbers_must_match": False})}
        ),
        embedder=runtime.embedder,
        extractor=runtime.extractor,
        counter=runtime.counter,
        vector_indexes=runtime.vector_indexes,
    )
    assert replace(loose.entity_thresholds, numbers_must_match=True) == runtime.entity_thresholds
    remember(loose, project, "capacity", value=40, subject="Room 101")
    remember(loose, project, "occupancy", value=12, subject="Room 102")
    assert _subject_ids(runtime, project, "capacity") == _subject_ids(runtime, project, "occupancy")


def test_typed_names_stay_apart(runtime, project):
    remember(runtime, project, "founded_in", value=1998, subject="Jordan", subject_type="company")
    remember(runtime, project, "age", value=31, subject="Jordan", subject_type="person")
    assert _subject_ids(runtime, project, "founded_in") != _subject_ids(runtime, project, "age")


def test_ambiguous_alias_creates_new_entity_and_records_candidates(runtime, project):
    remember(runtime, project, "role", value="sister", subject="Sam", subject_type="person")
    remember(runtime, project, "founded_in", value=2001, subject="Sam", subject_type="company")
    remember(runtime, project, "lives_in", "Delhi", subject="Sam")
    ids = _subject_ids(runtime, project, "role") | _subject_ids(runtime, project, "founded_in")
    assert len(ids) == 2
    assert not (_subject_ids(runtime, project, "lives_in") & ids)
    pairs = EntityService(runtime).candidates(project, USER, None)
    assert {pair.candidate.id for pair in pairs} == ids


def test_merge_then_split_restores_both(runtime, project):
    remember(runtime, project, "lives_in", "Pune", subject="Priya")
    remember(runtime, project, "works_at", "Acme", subject="Priyanka")
    [pair] = EntityService(runtime).candidates(project, USER, None)
    service = EntityService(runtime)
    merged = service.merge(project, USER, pair.entity.id, pair.candidate.id, WriteContext())
    assert merged.moved_facts == 1 and merged.moved_aliases == ["priyanka"]
    assert _subject_ids(runtime, project, "works_at") == _subject_ids(runtime, project, "lives_in")
    assert service.candidates(project, USER, None) == []
    remember(runtime, project, "works_at", "Globex", subject="priyanka")
    split = service.split(project, merged.operation_id, WriteContext())
    assert split.restored.name == "Priyanka"
    history = current(runtime, project, "works_at", TimeFilter(include_history=True))
    assert {fact.object.display: fact.subject.id for fact in history} == {
        "Acme": pair.entity.id,
        "Globex": pair.candidate.id,
    }
    assert displays(current(runtime, project, "works_at")) == ["Globex"]
    assert _subject_ids(runtime, project, "lives_in") == {pair.candidate.id}
    with pytest.raises(ConflictError):
        service.split(project, merged.operation_id, WriteContext())


def test_merge_refuses_two_current_values(runtime, project):
    remember(runtime, project, "lives_in", "Pune", subject="Priya")
    remember(runtime, project, "lives_in", "Chennai", subject="Priyanka")
    [pair] = EntityService(runtime).candidates(project, USER, None)
    with pytest.raises(ConflictError) as error:
        EntityService(runtime).merge(project, USER, pair.entity.id, pair.candidate.id, WriteContext())
    assert "lives_in" in str(error.value)
