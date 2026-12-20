from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
import pytest
from agentmem import Memory, RetryPolicy
from agentmem_server.services.runtime import Runtime
from fastapi.testclient import TestClient

from .helpers import ScriptedExtractor, claim

FACT = {
    "scope": {"user": "hareesh"},
    "fact": {
        "subject": "Hareesh",
        "predicate": "lives_in",
        "cardinality": "one",
        "object": {"entity": "Hyderabad"},
    },
}


def headers(key: str, token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Idempotency-Key": key}


def operation_count(client: TestClient, token: str) -> int:
    response = client.get("/v1/operations", params={"limit": 500}, headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    return len(response.json())


def reinforcements(client: TestClient, token: str) -> list[int]:
    response = client.get("/v1/facts", params={"user": "hareesh"}, headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    return [fact["reinforcement_count"] for fact in response.json() if fact["predicate"] == "lives_in"]


def test_retry_with_same_key_replays_the_first_result(client: TestClient, api_key: str):
    first = client.post("/v1/facts", json=FACT, headers=headers("k-1", api_key))
    assert first.status_code == 200, first.text
    assert "Idempotent-Replayed" not in first.headers
    operations = operation_count(client, api_key)
    second = client.post("/v1/facts", json=FACT, headers=headers("k-1", api_key))
    assert second.status_code == 200
    assert second.headers["Idempotent-Replayed"] == "true"
    assert second.json() == first.json()
    assert operation_count(client, api_key) == operations
    assert reinforcements(client, api_key) == [first.json()["facts"][0]["reinforcement_count"]]


def test_without_a_key_the_same_write_is_applied_again(client: TestClient, api_key: str):
    auth = {"Authorization": f"Bearer {api_key}"}
    first = client.post("/v1/facts", json=FACT, headers=auth).json()
    client.post("/v1/facts", json=FACT, headers=auth)
    assert reinforcements(client, api_key) == [first["facts"][0]["reinforcement_count"] + 1]


def test_same_key_with_a_different_request_is_rejected(client: TestClient, api_key: str):
    assert client.post("/v1/facts", json=FACT, headers=headers("k-2", api_key)).status_code == 200
    changed: dict[str, Any] = {
        "scope": FACT["scope"],
        "fact": {**FACT["fact"], "object": {"entity": "Chennai"}},
    }
    response = client.post("/v1/facts", json=changed, headers=headers("k-2", api_key))
    assert response.status_code == 422
    assert "different request" in response.json()["error"]["message"]
    other_path = client.post(
        "/v1/predicates", json={"name": "x", "cardinality": "one"}, headers=headers("k-2", api_key)
    )
    assert other_path.status_code == 422


def test_failed_requests_are_not_stored(client: TestClient, api_key: str):
    missing = "00000000-0000-0000-0000-000000000000"
    body = {"scope": {"user": "hareesh"}, "retraction": {"reason": "wrong"}}
    first = client.post(f"/v1/facts/{missing}/retract", json=body, headers=headers("k-3", api_key))
    assert first.status_code == 404
    second = client.post(f"/v1/facts/{missing}/retract", json=body, headers=headers("k-3", api_key))
    assert second.status_code == 404
    assert "Idempotent-Replayed" not in second.headers


def test_concurrent_requests_with_one_key_apply_once(client: TestClient, api_key: str):
    def send(_: int) -> httpx.Response:
        return client.post("/v1/facts", json=FACT, headers=headers("k-race", api_key))

    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(send, range(8)))
    assert [response.status_code for response in responses] == [200] * 8
    bodies = {response.text for response in responses}
    assert len(bodies) == 1
    assert reinforcements(client, api_key) == [responses[0].json()["facts"][0]["reinforcement_count"]]
    replayed = [response for response in responses if response.headers.get("Idempotent-Replayed") == "true"]
    assert len(replayed) >= 1


def test_ingest_replay_does_not_call_the_model_again(
    client: TestClient,
    api_key: str,
    extractor: ScriptedExtractor,
):
    text = "I moved to Pune last month."
    extractor.script[text] = [claim("Hareesh", "lives_in", "Pune", "Hareesh lives in Pune.", text)]
    body = {"scope": {"user": "hareesh"}, "episode": {"content": text, "kind": "user_message", "extract": True}}
    first = client.post("/v1/episodes", json=body, headers=headers("k-ingest", api_key))
    assert first.status_code == 200
    second = client.post("/v1/episodes", json=body, headers=headers("k-ingest", api_key))
    assert second.json() == first.json()
    assert len(extractor.requests) == 1


def test_expired_keys_are_purged_and_can_be_reused(client: TestClient, api_key: str, runtime: Runtime):
    assert client.post("/v1/facts", json=FACT, headers=headers("k-old", api_key)).status_code == 200
    with runtime.db.transaction(system=True) as conn:
        conn.execute("UPDATE idempotency_keys SET created_at = now() - interval '48 hours' WHERE key = %s", ("k-old",))
    purge = client.post("/v1/maintenance/expire", headers={"Authorization": f"Bearer {api_key}"})
    assert purge.json()["purged_idempotency_keys"] == 1
    changed = {"scope": FACT["scope"], "fact": {**FACT["fact"], "object": {"entity": "Chennai"}}}
    reused = client.post("/v1/facts", json=changed, headers=headers("k-old", api_key))
    assert reused.status_code == 200
    assert "Idempotent-Replayed" not in reused.headers


def test_stale_key_is_replaced_even_without_maintenance(client: TestClient, api_key: str, runtime: Runtime):
    assert client.post("/v1/facts", json=FACT, headers=headers("k-stale", api_key)).status_code == 200
    with runtime.db.transaction(system=True) as conn:
        conn.execute(
            "UPDATE idempotency_keys SET created_at = now() - interval '48 hours' WHERE key = %s", ("k-stale",)
        )
    changed = {"scope": FACT["scope"], "fact": {**FACT["fact"], "object": {"entity": "Chennai"}}}
    assert client.post("/v1/facts", json=changed, headers=headers("k-stale", api_key)).status_code == 200


class LostResponse(httpx.BaseTransport):
    def __init__(self, inner: httpx.BaseTransport, *, lose: int, status: int | None = None) -> None:
        self.inner = inner
        self.lose = lose
        self.status = status
        self.keys: list[str] = []

    def forward(self, request: httpx.Request) -> httpx.Response:
        response = self.inner.handle_request(request)
        return httpx.Response(response.status_code, headers=response.headers, content=response.read())

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return self.forward(request)
        self.keys.append(request.headers.get("Idempotency-Key", ""))
        if self.lose > 0:
            self.lose -= 1
            if self.status is not None:
                return httpx.Response(self.status, json={"error": {"code": "gateway", "message": "upstream"}})
            self.forward(request)
            raise httpx.ReadTimeout("response lost after the server applied the write", request=request)
        return self.forward(request)


def sdk_over(client: TestClient, transport: LostResponse, token: str) -> Memory:
    http = httpx.Client(transport=transport, base_url=str(client.base_url))
    return Memory(api_key=token, user="hareesh", retry=RetryPolicy(attempts=3, backoff_seconds=0), http_client=http)


def test_sdk_retries_a_lost_response_without_applying_twice(client: TestClient, api_key: str):
    transport = LostResponse(client._transport, lose=1)
    memory = sdk_over(client, transport, api_key)
    result = memory.remember_fact("Hareesh", "lives_in", entity="Hyderabad", cardinality="one")
    assert [fact.object.display for fact in result.facts] == ["Hyderabad"]
    assert len(transport.keys) == 2
    assert transport.keys[0] == transport.keys[1]
    assert transport.keys[0].startswith("sdk-")
    assert reinforcements(client, api_key) == [result.facts[0].reinforcement_count]


def test_sdk_retries_gateway_errors_then_gives_up(client: TestClient, api_key: str):
    transport = LostResponse(client._transport, lose=1, status=502)
    memory = sdk_over(client, transport, api_key)
    result = memory.remember_fact("Hareesh", "lives_in", entity="Hyderabad", cardinality="one")
    assert reinforcements(client, api_key) == [result.facts[0].reinforcement_count]

    failing = LostResponse(client._transport, lose=5, status=502)
    with pytest.raises(Exception, match="upstream"):
        sdk_over(client, failing, api_key).remember_fact(
            "Hareesh", "works_at", entity="Express Analytics", cardinality="one"
        )
    assert len(failing.keys) == 3


def test_each_sdk_call_gets_its_own_key(client: TestClient, api_key: str):
    transport = LostResponse(client._transport, lose=0)
    memory = sdk_over(client, transport, api_key)
    first = memory.remember_fact("Hareesh", "lives_in", entity="Hyderabad", cardinality="one")
    second = memory.remember_fact("Hareesh", "lives_in", entity="Hyderabad", cardinality="one")
    assert len(set(transport.keys)) == 2
    assert second.facts[0].reinforcement_count == first.facts[0].reinforcement_count + 1
