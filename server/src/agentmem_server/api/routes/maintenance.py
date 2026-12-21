from __future__ import annotations

from fastapi import APIRouter

from agentmem_server.api.deps import ContextDep, ProjectDep, ScopeQueryDep, ServicesDep
from agentmem_server.api.errors import ERROR_RESPONSES
from agentmem_server.domain.writes import ExpiryResult

router = APIRouter(prefix="/v1", responses=ERROR_RESPONSES)


@router.post("/maintenance/expire", response_model=ExpiryResult)
def expire(services: ServicesDep, project: ProjectDep, scope: ScopeQueryDep, ctx: ContextDep) -> ExpiryResult:
    return services.expiry.expire(project, scope, ctx)
