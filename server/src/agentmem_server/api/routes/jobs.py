from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Response, status

from agentmem_server.api.deps import MAX_OFFSET, ProjectDep, ServicesDep
from agentmem_server.api.errors import ERROR_RESPONSES
from agentmem_server.api.idempotency import WriteContextDep, run_once
from agentmem_server.api.schemas import EpisodeBody
from agentmem_server.domain.jobs import JobStatus, JobView
from agentmem_server.domain.models import NulFree

router = APIRouter(prefix="/v1", responses=ERROR_RESPONSES)


@router.post("/episodes/async", response_model=JobView, status_code=status.HTTP_202_ACCEPTED)
def submit_episode(
    body: EpisodeBody, services: ServicesDep, project: ProjectDep, ctx: WriteContextDep, response: Response
) -> JobView:
    return run_once(
        services,
        ctx,
        response,
        JobView,
        lambda ctx: services.jobs.submit_ingest(project, body.scope, body.episode, ctx),
        status_code=status.HTTP_202_ACCEPTED,
    )


@router.get("/jobs", response_model=list[JobView])
def jobs(
    services: ServicesDep,
    project: ProjectDep,
    job_status: Annotated[list[JobStatus] | None, Query(alias="status")] = None,
    run_id: NulFree | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    offset: Annotated[int, Query(ge=0, le=MAX_OFFSET)] = 0,
) -> list[JobView]:
    return services.jobs.list(project, job_status, run_id, limit, offset)


@router.get("/jobs/{job_id}", response_model=JobView)
def job(job_id: UUID, services: ServicesDep, project: ProjectDep) -> JobView:
    return services.jobs.get(project, job_id)


@router.post("/jobs/{job_id}/cancel", response_model=JobView)
def cancel(job_id: UUID, services: ServicesDep, project: ProjectDep) -> JobView:
    return services.jobs.cancel(project, job_id)


@router.post("/jobs/{job_id}/retry", response_model=JobView)
def retry(job_id: UUID, services: ServicesDep, project: ProjectDep) -> JobView:
    return services.jobs.retry(project, job_id)
