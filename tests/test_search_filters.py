from __future__ import annotations

from agentmem import Memory
from agentmem_server.domain.models import FactFilter, ScopeRef
from agentmem_server.domain.reads import ContextRequest, SearchRequest
from agentmem_server.services.reads import ReadService
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.log import WriteContext
from agentmem_server.store.scopes import Project
from fastapi.testclient import TestClient

from .helpers import USER, remember


def search(runtime: Runtime, project: Project, query: str, scope: ScopeRef = USER, **filters: object):
    request = SearchRequest(query=query, k=20, filters=FactFilter.model_validate(filters) if filters else None)
    return ReadService(runtime).search(project, scope, request, WriteContext()).hits


def test_predicate_filter_keeps_only_named_predicates(runtime: Runtime, project: Project):
    remember(runtime, project, "lives_in", "Pune")
    remember(runtime, project, "works_at", "Acme")
    hits = search(runtime, project, "Hareesh Pune Acme", predicates=["Works At"])
    assert [hit.fact.predicate for hit in hits] == ["works_at"]


def test_entity_filter_matches_subject_or_object(runtime: Runtime, project: Project):
    acme = remember(runtime, project, "works_at", "Acme").facts[0].object.entity
    remember(runtime, project, "lives_in", "Pune")
    remember(runtime, project, "founded_in", value=1999, subject="Acme")
    assert acme is not None
    hits = search(runtime, project, "Acme Hareesh Pune", entity_ids=[acme.id])
    assert sorted(hit.fact.predicate for hit in hits) == ["founded_in", "works_at"]


def test_status_filter_selects_contested_values(runtime: Runtime, project: Project):
    remember(runtime, project, "lives_in", "Pune")
    remember(runtime, project, "lives_in", "Delhi", source_kind="agent_message")
    hits = search(runtime, project, "Hareesh lives in", statuses=["contested"])
    assert [hit.fact.object.display for hit in hits] == ["Delhi"]
    both = search(runtime, project, "Hareesh lives in")
    assert sorted(hit.fact.object.display for hit in both) == ["Delhi", "Pune"]


def test_the_same_fact_in_two_visible_scopes_is_returned_once(runtime: Runtime, project: Project):
    agent = ScopeRef(user="hareesh", agent="helper")
    remember(runtime, project, "likes", "green tea", cardinality="many")
    remember(runtime, project, "likes", "green tea", cardinality="many", scope=agent)
    hits = search(runtime, project, "green tea", scope=agent)
    assert [hit.fact.object.display for hit in hits] == ["green tea"]
    context = ReadService(runtime).context(
        project, agent, ContextRequest(query="green tea", token_budget=500), WriteContext()
    )
    assert context.text.count("green tea") == 1


def test_sdk_passes_filters(client: TestClient, api_key: str):
    memory = Memory(api_key=api_key, user="hareesh", http_client=client)
    memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
    memory.remember_fact("Hareesh", "works_at", entity="Acme", cardinality="one")
    hits = memory.search("Hareesh", predicates=["lives_in"])
    assert [hit.fact.predicate for hit in hits] == ["lives_in"]
    packed = memory.context("Hareesh", token_budget=300, predicates=["works_at"])
    assert "Acme" in packed.text and "Pune" not in packed.text
