from __future__ import annotations

import pytest
from agentmem import AgentMemError, Memory
from fastapi.testclient import TestClient


def memory_for(client: TestClient, api_key: str) -> Memory:
    return Memory(api_key=api_key, user="hareesh", http_client=client)


def headers(api_key: str, run: str | None, parent: str | None) -> dict[str, str]:
    values = {"Authorization": f"Bearer {api_key}"}
    if run is not None:
        values["X-Agentmem-Run"] = run
    if parent is not None:
        values["X-Agentmem-Parent-Run"] = parent
    return values


FACT = {"scope": {"user": "hareesh"}, "fact": {"subject": "Hareesh", "predicate": "x", "cardinality": "many"}}


def body(value: str) -> dict[str, object]:
    return {**FACT, "fact": {**FACT["fact"], "object": {"value": value}}}


def test_child_runs_are_linked_to_their_parent(client: TestClient, api_key: str):
    memory = memory_for(client, api_key)
    with memory.run("planner") as run:
        run.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
        worker = run.child("worker-1")
        worker.search("Pune")
        worker.remember_fact("Hareesh", "works_at", entity="Acme", cardinality="one")
    summaries = {summary.run_id: summary for summary in memory.runs()}
    assert summaries["worker-1"].parent_run_id == "planner"
    assert summaries["planner"].children == 1
    assert summaries["worker-1"].reads == 1
    assert [summary.run_id for summary in memory.runs(parent_run_id="planner")] == ["worker-1"]


def test_a_run_keeps_its_first_parent(client: TestClient, api_key: str):
    assert client.post("/v1/facts", json=body("a"), headers=headers(api_key, "c", "p1")).status_code == 200
    assert client.post("/v1/facts", json=body("b"), headers=headers(api_key, "c", None)).status_code == 200
    moved = client.post("/v1/facts", json=body("c"), headers=headers(api_key, "c", "p2"))
    assert moved.status_code == 409
    assert "already belongs" in moved.json()["error"]["message"]


def test_parent_links_cannot_form_a_loop(client: TestClient, api_key: str):
    assert client.post("/v1/facts", json=body("a"), headers=headers(api_key, "b", "a")).status_code == 200
    loop = client.post("/v1/facts", json=body("b"), headers=headers(api_key, "a", "b"))
    assert loop.status_code == 409
    assert "loop" in loop.json()["error"]["message"]


@pytest.mark.parametrize(("run", "parent"), [("same", "same"), (None, "orphan")])
def test_invalid_parent_headers_are_rejected(client: TestClient, api_key: str, run: str | None, parent: str):
    response = client.post("/v1/facts", json=body("z"), headers=headers(api_key, run, parent))
    assert response.status_code == 422


def test_sdk_surfaces_parent_conflicts(client: TestClient, api_key: str):
    memory = memory_for(client, api_key)
    with memory.run("solo", parent_run_id="one") as run:
        run.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
    with memory.run("solo", parent_run_id="two") as run, pytest.raises(AgentMemError) as failed:
        run.remember_fact("Hareesh", "lives_in", entity="Goa", cardinality="one")
    assert failed.value.status_code == 409
