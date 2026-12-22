from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from agentmem import Memory
from fastapi.testclient import TestClient

SCOPE = {"user": "hareesh", "agent": "support-bot"}


class Api:
    def __init__(self, client: TestClient, key: str) -> None:
        self.client = client
        self.headers = {"Authorization": f"Bearer {key}"}

    def get(self, path: str, **params: Any) -> Any:
        response = self.client.get(path, headers=self.headers, params=params)
        assert response.status_code == 200, response.text
        return response.json()

    def status(self, method: str, path: str, **kwargs: Any) -> int:
        return self.client.request(method, path, headers=self.headers, **kwargs).status_code


@pytest.fixture
def api(client: TestClient, api_key: str) -> Api:
    return Api(client, api_key)


def _seed(memory: Memory) -> str:
    memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
    moved = memory.remember_fact("Hareesh", "lives_in", entity="Hyderabad", cardinality="one")
    return str(next(fact.id for fact in moved.facts if fact.object.display == "Hyderabad"))


def test_version_and_project_describe_the_server(api: Api):
    assert api.get("/v1/version")["memory_version"]
    project = api.get("/v1/project")
    assert project["embedding_model"].startswith("hashing:") and project["token_counter"]


def test_scopes_list_the_path_written_to(api: Api, memory: Memory):
    _seed(memory)
    paths = [scope["path"] for scope in api.get("/v1/scopes")]
    assert ["user=hareesh", "agent=support-bot"] in paths


def test_fact_detail_matches_the_listing(api: Api, memory: Memory):
    fact_id = _seed(memory)
    detail = api.get(f"/v1/facts/{fact_id}", **SCOPE)
    listed = [fact for fact in api.get("/v1/facts", **SCOPE) if fact["id"] == fact_id]
    assert listed == [detail]


def test_an_unknown_fact_is_not_found(api: Api, memory: Memory):
    _seed(memory)
    assert api.status("GET", f"/v1/facts/{uuid4()}", params=SCOPE) == 404


def test_a_malformed_fact_id_is_refused(api: Api):
    assert api.status("GET", "/v1/facts/not-a-uuid", params=SCOPE) == 422


def test_provenance_names_the_operation_that_made_the_fact(api: Api, memory: Memory):
    fact_id = _seed(memory)
    provenance = api.get(f"/v1/facts/{fact_id}/provenance", **SCOPE)
    assert provenance["fact"]["id"] == fact_id
    assert "supersede" in {operation["kind"] for operation in provenance["operations"]}


def test_history_lists_every_version_of_a_lineage(api: Api, memory: Memory):
    written = memory.remember_fact("Hareesh", "age", value=27, cardinality="one")
    memory.correct(written.facts[0].id, value=28)
    history = api.get(f"/v1/facts/{written.facts[0].id}/history", **SCOPE)
    assert len(history["versions"]) >= 2
    assert {operation["kind"] for operation in history["operations"]} >= {"add", "correct"}


def test_operations_filter_by_kind(api: Api, memory: Memory):
    _seed(memory)
    kinds = {operation["kind"] for operation in api.get("/v1/operations", kind="supersede")}
    assert kinds == {"supersede"}


def test_operations_filter_by_rule_prefix(api: Api, memory: Memory):
    _seed(memory)
    rules = [operation["rule"] for operation in api.get("/v1/operations", rule="supersede")]
    assert rules and all(rule.startswith("supersede") for rule in rules)


def test_operations_filter_by_fact(api: Api, memory: Memory):
    fact_id = _seed(memory)
    operations = api.get("/v1/operations", fact_id=fact_id)
    assert operations and {operation["kind"] for operation in operations} <= {"supersede", "add"}


def test_operations_page_backwards_with_before_seq(api: Api, memory: Memory):
    for city in ("Pune", "Delhi", "Goa", "Agra"):
        memory.remember_fact("Hareesh", "visited", entity=city, cardinality="many")
    first = api.get("/v1/operations", limit=2)
    second = api.get("/v1/operations", limit=2, before_seq=first[-1]["seq"])
    assert len(first) == 2 and second
    assert max(operation["seq"] for operation in second) < min(operation["seq"] for operation in first)


