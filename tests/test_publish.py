from __future__ import annotations

import pytest
from agentmem import AgentMemError, Memory
from agentmem_server.domain.enums import OperationKind, ScopeKind
from agentmem_server.domain.errors import ConflictError, ValidationFailedError
from agentmem_server.domain.models import ScopeRef
from agentmem_server.services.inspection import InspectService
from agentmem_server.services.runtime import Runtime
from agentmem_server.services.writes import WriteService
from agentmem_server.store.log import WriteContext
from agentmem_server.store.scopes import Project
from fastapi.testclient import TestClient

from .helpers import current, displays, remember

AGENT_A = ScopeRef(user="hareesh", agent="researcher")
AGENT_B = ScopeRef(user="hareesh", agent="writer")
USER = ScopeRef(user="hareesh")


def test_published_fact_becomes_visible_to_sibling_agents(runtime: Runtime, project: Project):
    learned = remember(runtime, project, "prefers_editor", "Neovim", scope=AGENT_A).facts[0]
    assert current(runtime, project, "prefers_editor", scope=AGENT_B) == []
    result = WriteService(runtime).publish(
        project, AGENT_A, learned.id, ScopeKind.USER, WriteContext(actor="researcher")
    )
    shared = result.facts[0]
    assert shared.id != learned.id and shared.scope_id != learned.scope_id
    assert displays(current(runtime, project, "prefers_editor", scope=AGENT_B)) == ["Neovim"]
    assert displays(current(runtime, project, "prefers_editor", scope=AGENT_A)) == ["Neovim", "Neovim"]
    operations = InspectService(runtime).operations(
        project, kind=OperationKind.PUBLISH, run_id=None, rule_prefix=None, fact_id=None, before_seq=None, limit=10
    )
    assert [op.payload["published_from"] for op in operations] == [str(learned.id)]


def test_publishing_twice_reinforces_instead_of_duplicating(runtime: Runtime, project: Project):
    learned = remember(runtime, project, "prefers_editor", "Neovim", scope=AGENT_A).facts[0]
    service = WriteService(runtime)
    service.publish(project, AGENT_A, learned.id, ScopeKind.USER, WriteContext())
    again = service.publish(project, AGENT_A, learned.id, ScopeKind.USER, WriteContext())
    assert again.changes[0].rule == "reinforce"
    assert len(current(runtime, project, "prefers_editor", scope=USER)) == 1


def test_publish_needs_a_scope_above_the_fact(runtime: Runtime, project: Project):
    learned = remember(runtime, project, "prefers_editor", "Neovim", scope=AGENT_A).facts[0]
    with pytest.raises(ValidationFailedError):
        WriteService(runtime).publish(project, AGENT_A, learned.id, ScopeKind.AGENT, WriteContext())
    with pytest.raises(ValidationFailedError):
        WriteService(runtime).publish(project, AGENT_A, learned.id, ScopeKind.SESSION, WriteContext())


def test_only_current_facts_can_be_published(runtime: Runtime, project: Project):
    old = remember(runtime, project, "lives_in", "Pune", scope=AGENT_A).facts[0]
    remember(runtime, project, "lives_in", "Chennai", scope=AGENT_A)
    with pytest.raises(ConflictError):
        WriteService(runtime).publish(project, AGENT_A, old.id, ScopeKind.USER, WriteContext())


def test_sdk_publish(client: TestClient, api_key: str):
    researcher = Memory(api_key=api_key, user="hareesh", agent="researcher", http_client=client)
    writer = Memory(api_key=api_key, user="hareesh", agent="writer", http_client=client)
    fact = researcher.remember_fact("Hareesh", "prefers_editor", entity="Neovim", cardinality="one").facts[0]
    assert writer.search("editor") == []
    researcher.publish(fact.id, to="user")
    assert [hit.fact.object.display for hit in writer.search("editor")] == ["Neovim"]
    with pytest.raises(AgentMemError) as failed:
        writer.publish(fact.id, to="user")
    assert failed.value.status_code == 404
