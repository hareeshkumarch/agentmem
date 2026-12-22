from __future__ import annotations

import io
import json
import threading
import uuid
from typing import Any

import pytest
from agentmem_server import cli
from agentmem_server.api.idempotency import IN_FLIGHT
from agentmem_server.config import EmbeddingSettings, JobSettings, RetrievalSettings, Settings, unknown_environment
from agentmem_server.domain.errors import ProviderError
from agentmem_server.domain.jobs import JobStatus
from agentmem_server.services.jobs import JobService, JobWorker
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.changes import Cursor
from fastapi.testclient import TestClient
from pydantic import ValidationError

from .helpers import ScriptedExtractor, claim
from .test_jobs import TEXT, FlakyExtractor, drain, status_of, submit, with_extractor

FACT = {
    "scope": {"user": "hareesh"},
    "fact": {"subject": "Hareesh", "predicate": "lives_in", "object": {"entity": "Pune"}, "cardinality": "one"},
}
SEARCH = {"scope": {"user": "hareesh"}, "query": "where does Hareesh live"}


def _auth(api_key: str, **extra: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}", **extra}


def _error(response: Any) -> tuple[int, str]:
    return response.status_code, response.json()["error"]["code"]


@pytest.mark.parametrize("step", ["2147483648", "99999999999999999999", "-1", "abc", "1_0", "0x10", "1e3", "", " "])
@pytest.mark.parametrize(("path", "body"), [("/v1/facts", FACT), ("/v1/search", SEARCH)])
def test_bad_step_headers_are_refused_before_any_work(client: TestClient, api_key: str, step, path, body):
    headers = _auth(api_key, **{"X-Agentmem-Run": "r", "X-Agentmem-Step": step})
    assert _error(client.post(path, json=body, headers=headers)) == (422, "validation_failed")


@pytest.mark.parametrize("step", ["0", "7", " 7 ", "2147483647"])
def test_good_step_headers_are_accepted(client: TestClient, api_key: str, step):
    headers = _auth(api_key, **{"X-Agentmem-Run": "r-ok", "X-Agentmem-Step": step})
    assert client.post("/v1/facts", json=FACT, headers=headers).status_code == 200


@pytest.mark.parametrize("header", ["X-Agentmem-Run", "X-Agentmem-Actor", "X-Agentmem-Parent-Run"])
def test_header_text_longer_than_its_limit_is_refused(client: TestClient, api_key: str, header):
    headers = _auth(api_key, **{"X-Agentmem-Run": "child", header: "r" * 201})
    assert _error(client.post("/v1/facts", json=FACT, headers=headers)) == (422, "validation_failed")


def test_header_text_at_its_limit_is_accepted(client: TestClient, api_key: str):
    headers = _auth(api_key, **{"X-Agentmem-Run": "r" * 200, "X-Agentmem-Actor": "a" * 200})
    assert client.post("/v1/facts", json=FACT, headers=headers).status_code == 200


@pytest.mark.parametrize("path", ["/v1/facts", "/v1/episodes/async"])
def test_a_parent_run_without_a_run_is_refused_on_every_write(client: TestClient, api_key: str, path):
    body = FACT if path == "/v1/facts" else {"scope": {"user": "h"}, "episode": {"content": "x", "extract": False}}
    headers = _auth(api_key, **{"X-Agentmem-Parent-Run": "parent"})
    assert _error(client.post(path, json=body, headers=headers)) == (422, "validation_failed")


def test_a_run_cannot_be_its_own_parent_even_in_the_background(client: TestClient, api_key: str):
    body = {"scope": {"user": "h"}, "episode": {"content": "x", "extract": False}}
    headers = _auth(api_key, **{"X-Agentmem-Run": "same", "X-Agentmem-Parent-Run": "same"})
    assert _error(client.post("/v1/episodes/async", json=body, headers=headers)) == (422, "validation_failed")


@pytest.mark.parametrize("path", ["/v1/jobs", "/v1/episodes", "/v1/facts", "/v1/entities"])
@pytest.mark.parametrize("offset", [2**31, 2**63, 10**19])
def test_huge_offsets_are_refused(client: TestClient, api_key: str, path, offset):
    assert _error(client.get(path, params={"offset": offset}, headers=_auth(api_key))) == (422, "validation_failed")


