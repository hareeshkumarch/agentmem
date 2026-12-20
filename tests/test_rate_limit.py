from __future__ import annotations

import threading
import uuid
from collections.abc import Iterator

import httpx
import pytest
from agentmem import Memory, RetryPolicy
from agentmem_server.api.app import create_app
from agentmem_server.config import RateLimitSettings
from agentmem_server.db.pool import Database
from agentmem_server.embeddings.factory import build_embedder
from agentmem_server.retrieval.tokens import build_counter
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.keys import issue_key
from agentmem_server.store.rate_limits import Bucket, take
from agentmem_server.store.scopes import ensure_project
from fastapi.testclient import TestClient

from .conftest import make_settings


@pytest.fixture
def limited(database_url: str) -> Iterator[TestClient]:
    settings = make_settings(database_url, rate_limit=RateLimitSettings(requests_per_minute=60, burst=3))
    runtime = Runtime(
        db=Database(settings),
        settings=settings,
        embedder=build_embedder(settings.embedding),
        extractor=None,
        counter=build_counter(settings.retrieval.token_counter),
    )
    with TestClient(create_app(runtime)) as test_client:
        yield test_client


def new_key(runtime: Runtime) -> tuple[uuid.UUID, str]:
    with runtime.db.transaction(system=True) as conn:
        project = ensure_project(conn, "limits-" + uuid.uuid4().hex)
        return project.id, issue_key(conn, project.id, "test")


def test_requests_beyond_the_burst_get_429_with_retry_after(limited: TestClient, runtime: Runtime):
    project_id, key = new_key(runtime)
    _, other = new_key(runtime)
    headers = {"Authorization": f"Bearer {key}"}
    statuses = [limited.get("/v1/scopes", headers=headers).status_code for _ in range(4)]
    assert statuses == [200, 200, 200, 429]
    refused = limited.get("/v1/scopes", headers=headers)
    assert refused.json()["error"]["code"] == "rate_limited"
    assert 1 <= int(refused.headers["Retry-After"]) <= 1
    assert limited.get("/v1/scopes", headers={"Authorization": f"Bearer {other}"}).status_code == 200
    with runtime.db.transaction(system=True) as conn:
        conn.execute(
            "UPDATE rate_buckets SET updated_at = updated_at - interval '2 seconds' WHERE project_id = %s",
            (project_id,),
        )
    assert limited.get("/v1/scopes", headers=headers).status_code == 200
    assert limited.get("/health").status_code == 200


def test_unknown_keys_are_refused_before_any_bucket_is_used(limited: TestClient, runtime: Runtime):
    response = limited.get("/v1/scopes", headers={"Authorization": "Bearer am_not_a_key"})
    assert response.status_code == 401


def test_concurrent_takes_never_exceed_the_burst(runtime: Runtime):
    project_id, _ = new_key(runtime)
    bucket = Bucket(per_second=0.001, burst=5)
    allowed: list[bool] = []
    lock = threading.Lock()
    start = threading.Barrier(20)

    def worker() -> None:
        start.wait()
        with runtime.db.transaction(system=True) as conn:
            result = take(conn, project_id, bucket) is None
        with lock:
            allowed.append(result)

    threads = [threading.Thread(target=worker) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert allowed.count(True) == 5
    assert allowed.count(False) == 15


def test_refused_take_reports_how_long_to_wait(runtime: Runtime):
    project_id, _ = new_key(runtime)
    bucket = Bucket(per_second=0.5, burst=1)
    with runtime.db.transaction(system=True) as conn:
        assert take(conn, project_id, bucket) is None
        wait = take(conn, project_id, bucket)
    assert wait is not None
    assert 1.9 <= wait <= 2.0


def test_limits_are_off_by_default(client: TestClient, api_key: str):
    headers = {"Authorization": f"Bearer {api_key}"}
    assert all(client.get("/v1/scopes", headers=headers).status_code == 200 for _ in range(10))


class Throttled(httpx.BaseTransport):
    def __init__(self, refusals: int, retry_after: str) -> None:
        self.refusals = refusals
        self.retry_after = retry_after
        self.calls = 0

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        if self.calls <= self.refusals:
            return httpx.Response(
                429,
                headers={"Retry-After": self.retry_after},
                json={"error": {"code": "rate_limited", "message": "slow down"}},
            )
        return httpx.Response(200, json=[])


def test_sdk_waits_as_asked_and_retries_after_429(monkeypatch: pytest.MonkeyPatch):
    waits: list[float] = []
    monkeypatch.setattr("agentmem.client.time.sleep", waits.append)
    transport = Throttled(refusals=2, retry_after="3")
    memory = Memory(
        api_key="am_x",
        retry=RetryPolicy(attempts=3, backoff_seconds=0.1, max_wait_seconds=10),
        http_client=httpx.Client(transport=transport, base_url="http://agentmem.test"),
    )
    assert memory.runs() == []
    assert transport.calls == 3
    assert waits == [3.0, 3.0]


def test_sdk_caps_the_wait_and_gives_up_after_its_attempts(monkeypatch: pytest.MonkeyPatch):
    waits: list[float] = []
    monkeypatch.setattr("agentmem.client.time.sleep", waits.append)
    transport = Throttled(refusals=5, retry_after="120")
    memory = Memory(
        api_key="am_x",
        retry=RetryPolicy(attempts=2, backoff_seconds=0.1, max_wait_seconds=5),
        http_client=httpx.Client(transport=transport, base_url="http://agentmem.test"),
    )
    with pytest.raises(Exception) as caught:
        memory.runs()
    assert getattr(caught.value, "status_code", None) == 429
    assert waits == [5.0]
