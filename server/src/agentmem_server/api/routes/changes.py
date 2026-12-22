from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query

from agentmem_server.api.deps import ProjectDep, ScopeQueryDep, ServicesDep
from agentmem_server.api.errors import ERROR_RESPONSES
from agentmem_server.api.schemas import VersionView
from agentmem_server.domain.changes import ChangePage
from agentmem_server.domain.models import NulFree

router = APIRouter(prefix="/v1", responses=ERROR_RESPONSES)


@router.get("/version", response_model=VersionView)
def version(services: ServicesDep, project: ProjectDep) -> VersionView:
    return VersionView(memory_version=services.changes.version())


@router.get("/changes", response_model=ChangePage)
def changes(
    services: ServicesDep,
    project: ProjectDep,
    scope: ScopeQueryDep,
    since: Annotated[NulFree | None, Query(max_length=60)] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> ChangePage:
    scoped = scope if any((scope.user, scope.agent, scope.session)) else None
    return services.changes.since(project, scoped, since, limit)
