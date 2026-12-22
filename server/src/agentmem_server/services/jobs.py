from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections.abc import Callable
from typing import Any
from uuid import UUID

from agentmem_server.domain.errors import (
    AgentMemError,
    CancelledError,
    ProviderError,
    ProviderNotConfiguredError,
)
from agentmem_server.domain.inputs import EpisodeInput
from agentmem_server.domain.jobs import JobStatus, JobView
from agentmem_server.domain.models import ScopeRef
from agentmem_server.services.ingest import IngestService
from agentmem_server.services.runtime import Runtime
from agentmem_server.store import jobs as job_store
from agentmem_server.store.idempotency import JOB_KEY_PREFIX, IdempotencyClaim, IdempotencyRaceError, lookup
from agentmem_server.store.jobs import ClaimedJob
from agentmem_server.store.log import WriteContext
from agentmem_server.store.scopes import Project, load_project
from agentmem_server.telemetry import tracer

logger = logging.getLogger("agentmem.jobs")

INGEST = "ingest"


class LeaseLostError(Exception):
    pass


class _Heartbeat:
    def __init__(self, runtime: Runtime, job: ClaimedJob, worker: str) -> None:
        self._rt = runtime
        self._job = job
        self._worker = worker
        self._stop = threading.Event()
        self.lost = threading.Event()
        self._thread = threading.Thread(target=self._beat, name=f"agentmem-lease-{job.id}", daemon=True)

    def _beat(self) -> None:
        settings = self._rt.settings.jobs
        while not self._stop.wait(settings.heartbeat_seconds):
            try:
                with self._rt.db.transaction(system=True) as conn:
                    kept = job_store.renew(conn, self._job.id, self._worker, settings.lease_seconds)
            except Exception:
                logger.exception("job %s could not renew its lease", self._job.id)
                continue
            if not kept:
                self.lost.set()
                return

    def __enter__(self) -> _Heartbeat:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._thread.join()


