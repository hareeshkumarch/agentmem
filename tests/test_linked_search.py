from __future__ import annotations

from datetime import UTC, datetime
from itertools import pairwise

from agentmem_server.domain.enums import Cardinality
from agentmem_server.domain.models import FactFilter, ScopeRef, TimeFilter
from agentmem_server.domain.reads import SearchRequest
from agentmem_server.services.reads import ReadService
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.log import WriteContext
from agentmem_server.store.scopes import Project

from .helpers import USER, remember

QUESTION = "where does the manager of Asha Rao live"


def _reader(runtime: Runtime, seeds: int) -> ReadService:
    return ReadService(runtime.with_retrieval(link_seed_facts=seeds))


def _hits(runtime: Runtime, project: Project, seeds: int, request: SearchRequest, scope: ScopeRef = USER):
    return ReadService.search(_reader(runtime, seeds), project, scope, request, WriteContext()).hits


def _team(runtime: Runtime, project: Project) -> None:
    remember(runtime, project, "reports_to", "Ravi Menon", subject="Asha Rao", start=datetime(2024, 1, 1, tzinfo=UTC))
    remember(runtime, project, "lives_in", "Pune", subject="Asha Rao", start=datetime(2024, 1, 1, tzinfo=UTC))
    remember(runtime, project, "lives_in", "Chennai", subject="Ravi Menon", start=datetime(2025, 1, 1, tzinfo=UTC))
    remember(runtime, project, "lives_in", "Kochi", subject="Ravi Menon", start=datetime(2026, 6, 1, tzinfo=UTC))
    for index in range(30):
        remember(runtime, project, "lives_in", "Leeds", subject=f"Person {index}")


def _found(hits, subject: str, display: str) -> list[list[str]]:
    return [hit.matched_by for hit in hits if hit.fact.subject.name == subject and hit.fact.object.display == display]


def test_links_bring_in_facts_about_the_entity_a_result_points_to(runtime: Runtime, project: Project):
    _team(runtime, project)
    linked = _found(_hits(runtime, project, 5, SearchRequest(query=QUESTION, k=5)), "Ravi Menon", "Kochi")
    assert linked and "linked" in linked[0]
    assert not _found(_hits(runtime, project, 0, SearchRequest(query=QUESTION, k=5)), "Ravi Menon", "Kochi")


def test_links_can_be_turned_off(runtime: Runtime, project: Project):
    _team(runtime, project)
    hits = _hits(runtime, project, 0, SearchRequest(query=QUESTION, k=50))
    assert all("linked" not in hit.matched_by for hit in hits)


def test_linked_facts_respect_the_time_asked_about(runtime: Runtime, project: Project):
    _team(runtime, project)
    past = SearchRequest(query=QUESTION, k=5, time=TimeFilter(as_of=datetime(2025, 6, 1, tzinfo=UTC)))
    hits = _hits(runtime, project, 5, past)
    assert _found(hits, "Ravi Menon", "Chennai")
    assert not _found(hits, "Ravi Menon", "Kochi")


def test_linked_facts_respect_filters(runtime: Runtime, project: Project):
    _team(runtime, project)
    only_reports = SearchRequest(query=QUESTION, k=10, filters=FactFilter(predicates=["reports_to"]))
    hits = _hits(runtime, project, 5, only_reports)
    assert hits and all(hit.fact.predicate == "reports_to" for hit in hits)


def test_links_never_cross_into_scopes_the_caller_cannot_see(runtime: Runtime, project: Project):
    other = ScopeRef(user="someone-else")
    remember(runtime, project, "reports_to", "Ravi Menon", subject="Asha Rao")
    remember(runtime, project, "lives_in", "Kochi", subject="Ravi Menon", scope=other)
    hits = _hits(runtime, project, 5, SearchRequest(query=QUESTION, k=10))
    assert not _found(hits, "Ravi Menon", "Kochi")


def test_results_without_entity_objects_link_to_nothing(runtime: Runtime, project: Project):
    remember(runtime, project, "age", value=31, subject="Asha Rao")
    hits = _hits(runtime, project, 5, SearchRequest(query="how old is Asha Rao", k=5))
    assert hits and all("linked" not in hit.matched_by for hit in hits)


TWO_HOPS = "where does the manager of the manager of Asha Rao live"


def _chain(runtime: Runtime, project: Project, people: list[str], home: str) -> None:
    for worker, manager in pairwise(people):
        remember(runtime, project, "reports_to", manager, subject=worker)
    remember(runtime, project, "lives_in", home, subject=people[-1])
    for index in range(30):
        remember(runtime, project, "lives_in", "Leeds", subject=f"Person {index}")


def _reader_with(runtime: Runtime, **retrieval: object) -> ReadService:
    return ReadService(runtime.with_retrieval(**retrieval))


