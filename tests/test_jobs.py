from __future__ import annotations

import time
from collections.abc import Callable
from uuid import UUID

import pytest
from agentmem_server.config import JobSettings
from agentmem_server.domain.errors import ProviderError, ProviderNotConfiguredError
from agentmem_server.domain.inputs import EpisodeInput
from agentmem_server.domain.jobs import JobStatus
from agentmem_server.extraction.base import ExtractedClaim, ExtractionRequest
from agentmem_server.services.jobs import JobService, JobWorker
from agentmem_server.services.runtime import Runtime
from agentmem_server.store import jobs as job_store
from agentmem_server.store.log import WriteContext
from agentmem_server.store.scopes import Project
from fastapi.testclient import TestClient

from .helpers import USER, ScriptedExtractor, claim, current

TEXT = "I moved to Pune last month."


class FlakyExtractor(ScriptedExtractor):
    def __init__(self, failures: list[ProviderError], on_extract: Callable[[], None] | None = None) -> None:
        super().__init__()
        self.failures = failures
        self.on_extract = on_extract

    def extract(self, request: ExtractionRequest) -> list[ExtractedClaim]:
        if self.on_extract is not None:
            self.on_extract()
        if self.failures:
            self.requests.append(request)
            raise self.failures.pop(0)
        return super().extract(request)


def with_extractor(runtime: Runtime, extractor: ScriptedExtractor, **jobs: object) -> Runtime:
    extractor.script[TEXT] = [claim("Hareesh", "lives_in", "Pune", "Hareesh lives in Pune.", TEXT)]
    settings = runtime.settings.model_copy(
        update={"jobs": JobSettings(workers=0, backoff_seconds=0, max_backoff_seconds=0, **jobs)}
    )
    return Runtime(
        db=runtime.db,
        settings=settings,
        embedder=runtime.embedder,
        extractor=extractor,
        counter=runtime.counter,
        vector_indexes=runtime.vector_indexes,
    )


def submit(runtime: Runtime, project: Project, text: str = TEXT, extract: bool = True) -> UUID:
    episode = EpisodeInput.model_validate({"content": text, "kind": "user_message", "extract": extract})
    return JobService(runtime).submit_ingest(project, USER, episode, WriteContext(run_id="r-1", step=3)).id


def status_of(runtime: Runtime, project: Project, job_id: UUID) -> job_store.JobView:
    return JobService(runtime).get(project, job_id)


def drain(worker: JobWorker) -> int:
    count = 0
    while worker.run_once():
        count += 1
    return count


def test_job_runs_once_and_stores_its_result(runtime: Runtime, project: Project):
    extractor = ScriptedExtractor()
    rt = with_extractor(runtime, extractor)
    job_id = submit(rt, project)
    assert status_of(rt, project, job_id).status is JobStatus.QUEUED
    assert current(rt, project, "lives_in") == []
    assert drain(JobWorker(rt, "w1")) >= 1
    view = status_of(rt, project, job_id)
    assert view.status is JobStatus.SUCCEEDED
    assert view.attempts == 1
    assert view.run_id == "r-1" and view.step == 3
    assert view.result is not None
    assert [fact["object"]["display"] for fact in view.result["facts"]] == ["Pune"]
    assert [fact.object.display for fact in current(rt, project, "lives_in")] == ["Pune"]
    assert len(extractor.requests) == 1


def test_transient_provider_errors_are_retried(runtime: Runtime, project: Project):
    extractor = FlakyExtractor([ProviderError("timeout"), ProviderError("overloaded")])
    rt = with_extractor(runtime, extractor)
    job_id = submit(rt, project)
    worker = JobWorker(rt, "w1")
    assert worker.run_once()
    view = status_of(rt, project, job_id)
    assert view.status is JobStatus.QUEUED
    assert view.attempts == 1
    assert view.error == "timeout"
    drain(worker)
    view = status_of(rt, project, job_id)
    assert view.status is JobStatus.SUCCEEDED
    assert view.attempts == 3


def test_permanent_provider_errors_fail_without_retrying(runtime: Runtime, project: Project):
    rt = with_extractor(runtime, FlakyExtractor([ProviderError("model declined", retryable=False)]))
    job_id = submit(rt, project)
    drain(JobWorker(rt, "w1"))
    view = status_of(rt, project, job_id)
    assert view.status is JobStatus.FAILED
    assert view.attempts == 1
    assert view.error_code == "provider_error"
    assert view.finished_at is not None