@pytest.mark.parametrize("path", ["/v1/jobs", "/v1/episodes", "/v1/facts", "/v1/entities"])
def test_the_largest_offset_answers_with_an_empty_page(client: TestClient, api_key: str, path):
    response = client.get(path, params={"offset": 2**31 - 1}, headers=_auth(api_key))
    assert response.status_code == 200 and response.json() == []


@pytest.mark.parametrize(
    "since", ["²-1", "1-²", "99999999999999999999999-0", "1-99999999999999999999", "-1-0", "1-", "x"]
)
def test_bad_change_cursors_are_refused(client: TestClient, api_key: str, since):
    response = client.get("/v1/changes", params={"since": since, "user": "hareesh"}, headers=_auth(api_key))
    assert _error(response) == (422, "validation_failed")


def test_a_change_cursor_round_trips():
    cursor = Cursor(123, 45)
    assert Cursor.decode(cursor.encode()) == cursor
    assert Cursor.decode(f" {cursor.encode()} ") == cursor


@pytest.mark.parametrize(
    "moment", ["0001-01-01T00:00:00+05:00", "9999-12-31T23:59:59-14:00", "0001-01-01T00:00:00+14:00"]
)
def test_times_outside_the_date_range_are_refused(client: TestClient, api_key: str, moment):
    listed = client.get("/v1/facts", params={"as_of": moment}, headers=_auth(api_key))
    assert _error(listed) == (422, "validation_failed")
    searched = client.post("/v1/search", json={**SEARCH, "time": {"as_of": moment}}, headers=_auth(api_key))
    assert _error(searched) == (422, "validation_failed")
    fact = {**FACT, "fact": {**FACT["fact"], "valid_from": moment}}
    assert _error(client.post("/v1/facts", json=fact, headers=_auth(api_key))) == (422, "validation_failed")


def test_far_dates_inside_the_range_still_work(client: TestClient, api_key: str):
    fact = {**FACT, "fact": {**FACT["fact"], "valid_from": "0001-01-02T00:00:00+00:00"}}
    assert client.post("/v1/facts", json=fact, headers=_auth(api_key)).status_code == 200
    listed = client.get("/v1/facts", params={"as_of": "9999-12-30T00:00:00+00:00"}, headers=_auth(api_key))
    assert listed.status_code == 200


def test_a_lone_surrogate_with_an_idempotency_key_is_a_validation_error(client: TestClient, api_key: str):
    raw = json.dumps({**FACT, "fact": {**FACT["fact"], "subject": "a\ud800"}})
    headers = _auth(api_key, **{"Idempotency-Key": "lone", "Content-Type": "application/json"})
    response = client.post("/v1/facts", content=raw.encode("utf-8", "surrogatepass"), headers=headers)
    assert response.status_code in {400, 422}


@pytest.mark.parametrize("run_id", ["a%00b", "x" * 201])
def test_bad_run_ids_in_paths_are_refused(client: TestClient, api_key: str, run_id):
    response = client.get(f"/v1/runs/{run_id}/steps/1", headers=_auth(api_key))
    assert _error(response) == (422, "validation_failed")


def test_a_huge_step_in_a_path_is_refused(client: TestClient, api_key: str):
    response = client.get("/v1/runs/r/steps/99999999999", headers=_auth(api_key))
    assert _error(response) == (422, "validation_failed")


def test_the_job_key_prefix_is_reserved(client: TestClient, api_key: str):
    headers = _auth(api_key, **{"Idempotency-Key": f"agentmem-job:{uuid.uuid4()}"})
    assert _error(client.post("/v1/facts", json=FACT, headers=headers)) == (422, "validation_failed")


def test_an_ordinary_key_with_a_similar_name_is_fine(client: TestClient, api_key: str):
    headers = _auth(api_key, **{"Idempotency-Key": "my-agentmem-job:1"})
    assert client.post("/v1/facts", json=FACT, headers=headers).status_code == 200