def _request_hash(scope: dict[str, Any], payload: dict[str, Any]) -> str:
    canonical = json.dumps({"scope": scope, "payload": payload}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


class JobService:
    def __init__(self, runtime: Runtime) -> None:
        self._rt = runtime

    def submit_ingest(self, project: Project, scope: ScopeRef, data: EpisodeInput, ctx: WriteContext) -> JobView:
        if data.extract and self._rt.extractor is None:
            raise ProviderNotConfiguredError(
                "extraction is not configured; set AGENTMEM_EXTRACTION_PROVIDER or send extract=false"
            )
        scope_body = scope.model_dump(mode="json")
        payload = data.model_dump(mode="json")
        with self._rt.db.transaction(project.id) as conn:
            view = job_store.enqueue(
                conn,
                project_id=project.id,
                kind=INGEST,
                scope=scope_body,
                payload=payload,
                request_hash=_request_hash(scope_body, payload),
                actor=ctx.actor,
                run_id=ctx.run_id,
                parent_run_id=ctx.parent_run_id,
                step=ctx.step,
                max_attempts=self._rt.settings.jobs.max_attempts,
            )
            return ctx.finish(conn, view)

    def get(self, project: Project, job_id: UUID) -> JobView:
        with self._rt.db.read(project.id) as conn:
            return job_store.get_job(conn, project.id, job_id)

    def list(
        self, project: Project, statuses: list[JobStatus] | None, run_id: str | None, limit: int, offset: int
    ) -> list[JobView]:
        with self._rt.db.read(project.id) as conn:
            return job_store.list_jobs(conn, project.id, statuses, run_id, limit, offset)

    def cancel(self, project: Project, job_id: UUID) -> JobView:
        with self._rt.db.transaction(project.id) as conn:
            return job_store.request_cancel(conn, project.id, job_id)

    def retry(self, project: Project, job_id: UUID) -> JobView:
        with self._rt.db.transaction(project.id) as conn:
            return job_store.retry(conn, project.id, job_id)


class JobWorker:
    def __init__(self, runtime: Runtime, name: str) -> None:
        self._rt = runtime
        self.name = name
        self._ingest = IngestService(runtime)

    def _backoff(self, attempts: int) -> float:
        settings = self._rt.settings.jobs
        return float(min(settings.max_backoff_seconds, settings.backoff_seconds * (2 ** max(attempts - 1, 0))))

    def _finish(self, job: ClaimedJob, status: JobStatus, **details: Any) -> None:
        with self._rt.db.transaction(job.project_id) as conn:
            if not job_store.finish(conn, job.id, self.name, status, **details):
                logger.warning("job %s was taken over by another worker before %s could finish it", job.id, self.name)

    def _retry_or_stop(self, job: ClaimedJob, code: str, message: str, *, retryable: bool) -> None:
        if retryable and job.attempts < job.max_attempts:
            with self._rt.db.transaction(job.project_id) as conn:
                job_store.requeue(conn, job.id, self.name, self._backoff(job.attempts), code, message)
            return
        self._finish(job, JobStatus.DEAD if retryable else JobStatus.FAILED, error_code=code, error=message)

    def _checkpoint(self, job: ClaimedJob, heartbeat: _Heartbeat) -> Callable[[], None]:
        def check() -> None:
            if heartbeat.lost.is_set():
                raise LeaseLostError(f"job {job.id} was taken over by another worker")
            with self._rt.db.read(job.project_id) as conn:
                stop = job_store.cancel_requested(conn, job.id, self.name)
            if stop:
                raise CancelledError("the job was cancelled before its writes were applied")

        return check

    def _stored(self, claim: IdempotencyClaim) -> dict[str, Any] | None:
        with self._rt.db.read(claim.project_id) as conn:
            found = lookup(conn, claim)
        return found.body if found is not None else None

    def run_once(self) -> bool:
        with self._rt.db.transaction(system=True) as conn:
            job = job_store.claim_next(conn, self.name, self._rt.settings.jobs.lease_seconds)
        if job is None:
            return False
        with tracer.start_as_current_span(
            "agentmem.job", attributes={"agentmem.job.id": str(job.id), "agentmem.job.attempt": job.attempts}
        ):
            self._run(job)
        return True

    def _run(self, job: ClaimedJob) -> None:
        if job.attempts > job.max_attempts:
            self._finish(job, JobStatus.DEAD, error_code="lease_lost", error="the job's worker stopped too many times")
            return
        claim = IdempotencyClaim(
            project_id=job.project_id,
            key=f"{JOB_KEY_PREFIX}{job.id}",
            request_hash=job.request_hash,
            retention_hours=self._rt.settings.idempotency_retention_hours,
        )
        stored = self._stored(claim)
        if stored is not None:
            self._finish(job, JobStatus.SUCCEEDED, result=stored)
            return
        ctx = WriteContext(
            actor=job.actor, run_id=job.run_id, step=job.step, idempotency=claim, parent_run_id=job.parent_run_id
        )
        with _Heartbeat(self._rt, job, self.name) as heartbeat:
            self._attempt(job, claim, ctx, self._checkpoint(job, heartbeat))

    def _attempt(
        self, job: ClaimedJob, claim: IdempotencyClaim, ctx: WriteContext, checkpoint: Callable[[], None]
    ) -> None:
        try:
            checkpoint()
            with self._rt.db.read(job.project_id) as conn:
                project = load_project(conn, job.project_id)
            result = self._ingest.ingest(
                project,
                ScopeRef.model_validate(job.scope),
                EpisodeInput.model_validate(job.payload),
                ctx,
                checkpoint=checkpoint,
            )
        except LeaseLostError as exc:
            logger.warning("%s; %s stopped before writing", exc, self.name)
        except CancelledError as exc:
            self._finish(job, JobStatus.CANCELLED, error_code=exc.code, error=str(exc))
        except IdempotencyRaceError:
            self._finish(job, JobStatus.SUCCEEDED, result=self._stored(claim))
        except ProviderError as exc:
            self._retry_or_stop(job, exc.code, str(exc), retryable=exc.retryable)
        except AgentMemError as exc:
            self._finish(job, JobStatus.FAILED, error_code=exc.code, error=str(exc))
        except Exception as exc:
            logger.exception("job %s failed unexpectedly", job.id)
            summary = str(exc).splitlines()[0] if str(exc) else ""
            self._retry_or_stop(job, "internal_error", f"{type(exc).__name__}: {summary}", retryable=True)
        else:
            self._finish(job, JobStatus.SUCCEEDED, result=result.model_dump(mode="json"))

    def run_forever(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                busy = self.run_once()
            except Exception:
                logger.exception("job worker %s could not claim work", self.name)
                busy = False
            if not busy:
                stop.wait(self._rt.settings.jobs.poll_seconds)
