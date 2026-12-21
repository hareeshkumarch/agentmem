from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Response

from agentmem_server.api.deps import ProjectDep, ServicesDep
from agentmem_server.api.errors import ERROR_RESPONSES
from agentmem_server.api.idempotency import WriteContextDep, run_once
from agentmem_server.api.schemas import EraseBody
from agentmem_server.domain.erasure import ErasePreview, EraseReport, EraseRequest

router = APIRouter(prefix="/v1", responses=ERROR_RESPONSES)


def _erase_request(body: EraseBody) -> EraseRequest:
    return EraseRequest.model_validate(body.model_dump(exclude={"scope"}))


@router.post("/erase/preview", response_model=ErasePreview)
def erase_preview(body: EraseBody, services: ServicesDep, project: ProjectDep) -> ErasePreview:
    return services.erase.preview(project, body.scope, _erase_request(body))


@router.post("/erase", response_model=EraseReport)
def erase(
    body: EraseBody, services: ServicesDep, project: ProjectDep, ctx: WriteContextDep, response: Response
) -> EraseReport:
    return run_once(
        services,
        ctx,
        response,
        EraseReport,
        lambda ctx: services.erase.erase(project, body.scope, _erase_request(body), ctx),
    )


@router.get("/erasures/{erasure_id}", response_model=EraseReport)
def erasure(erasure_id: UUID, services: ServicesDep, project: ProjectDep) -> EraseReport:
    return services.erase.get_report(project, erasure_id)
