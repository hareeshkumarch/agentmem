from __future__ import annotations

from fastapi import APIRouter, Response

from agentmem_server.api.deps import ProjectDep, ServicesDep
from agentmem_server.api.errors import ERROR_RESPONSES
from agentmem_server.api.idempotency import WriteContextDep, run_once
from agentmem_server.domain.inputs import PredicateInput, PredicatePatch
from agentmem_server.domain.models import PredicateView

router = APIRouter(prefix="/v1", responses=ERROR_RESPONSES)


@router.get("/predicates", response_model=list[PredicateView])
def predicates(services: ServicesDep, project: ProjectDep) -> list[PredicateView]:
    return services.predicates.registered(project)


@router.post("/predicates", response_model=PredicateView)
def register(
    body: PredicateInput, services: ServicesDep, project: ProjectDep, ctx: WriteContextDep, response: Response
) -> PredicateView:
    return run_once(
        services, ctx, response, PredicateView, lambda ctx: services.predicates.register(project, body, ctx)
    )


@router.patch("/predicates/{name}", response_model=PredicateView)
def update(
    name: str,
    body: PredicatePatch,
    services: ServicesDep,
    project: ProjectDep,
    ctx: WriteContextDep,
    response: Response,
) -> PredicateView:
    return run_once(
        services, ctx, response, PredicateView, lambda ctx: services.predicates.update(project, name, body, ctx)
    )