def test_exhausted_retries_go_to_dead_letter_and_can_be_retried(runtime: Runtime, project: Project):
    extractor = FlakyExtractor([ProviderError("down")] * 3)
    rt = with_extractor(runtime, extractor, max_attempts=2)
    job_id = submit(rt, project)
    drain(JobWorker(rt, "w1"))
    view = status_of(rt, project, job_id)
    assert view.status is JobStatus.DEAD
    assert view.attempts == 2
    again = JobService(rt).retry(project, job_id)
    assert again.status is JobStatus.QUEUED and again.attempts == 0
    drain(JobWorker(rt, "w1"))
    view = status_of(rt, project, job_id)
    assert view.status is JobStatus.SUCCEEDED
    assert view.attempts == 2


def test_cancelling_a_queued_job_stops_it(runtime: Runtime, project: Project):
    rt = with_extractor(runtime, ScriptedExtractor())
    job_id = submit(rt, project)
    assert JobService(rt).cancel(project, job_id).status is JobStatus.CANCELLED
    assert drain(JobWorker(rt, "w1")) == 0
    assert current(rt, project, "lives_in") == []
    other = submit(rt, project, "Another message entirely.")
    with pytest.raises(Exception, match="only failed, dead or cancelled"):
        JobService(rt).retry(project, other)
    JobService(rt).cancel(project, other)


def test_cancelling_during_extraction_applies_nothing(runtime: Runtime, project: Project):
    holder: dict[str, UUID] = {}
    extractor = FlakyExtractor([], on_extract=lambda: JobService(rt).cancel(project, holder["job"]))
    rt = with_extractor(runtime, extractor)
    holder["job"] = submit(rt, project)
    drain(JobWorker(rt, "w1"))
    view = status_of(rt, project, holder["job"])
    assert view.status is JobStatus.CANCELLED
    assert view.cancel_requested is True
    assert current(rt, project, "lives_in") == []


def test_expired_lease_is_taken_over_and_the_first_worker_cannot_finish(runtime: Runtime, project: Project):
    rt = with_extractor(runtime, ScriptedExtractor())
    job_id = submit(rt, project)
    with rt.db.transaction(project.id) as conn:
        stuck = job_store.claim_next(conn, "crashed", lease_seconds=0.01)
    assert stuck is not None and stuck.id == job_id
    time.sleep(0.05)
    drain(JobWorker(rt, "rescuer"))
    view = status_of(rt, project, job_id)
    assert view.status is JobStatus.SUCCEEDED
    assert view.attempts == 2
    with rt.db.transaction(project.id) as conn:
        assert job_store.finish(conn, job_id, "crashed", JobStatus.FAILED, error="late") is False


def test_work_committed_before_a_crash_is_not_applied_twice(runtime: Runtime, project: Project):
    extractor = ScriptedExtractor()
    rt = with_extractor(runtime, extractor)
    job_id = submit(rt, project)
    with rt.db.transaction(project.id) as conn:
        claimed = job_store.claim_next(conn, "crashed", lease_seconds=0.01)
    assert claimed is not None
    worker = JobWorker(rt, "crashed")
    from agentmem_server.services.ingest import IngestService
    from agentmem_server.store.idempotency import IdempotencyClaim

    ctx = WriteContext(
        idempotency=IdempotencyClaim(
            project_id=project.id,
            key=f"agentmem-job:{job_id}",
            request_hash=claimed.request_hash,
            retention_hours=rt.settings.idempotency_retention_hours,
        )
    )
    first = IngestService(rt).ingest(project, USER, EpisodeInput.model_validate(claimed.payload), ctx)
    time.sleep(0.05)
    drain(JobWorker(rt, "rescuer"))
    view = status_of(rt, project, job_id)
    assert view.status is JobStatus.SUCCEEDED
    assert view.result == first.model_dump(mode="json")
    assert len(extractor.requests) == 1
    assert worker.name == "crashed"