def _ask(runtime: Runtime, project: Project, question: str, k: int = 10, **retrieval: object):
    reader = _reader_with(runtime, **retrieval)
    return reader.search(project, USER, SearchRequest(query=question, k=k), WriteContext()).hits


def test_links_reach_two_hops_away(runtime: Runtime, project: Project):
    _chain(runtime, project, ["Asha Rao", "Ravi Menon", "Meera Iyer"], "Goa")
    hits = _ask(runtime, project, TWO_HOPS, link_hops=2)
    assert _found(hits, "Meera Iyer", "Goa") == [["linked"]]


def test_one_hop_stops_before_the_second(runtime: Runtime, project: Project):
    _chain(runtime, project, ["Asha Rao", "Ravi Menon", "Meera Iyer"], "Goa")
    assert not _found(_ask(runtime, project, TWO_HOPS, link_hops=1), "Meera Iyer", "Goa")


def test_hops_are_bounded_by_the_setting(runtime: Runtime, project: Project):
    chain = ["Asha Rao", "Ravi Menon", "Meera Iyer", "Omar Khan", "Lina Park"]
    _chain(runtime, project, chain, "Goa")
    question = "where does the manager of the manager of the manager of the manager of Asha Rao live"
    assert not _found(_ask(runtime, project, question, k=50, link_hops=3), "Lina Park", "Goa")
    assert _found(_ask(runtime, project, question, k=50, link_hops=4), "Lina Park", "Goa")


def test_each_hop_counts_for_less_than_the_one_before(runtime: Runtime, project: Project):
    _chain(runtime, project, ["Asha Rao", "Ravi Menon", "Meera Iyer"], "Goa")
    remember(runtime, project, "lives_in", "Kochi", subject="Ravi Menon")
    hits = _ask(runtime, project, TWO_HOPS, k=50, link_hops=2)
    scores = {(hit.fact.subject.name, hit.fact.object.display): hit.score for hit in hits}
    assert scores[("Ravi Menon", "Kochi")] > scores[("Meera Iyer", "Goa")]


def test_a_reporting_loop_does_not_repeat_or_run_forever(runtime: Runtime, project: Project):
    remember(runtime, project, "reports_to", "Ravi Menon", subject="Asha Rao")
    remember(runtime, project, "reports_to", "Asha Rao", subject="Ravi Menon")
    remember(runtime, project, "lives_in", "Pune", subject="Asha Rao")
    hits = _ask(runtime, project, TWO_HOPS, k=50, link_hops=10)
    ids = [hit.fact.id for hit in hits]
    assert len(ids) == len(set(ids))
    assert all(hit.matched_by.count("linked") <= 1 for hit in hits)


def test_the_second_hop_respects_the_time_asked_about(runtime: Runtime, project: Project):
    start = datetime(2024, 1, 1, tzinfo=UTC)
    remember(runtime, project, "reports_to", "Ravi Menon", subject="Asha Rao", start=start)
    remember(runtime, project, "reports_to", "Meera Iyer", subject="Ravi Menon", start=start)
    remember(runtime, project, "lives_in", "Goa", subject="Meera Iyer", start=datetime(2026, 6, 1, tzinfo=UTC))
    past = SearchRequest(query=TWO_HOPS, k=20, time=TimeFilter(as_of=datetime(2025, 6, 1, tzinfo=UTC)))
    hits = _reader_with(runtime, link_hops=2).search(project, USER, past, WriteContext()).hits
    assert not _found(hits, "Meera Iyer", "Goa")


def test_the_second_hop_never_crosses_into_scopes_the_caller_cannot_see(runtime: Runtime, project: Project):
    remember(runtime, project, "reports_to", "Ravi Menon", subject="Asha Rao")
    remember(runtime, project, "reports_to", "Meera Iyer", subject="Ravi Menon")
    remember(runtime, project, "lives_in", "Goa", subject="Meera Iyer", scope=ScopeRef(user="someone-else"))
    assert not _found(_ask(runtime, project, TWO_HOPS, k=50, link_hops=2), "Meera Iyer", "Goa")


def test_a_branching_hop_keeps_only_the_strongest_paths(runtime: Runtime, project: Project):
    remember(runtime, project, "reports_to", "Ravi Menon", subject="Asha Rao")
    for index in range(12):
        remember(runtime, project, "mentors", f"Mentee {index}", subject="Ravi Menon", cardinality=Cardinality.MANY)
        remember(runtime, project, "lives_in", "Leeds", subject=f"Mentee {index}")
    hits = _ask(runtime, project, TWO_HOPS, k=50, link_hops=2, link_seed_facts=2)
    reached = {hit.fact.subject.name for hit in hits if hit.matched_by == ["linked"]}
    assert len({name for name in reached if name.startswith("Mentee")}) <= 2