@pytest.mark.parametrize("path", ["/v1/facts", "/v1/entities", "/v1/operations", "/v1/episodes"])
def test_listing_limits_out_of_range_are_refused(api: Api, path: str):
    assert api.status("GET", path, params={**SCOPE, "limit": 0}) == 422
    assert api.status("GET", path, params={**SCOPE, "limit": 100_000}) == 422


def test_changes_feed_resumes_from_its_cursor(api: Api, memory: Memory):
    memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
    first = api.get("/v1/changes", **SCOPE)
    assert first["changes"] and first["more"] is False
    memory.remember_fact("Hareesh", "works_at", entity="Acme", cardinality="one")
    later = api.get("/v1/changes", since=first["cursor"], **SCOPE)
    assert "add" in [change["kind"] for change in later["changes"]]
    assert all(change["seq"] > max(item["seq"] for item in first["changes"]) for change in later["changes"])


def test_changes_feed_rejects_a_bad_cursor(api: Api):
    assert api.status("GET", "/v1/changes", params={"since": "not-a-cursor"}) == 422


def test_runs_and_steps_describe_what_an_agent_did(api: Api, memory: Memory):
    with memory.run("inspect-run") as run:
        run.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
        run.search("Where does Hareesh live?")
    summary = next(item for item in api.get("/v1/runs") if item["run_id"] == "inspect-run")
    assert summary["max_step"] == 2 and summary["reads"] == 1
    step = api.get("/v1/runs/inspect-run/steps/1")
    assert [fact["object"]["display"] for fact in step["added"]] == ["Pune"]


def test_an_unknown_run_step_is_not_found(api: Api):
    assert api.status("GET", "/v1/runs/no-such-run/steps/1") == 404


def test_predicates_can_be_registered_and_described(api: Api):
    created = api.client.post(
        "/v1/predicates", headers=api.headers, json={"name": "Home City", "cardinality": "one"}
    ).json()
    assert created["name"] == "home_city"
    patched = api.client.patch(
        "/v1/predicates/home_city", headers=api.headers, json={"description": "where the person lives"}
    ).json()
    assert patched["description"] == "where the person lives"
    assert "home_city" in {item["name"] for item in api.get("/v1/predicates")}


def test_patching_an_unknown_predicate_is_not_found(api: Api):
    assert api.status("PATCH", "/v1/predicates/nothing_here", json={"description": "x"}) == 404


def test_policy_saves_new_versions_and_keeps_old_ones(api: Api):
    base = api.get("/v1/policy")["version"]
    saved = api.client.put("/v1/policy", headers=api.headers, json={"min_confidence": 0.5}).json()
    assert saved["version"] == base + 1 and saved["policy"]["min_confidence"] == 0.5
    versions = [item["version"] for item in api.get("/v1/policy/versions")]
    assert base + 1 in versions


def test_a_policy_with_a_confidence_above_one_is_refused(api: Api):
    assert api.status("PUT", "/v1/policy", json={"min_confidence": 1.5}) == 422


def test_policy_blocks_a_predicate_for_new_writes(api: Api, memory: Memory):
    api.client.put("/v1/policy", headers=api.headers, json={"blocked_predicates": ["Phone"]})
    response = api.client.post(
        "/v1/facts",
        headers=api.headers,
        json={
            "scope": SCOPE,
            "fact": {"subject": "Hareesh", "predicate": "phone", "cardinality": "one", "object": {"value": "1"}},
        },
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "policy_rejected"


def test_entity_timeline_keeps_superseded_periods(api: Api, memory: Memory):
    _seed(memory)
    hareesh = next(entity["id"] for entity in api.get("/v1/entities", q="Hareesh", **SCOPE))
    timeline = api.get(f"/v1/entities/{hareesh}/timeline", **SCOPE)
    believed = [fact for fact in timeline["facts"] if fact["superseded_at"] is None]
    assert sorted(fact["object"]["display"] for fact in believed) == ["Hyderabad", "Pune"]
    assert len(timeline["facts"]) > len(believed)


def test_entity_search_finds_by_alias(api: Api, memory: Memory):
    memory.remember_fact("Priya", "lives_in", entity="Chennai", cardinality="one")
    priya = next(entity["id"] for entity in api.get("/v1/entities", q="Priya", **SCOPE))
    memory.add_alias(priya, "Pri")
    assert [entity["id"] for entity in api.get("/v1/entities", q="Pri", **SCOPE)] == [priya]