def test_submitting_extraction_without_a_model_is_refused(runtime: Runtime, project: Project):
    with pytest.raises(ProviderNotConfiguredError):
        submit(runtime, project)
    job_id = submit(runtime, project, extract=False)
    drain(JobWorker(runtime, "w1"))
    assert status_of(runtime, project, job_id).status is JobStatus.SUCCEEDED


def test_async_episode_api_round_trip(client: TestClient, api_key: str, extractor: ScriptedExtractor):
    extractor.script[TEXT] = [claim("Hareesh", "lives_in", "Pune", "Hareesh lives in Pune.", TEXT)]
    headers = {"Authorization": f"Bearer {api_key}", "Idempotency-Key": "submit-1"}
    body = {"scope": {"user": "hareesh"}, "episode": {"content": TEXT, "kind": "user_message", "extract": True}}
    first = client.post("/v1/episodes/async", json=body, headers=headers)
    assert first.status_code == 202
    replay = client.post("/v1/episodes/async", json=body, headers=headers)
    assert replay.status_code == 202
    assert replay.json()["id"] == first.json()["id"]
    auth = {"Authorization": f"Bearer {api_key}"}
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        view = client.get(f"/v1/jobs/{first.json()['id']}", headers=auth).json()
        if view["status"] == "succeeded":
            break
        time.sleep(0.1)
    assert view["status"] == "succeeded"
    listed = client.get("/v1/jobs", params={"status": "succeeded"}, headers=auth).json()
    assert [item["id"] for item in listed] == [first.json()["id"]]


def test_sdk_queues_and_waits_for_a_job(client: TestClient, api_key: str, extractor: ScriptedExtractor):
    from agentmem import Memory

    extractor.script[TEXT] = [claim("Hareesh", "lives_in", "Pune", "Hareesh lives in Pune.", TEXT)]
    memory = Memory(api_key=api_key, user="hareesh", http_client=client)
    queued = memory.remember_later(TEXT)
    assert queued.status in {"queued", "running", "succeeded"}
    done = memory.wait_for_job(queued.id, timeout=15, poll=0.1)
    assert done.status == "succeeded"
    written = done.write_result()
    assert written is not None
    assert [fact.object.display for fact in written.facts] == ["Pune"]
    assert [job.id for job in memory.jobs(status="succeeded")] == [queued.id]
    with pytest.raises(Exception, match="only failed, dead or cancelled"):
        memory.retry_job(queued.id)


def test_a_job_longer_than_its_lease_keeps_it_and_runs_once(runtime: Runtime, project: Project):
    rescuer_claims: list[bool] = []
    rt_holder: list[Runtime] = []

    def slow() -> None:
        time.sleep(0.5)
        with rt_holder[0].db.transaction(system=True) as conn:
            rescuer_claims.append(job_store.claim_next(conn, "rescuer", lease_seconds=5) is not None)
        time.sleep(0.5)

    extractor = FlakyExtractor([], on_extract=slow)
    rt = with_extractor(runtime, extractor, lease_seconds=0.4, heartbeat_seconds=0.1)
    rt_holder.append(rt)
    job_id = submit(rt, project)
    assert JobWorker(rt, "slow").run_once()
    view = status_of(rt, project, job_id)
    assert view.status is JobStatus.SUCCEEDED
    assert view.attempts == 1
    assert rescuer_claims == [False]
    assert len(extractor.requests) == 1


def test_a_worker_that_lost_its_lease_writes_nothing(runtime: Runtime, project: Project):
    holder: list[Runtime] = []

    def taken_over() -> None:
        with holder[0].db.transaction(system=True) as conn:
            conn.execute("UPDATE jobs SET worker = 'rescuer' WHERE project_id = %s", (project.id,))
        time.sleep(0.3)

    extractor = FlakyExtractor([], on_extract=taken_over)
    rt = with_extractor(runtime, extractor, lease_seconds=0.4, heartbeat_seconds=0.1)
    holder.append(rt)
    job_id = submit(rt, project)
    assert JobWorker(rt, "slow").run_once()
    assert current(rt, project, "lives_in") == []
    assert status_of(rt, project, job_id).status is JobStatus.RUNNING


def test_the_heartbeat_must_be_shorter_than_the_lease():
    with pytest.raises(ValueError, match="heartbeat"):
        JobSettings(lease_seconds=10, heartbeat_seconds=10)
