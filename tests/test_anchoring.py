from __future__ import annotations

import uuid

import pytest
from agentmem_server.domain.reads import SearchHit, SearchRequest
from agentmem_server.services.reads import ReadService
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.log import WriteContext
from agentmem_server.store.scopes import Project, ensure_project

from .helpers import USER, remember


def _ask(runtime: Runtime, project: Project, question: str, k: int = 10, **retrieval: object) -> list[SearchHit]:
    reader = ReadService(runtime.with_retrieval(**retrieval))
    return reader.search(project, USER, SearchRequest(query=question, k=k), WriteContext()).hits


def _look_alikes(runtime: Runtime, project: Project) -> None:
    for index in range(250):
        remember(runtime, project, "lives_in", "Leeds", subject=f"Jia Ito {index}")
    for number in range(80, 95):
        name = f"Kofi Haddad {number}"
        remember(runtime, project, "lives_in", "Lisbon", subject=name)
        remember(runtime, project, "works_at", "Contoso", subject=name)
        remember(runtime, project, "reports_to", f"Lena Smith {number}", subject=name)


def _team(runtime: Runtime, project: Project) -> None:
    remember(runtime, project, "reports_to", "Ben Okafor 25", subject="Kofi Haddad 202")
    remember(runtime, project, "lives_in", "Denver", subject="Kofi Haddad 202")
    remember(runtime, project, "reports_to", "Asha Rao 0", subject="Ben Okafor 25")
    remember(runtime, project, "lives_in", "Pune", subject="Ben Okafor 25")
    remember(runtime, project, "lives_in", "Gdansk", subject="Asha Rao 0")


@pytest.fixture(scope="module")
def team(runtime: Runtime) -> Project:
    with runtime.db.transaction(system=True) as conn:
        shared = ensure_project(conn, "anchoring-" + uuid.uuid4().hex)
    _look_alikes(runtime, shared)
    _team(runtime, shared)
    remember(runtime, shared, "works_at", "Northwind", subject="Mira Das")
    remember(runtime, shared, "hobby", value="late night jazz", subject="Mira Das", cardinality="many")
    remember(runtime, shared, "lives_in", "Kochi", subject="Ravindra Menon")
    return shared


def _pairs(hits: list[SearchHit]) -> list[tuple[str, str]]:
    return [(hit.fact.subject.name, hit.fact.object.display) for hit in hits]


TWO_HOPS = "where does the manager of the manager of Kofi Haddad 202 live"


def test_the_two_hop_answer_beats_facts_about_look_alike_names(runtime: Runtime, team: Project):
    assert ("Asha Rao 0", "Gdansk") in _pairs(_ask(runtime, team, TWO_HOPS))


def test_without_anchoring_look_alike_names_crowd_out_the_two_hop_answer(runtime: Runtime, team: Project):
    hits = _ask(runtime, team, TWO_HOPS, anchor_to_named_entities=False)
    assert ("Asha Rao 0", "Gdansk") not in _pairs(hits)


def test_facts_about_the_named_person_come_before_look_alikes(runtime: Runtime, team: Project):
    hits = _ask(runtime, team, "where does Kofi Haddad 202 live", k=20)
    names = [hit.fact.subject.name for hit in hits]
    first_other = next(index for index, name in enumerate(names) if name.startswith("Kofi Haddad 8"))
    assert all(name != "Kofi Haddad 202" for name in names[first_other:])


def test_hits_say_whether_they_are_tied_to_a_named_entity(runtime: Runtime, team: Project):
    hits = _ask(runtime, team, TWO_HOPS, k=30)
    for hit in hits:
        tied = hit.fact.subject.name in {"Kofi Haddad 202", "Ben Okafor 25", "Asha Rao 0"}
        assert hit.anchored == tied, (hit.fact.statement, hit.anchored)


def test_anchored_hits_come_first_and_each_group_is_ordered_by_score(runtime: Runtime, team: Project):
    hits = _ask(runtime, team, TWO_HOPS, k=30)
    flags = [hit.anchored for hit in hits]
    assert flags == sorted(flags, reverse=True)
    for group in (True, False):
        scores = [hit.score for hit in hits if hit.anchored is group]
        assert scores == sorted(scores, reverse=True)


def test_a_named_object_anchors_the_facts_that_point_at_it(runtime: Runtime, team: Project):
    hits = _ask(runtime, team, "who works at Northwind")
    assert _pairs(hits)[:1] == [("Mira Das", "Northwind")]
    assert hits[0].anchored


def test_a_question_without_names_anchors_nothing(runtime: Runtime, team: Project):
    hits = _ask(runtime, team, "jazz")
    assert hits and not any(hit.anchored for hit in hits)


def test_turning_anchoring_off_marks_nothing(runtime: Runtime, team: Project):
    assert not any(hit.anchored for hit in _ask(runtime, team, TWO_HOPS, anchor_to_named_entities=False))


def test_a_misspelt_name_still_anchors_its_facts(runtime: Runtime, team: Project):
    hits = _ask(runtime, team, "where does Ravindra Menom live")
    assert _pairs(hits)[:1] == [("Ravindra Menon", "Kochi")] and hits[0].anchored


def test_links_from_look_alikes_are_not_followed_when_a_name_is_given(runtime: Runtime, team: Project):
    hits = _ask(runtime, team, TWO_HOPS, k=50)
    reached = {hit.fact.subject.name for hit in hits if hit.matched_by == ["linked"]}
    assert not any(name.startswith("Lena Smith") for name in reached)