def test_parallel_requests_with_one_key_apply_once(client: TestClient, api_key: str):
    headers = _auth(api_key, **{"Idempotency-Key": "parallel-" + uuid.uuid4().hex})
    body = {**FACT, "fact": {**FACT["fact"], "subject": "Parallel" + uuid.uuid4().hex[:6]}}
    results: list[Any] = []

    def call() -> None:
        results.append(client.post("/v1/facts", json=body, headers=headers))

    threads = [threading.Thread(target=call) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert {response.status_code for response in results} == {200}
    assert len({response.json()["facts"][0]["id"] for response in results}) == 1
    assert sum(response.headers.get("Idempotent-Replayed") == "true" for response in results) == 5
    assert len(IN_FLIGHT) == 0


@pytest.mark.parametrize("retryable", [True, False])
def test_a_provider_error_says_whether_retrying_can_help(client: TestClient, api_key: str, extractor, retryable):
    def decline(request: object) -> list[object]:
        raise ProviderError("model declined", retryable=retryable)

    extractor.extract = decline
    body = {"scope": {"user": "h"}, "episode": {"content": "decline me", "kind": "user_message"}}
    response = client.post("/v1/episodes", json=body, headers=_auth(api_key))
    assert response.status_code == 502
    assert response.json()["error"]["retryable"] is retryable


def test_errors_without_a_provider_carry_no_retry_flag(client: TestClient, api_key: str):
    response = client.get(f"/v1/facts/{uuid.uuid4()}", headers=_auth(api_key))
    assert response.status_code == 404
    assert "retryable" not in response.json()["error"]


def test_cancelling_a_finished_job_is_a_conflict(runtime: Runtime, project):
    rt = with_extractor(runtime, ScriptedExtractor())
    job_id = submit(rt, project)
    drain(JobWorker(rt, "w1"))
    from agentmem_server.domain.errors import ConflictError

    with pytest.raises(ConflictError):
        JobService(rt).cancel(project, job_id)
    assert status_of(rt, project, job_id).cancel_requested is False


def test_a_retried_job_starts_with_a_clean_error(runtime: Runtime, project):
    rt = with_extractor(runtime, FlakyExtractor([ProviderError("down")] * 2), max_attempts=1)
    job_id = submit(rt, project)
    drain(JobWorker(rt, "w1"))
    dead = status_of(rt, project, job_id)
    assert dead.status is JobStatus.DEAD and dead.error
    again = JobService(rt).retry(project, job_id)
    assert again.error is None and again.error_code is None and again.result is None


def test_cancelling_a_running_job_is_still_allowed(runtime: Runtime, project):
    rt = with_extractor(runtime, ScriptedExtractor())
    job_id = submit(rt, project)
    with rt.db.transaction(system=True) as conn:
        conn.execute("UPDATE jobs SET status = 'running', worker = 'w9' WHERE id = %s", (job_id,))
    assert JobService(rt).cancel(project, job_id).cancel_requested is True


def test_an_unexpected_job_error_keeps_only_its_first_line(runtime: Runtime, project):
    class Broken(ScriptedExtractor):
        def extract(self, request):  # type: ignore[no-untyped-def]
            raise RuntimeError("first line\nDETAIL: secret row values")

    rt = with_extractor(runtime, Broken(), max_attempts=1)
    job_id = submit(rt, project)
    drain(JobWorker(rt, "w1"))
    view = status_of(rt, project, job_id)
    assert view.error == "RuntimeError: first line"


def test_settings_refuse_a_minimum_pool_above_the_maximum():
    with pytest.raises(ValidationError):
        Settings(pool_min_size=5, pool_max_size=2)


@pytest.mark.parametrize(
    "bad",
    [
        {"statement_timeout_ms": -1},
        {"pool_min_size": 0},
        {"pool_max_size": 0},
    ],
)
def test_settings_refuse_impossible_database_values(bad):
    with pytest.raises(ValidationError):
        Settings(**bad)


@pytest.mark.parametrize(
    "bad",
    [
        {"max_k": 0},
        {"default_k": 0},
        {"default_k": 300, "max_k": 200},
        {"candidate_pool": -1},
        {"rrf_k": 0},
        {"fuzzy_threshold": 1.5},
        {"recency_half_life_days": 0},
        {"confidence_weight": -0.1},
    ],
)
def test_settings_refuse_impossible_retrieval_values(bad):
    with pytest.raises(ValidationError):
        RetrievalSettings(**bad)


def test_settings_refuse_a_backoff_ceiling_below_the_backoff():
    with pytest.raises(ValidationError):
        JobSettings(backoff_seconds=10, max_backoff_seconds=1)


@pytest.mark.parametrize("bad", [{"dimensions": 0}, {"hashing_dimensions": 0}, {"timeout_seconds": 0}])
def test_settings_refuse_impossible_embedding_values(bad):
    with pytest.raises(ValidationError):
        EmbeddingSettings(**bad)


def test_unknown_agentmem_variables_are_reported():
    environ = {
        "AGENTMEM_RATE_LIMIT_REQUEST_PER_MINUT": "60",
        "AGENTMEM_RATE_LIMIT_REQUESTS_PER_MINUTE": "60",
        "AGENTMEM_DATABASE_URL": "x",
        "AGENTMEM_API_KEY": "client side",
        "AGENTMEM_INSPECTOR_PASSWORD": "inspector side",
        "AGENTMEM_TEST_ADMIN_URL": "tests",
        "PATH": "/bin",
    }
    assert unknown_environment(environ) == ["AGENTMEM_RATE_LIMIT_REQUEST_PER_MINUT"]


def test_every_documented_example_variable_is_known():
    with open(".env.example", encoding="utf-8") as handle:
        names = [line.split("=", 1)[0].lstrip("# ").strip() for line in handle if "=" in line]
    assert unknown_environment({name: "" for name in names if name.startswith("AGENTMEM_")}) == []


@pytest.mark.parametrize("count", ["0", "-3", "x"])
def test_the_worker_command_refuses_counts_below_one(count, capsys):
    with pytest.raises(SystemExit) as stopped:
        cli.main(["worker", "--count", count])
    assert stopped.value.code == 2


def test_create_project_refuses_a_blank_name(database_url: str, monkeypatch, capsys):
    monkeypatch.setenv("AGENTMEM_DATABASE_URL", database_url)
    assert cli.main(["create-project", "   "]) == 2
    assert "blank" in capsys.readouterr().err


def test_create_project_says_when_the_project_already_exists(database_url: str, monkeypatch, capsys):
    monkeypatch.setenv("AGENTMEM_DATABASE_URL", database_url)
    name = "cli-" + uuid.uuid4().hex[:8]
    assert cli.main(["create-project", name]) == 0
    assert "already exists" not in capsys.readouterr().out
    assert cli.main(["create-project", name]) == 0
    assert "already exists" in capsys.readouterr().out


def test_revoke_key_ignores_surrounding_spaces(runtime: Runtime, database_url: str, monkeypatch, capsys):
    from agentmem_server.store.keys import issue_key
    from agentmem_server.store.scopes import ensure_project

    with runtime.db.transaction(system=True) as conn:
        project = ensure_project(conn, "cli-" + uuid.uuid4().hex[:8])
        key = issue_key(conn, project.id, "test")
    monkeypatch.setenv("AGENTMEM_DATABASE_URL", database_url)
    monkeypatch.setattr("sys.stdin", io.StringIO(f"   {key}   \n"))
    assert cli.main(["revoke-key"]) == 0


def test_migrate_twice_reports_nothing_new(database_url: str, monkeypatch, capsys):
    monkeypatch.setenv("AGENTMEM_DATABASE_URL", database_url)
    assert cli.main(["migrate"]) == 0
    assert capsys.readouterr().out.strip() == "applied: nothing new"


def test_health_does_not_show_raw_exception_text(runtime: Runtime):
    from agentmem_server.services.indexing import build_vector_index

    broken = runtime.settings.model_copy(update={"database_url": "postgresql://nobody:secret@127.0.0.1:1/none"})
    rt = Runtime(
        db=runtime.db,
        settings=broken,
        embedder=runtime.embedder,
        extractor=None,
        counter=runtime.counter,
    )
    with pytest.raises(Exception):  # noqa: B017
        build_vector_index(rt)
    assert rt.vector_indexes.error is not None
    assert "secret" not in rt.vector_indexes.error and "127.0.0.1" not in rt.vector_indexes.error


def test_a_job_scripted_claim_still_works_end_to_end(runtime: Runtime, project):
    extractor = ScriptedExtractor()
    extractor.script["Moved to Goa."] = [claim("Hareesh", "lives_in", "Goa", "Hareesh lives in Goa.", "Moved to Goa.")]
    rt = with_extractor(runtime, extractor)
    job_id = submit(rt, project, text="Moved to Goa.")
    drain(JobWorker(rt, "w1"))
    assert status_of(rt, project, job_id).status is JobStatus.SUCCEEDED
    assert TEXT
