from __future__ import annotations

import pytest
from agentmem import AgentMemError, Memory
from agentmem_server.domain.errors import PolicyRejectedError
from agentmem_server.domain.inputs import EpisodeInput, FactInput
from agentmem_server.domain.policy import AdmissionPolicy
from agentmem_server.services.ingest import IngestService
from agentmem_server.services.policy import PolicyService
from agentmem_server.services.runtime import Runtime
from agentmem_server.services.writes import WriteService
from agentmem_server.store.log import WriteContext
from agentmem_server.store.scopes import Project
from fastapi.testclient import TestClient

from .helpers import USER, ScriptedExtractor, claim, current, displays, remember

TEXT = "I moved to Pune and I think I might like jazz."


def scripted(runtime: Runtime) -> tuple[Runtime, ScriptedExtractor]:
    extractor = ScriptedExtractor()
    extractor.script[TEXT] = [
        claim("Hareesh", "lives_in", "Pune", "Hareesh lives in Pune.", "I moved to Pune"),
        claim("Hareesh", "likes_genre", "jazz", "Hareesh likes jazz.", "might like jazz", confidence=0.55),
        claim("Hareesh", "mood", "curious", "Hareesh is curious.", "I think", origin="inferred"),
    ]
    clone = Runtime(
        db=runtime.db,
        settings=runtime.settings,
        embedder=runtime.embedder,
        extractor=extractor,
        counter=runtime.counter,
    )
    return clone, extractor


def ingest(runtime: Runtime, project: Project):
    episode = EpisodeInput.model_validate({"content": TEXT, "kind": "user_message", "extract": True})
    return IngestService(runtime).ingest(project, USER, episode, WriteContext())


def test_policy_versions_are_kept(runtime: Runtime, project: Project):
    service = PolicyService(runtime)
    assert service.current(project).version == 0
    first = service.save(project, AdmissionPolicy(blocked_predicates=["Mood"]), WriteContext(actor="admin"))
    second = service.save(project, AdmissionPolicy(min_confidence=0.7), WriteContext(actor="admin"))
    assert (first.version, second.version) == (1, 2)
    assert first.policy.blocked_predicates == ["mood"]
    assert [view.version for view in service.versions(project, 10)] == [2, 1]
    assert service.current(project).policy.min_confidence == 0.7


def test_policy_filters_extracted_claims(runtime: Runtime, project: Project):
    rt, _ = scripted(runtime)
    PolicyService(rt).save(
        project, AdmissionPolicy(min_confidence=0.6, store_inferred=False, allow_new_predicates=True), WriteContext()
    )
    result = ingest(rt, project)
    assert displays(current(rt, project, "lives_in")) == ["Pune"]
    assert current(rt, project, "likes_genre") == []
    assert current(rt, project, "mood") == []
    assert any("below the policy minimum 0.60" in line for line in result.skipped)
    assert any("inferred claims are not stored" in line for line in result.skipped)


def test_policy_can_forbid_new_predicates_from_extraction(runtime: Runtime, project: Project):
    rt, _ = scripted(runtime)
    remember(rt, project, "lives_in", "Delhi")
    PolicyService(rt).save(project, AdmissionPolicy(allow_new_predicates=False), WriteContext())
    result = ingest(rt, project)
    assert displays(current(rt, project, "lives_in")) == ["Delhi", "Pune"]
    assert current(rt, project, "likes_genre") == []
    assert sum("does not allow new predicates" in line for line in result.skipped) == 2


def test_policy_limits_claims_per_episode(runtime: Runtime, project: Project):
    rt, _ = scripted(runtime)
    PolicyService(rt).save(project, AdmissionPolicy(max_claims_per_episode=1), WriteContext())
    result = ingest(rt, project)
    assert len(result.changes) == 1
    assert sum("at most 1 claims" in line for line in result.skipped) == 2


def test_blocked_and_allowed_predicates_apply_to_direct_writes(runtime: Runtime, project: Project):
    PolicyService(runtime).save(
        project,
        AdmissionPolicy(allowed_predicates=["lives_in", "works_at"], blocked_predicates=["works_at"]),
        WriteContext(),
    )
    remember(runtime, project, "lives_in", "Pune")
    with pytest.raises(PolicyRejectedError, match="blocked"):
        remember(runtime, project, "works_at", "Acme")
    with pytest.raises(PolicyRejectedError, match="allowed list"):
        remember(runtime, project, "likes", "tea", cardinality="many")
    batch = WriteService(runtime).remember_many(
        project,
        USER,
        [
            FactInput.model_validate(
                {"subject": "Hareesh", "predicate": "works_at", "cardinality": "one", "object": {"entity": "Acme"}}
            ),
            FactInput.model_validate(
                {"subject": "Hareesh", "predicate": "lives_in", "cardinality": "one", "object": {"entity": "Goa"}}
            ),
        ],
        WriteContext(),
        atomic=False,
    )
    assert [item.ok for item in batch.items] == [False, True]
    assert batch.items[0].error_code == "policy_rejected"


def test_sdk_policy_round_trip(client: TestClient, api_key: str):
    memory = Memory(api_key=api_key, user="hareesh", http_client=client)
    assert memory.policy().version == 0
    saved = memory.set_policy(blocked_predicates=["secret_code"])
    assert saved.version == 1 and saved.policy["blocked_predicates"] == ["secret_code"]
    with pytest.raises(AgentMemError) as failed:
        memory.remember_fact("Hareesh", "secret_code", value="1234", cardinality="one")
    assert failed.value.code == "policy_rejected"
    bad = client.put("/v1/policy", json={"min_confidence": 3}, headers={"Authorization": f"Bearer {api_key}"})
    assert bad.status_code == 422
