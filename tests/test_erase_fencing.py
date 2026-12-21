from __future__ import annotations

import pytest
from agentmem_server.domain.enums import EraseTargetKind
from agentmem_server.domain.erasure import EraseRequest
from agentmem_server.domain.errors import ErasedContentError
from agentmem_server.domain.inputs import EpisodeInput
from agentmem_server.domain.models import ScopeRef, TimeFilter
from agentmem_server.services.erase import EraseService
from agentmem_server.services.ingest import IngestService
from agentmem_server.store.log import WriteContext

from .helpers import USER, current, displays, remember


def _erase_fact(runtime, project, fact_id):
    return EraseService(runtime).erase(
        project, USER, EraseRequest(target=EraseTargetKind.FACT, fact_id=fact_id), WriteContext()
    )


def test_erased_fact_cannot_be_written_again(runtime, project):
    first = remember(runtime, project, "home_address", value="12 Baker Street")
    fact_id = first.changes[0].result_fact_id
    assert _erase_fact(runtime, project, fact_id).verified
    with pytest.raises(ErasedContentError):
        remember(runtime, project, "home_address", value="12 baker street")
    assert current(runtime, project, "home_address", TimeFilter(include_history=True)) == []


def test_override_restores_and_is_logged(runtime, project):
    first = remember(runtime, project, "home_address", value="12 Baker Street")
    _erase_fact(runtime, project, first.changes[0].result_fact_id)
    remember(runtime, project, "home_address", value="12 Baker Street", allow_erased=True)
    assert displays(current(runtime, project, "home_address")) == ["12 Baker Street"]
    with runtime.db.connection(project.id) as conn:
        row = conn.execute(
            "SELECT count(*) AS n FROM operations WHERE project_id = %s AND kind = 'erase_override'", (project.id,)
        ).fetchone()
        conn.rollback()
    assert row == {"n": 1}


def test_other_facts_are_not_fenced(runtime, project):
    first = remember(runtime, project, "home_address", value="12 Baker Street")
    _erase_fact(runtime, project, first.changes[0].result_fact_id)
    remember(runtime, project, "home_address", value="221B Baker Street")
    assert displays(current(runtime, project, "home_address")) == ["221B Baker Street"]


def test_replayed_episode_is_refused(runtime, project):
    ingest = IngestService(runtime)
    text = "My passport number is in the blue folder."
    stored = ingest.ingest(
        project, USER, EpisodeInput(kind="user_message", content=text, extract=False), WriteContext()
    )
    EraseService(runtime).erase(
        project, USER, EraseRequest(target=EraseTargetKind.EPISODE, episode_id=stored.episode_id), WriteContext()
    )
    child = ScopeRef(user="hareesh", agent="bot")
    with pytest.raises(ErasedContentError):
        ingest.ingest(project, child, EpisodeInput(kind="user_message", content=text, extract=False), WriteContext())
    with pytest.raises(ErasedContentError):
        ingest.ingest(
            project,
            USER,
            EpisodeInput(kind="user_message", content=f"  {text.upper()} ", extract=False),
            WriteContext(),
        )
    other_user = ScopeRef(user="someone-else")
    ingest.ingest(project, other_user, EpisodeInput(kind="user_message", content=text, extract=False), WriteContext())


def test_erased_entity_is_fenced_in_claims(runtime, project):
    remember(runtime, project, "sister", "Priya", cardinality="many")
    priya = current(runtime, project, "sister")[0].object.entity
    EraseService(runtime).erase(
        project, USER, EraseRequest(target=EraseTargetKind.ENTITY, entity_id=priya.id), WriteContext()
    )
    with pytest.raises(ErasedContentError):
        remember(runtime, project, "lives_in", "Chennai", subject="Priya")
    with pytest.raises(ErasedContentError):
        remember(runtime, project, "friend", "priya", cardinality="many")
