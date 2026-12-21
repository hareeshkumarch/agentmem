from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Response

from agentmem_server.api.deps import ProjectDep, ServicesDep
from agentmem_server.api.errors import ERROR_RESPONSES
from agentmem_server.api.idempotency import WriteContextDep, run_once
from agentmem_server.domain.policy import AdmissionPolicy, PolicyView

router = APIRouter(prefix="/v1", responses=ERROR_RESPONSES)


@router.get("/policy", response_model=PolicyView)
def policy(services: ServicesDep, project: ProjectDep) -> PolicyView:
    return services.policy.current(project)


@router.put("/policy", response_model=PolicyView)
def save_policy(
    body: AdmissionPolicy, services: ServicesDep, project: ProjectDep, ctx: WriteContextDep, response: Response
) -> PolicyView:
    return run_once(services, ctx, response, PolicyView, lambda ctx: services.policy.save(project, body, ctx))


@router.get("/policy/versions", response_model=list[PolicyView])
def policy_history(
    services: ServicesDep, project: ProjectDep, limit: Annotated[int, Query(ge=1, le=200)] = 50
) -> list[PolicyView]:
    return services.policy.versions(project, limit)
