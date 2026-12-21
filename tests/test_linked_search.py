from __future__ import annotations

from datetime import UTC, datetime

from agentmem_server.domain.models import FactFilter, ScopeRef, TimeFilter
from agentmem_server.domain.reads import SearchRequest
from agentmem_server.services.reads import ReadService
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.log import WriteContext
from agentmem_server.store.scopes import Project

from .helpers import USER, remember

QUESTION = "where does the manager of Asha Rao live"


def _reader(runtime: Runtime, seeds: int) -> ReadService:
    retrieval = runtime.settings.retrieval.model_copy(update={"link_seed_facts": seeds})
    return ReadService(
        Runtime(
            db=runtime.db,
            settings=runtime.settings.model_copy(update={"retrieval": retrieval}),
            embedder=runtime.embedder,
            extractor=None,
            counter=runtime.counter,
        )
    )


def _hits(runtime: Runtime, project: Project, seeds: int, request: SearchRequest, scope: ScopeRef = USER):
    return ReadService.search(_reader(runtime, seeds), project, scope, request, WriteContext()).hits


def _team(runtime: Runtime, project: Project) -> None:
    remember(runtime, project, "reports_to", "Ravi Menon", subject="Asha Rao")
    remember(runtime, project, "lives_in", "Pune", subject="Asha Rao")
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
