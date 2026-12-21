from __future__ import annotations

from fastapi import APIRouter

from agentmem_server.api.deps import ProjectDep, ServicesDep
from agentmem_server.api.errors import ERROR_RESPONSES
from agentmem_server.api.schemas import ProjectInfo

router = APIRouter(prefix="/v1", responses=ERROR_RESPONSES)


@router.get("/project", response_model=ProjectInfo)
def project_info(services: ServicesDep, project: ProjectDep) -> ProjectInfo:
    runtime = services.runtime
    return ProjectInfo(
        id=project.id,
        name=project.name,
        embedding_model=runtime.embedder.model_id,
        extraction=runtime.extractor.version if runtime.extractor is not None else None,
        token_counter=runtime.counter.name,
    )
