from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import replace
from typing import Annotated

from fastapi import Depends, Header, Request, Response
from pydantic import BaseModel

from agentmem_server.api.deps import ContextDep, ProjectDep, ServicesDep
from agentmem_server.domain.errors import AgentMemError, ValidationFailedError
from agentmem_server.store.idempotency import IdempotencyClaim, IdempotencyRaceError, StoredResponse, lookup
from agentmem_server.store.log import WriteContext

REPLAY_HEADER = "Idempotent-Replayed"


async def get_write_context(
    request: Request,
    services: ServicesDep,
    project: ProjectDep,
    ctx: ContextDep,
    idempotency_key: Annotated[str | None, Header(max_length=200)] = None,
) -> WriteContext:
    if idempotency_key is None:
        return ctx
    key = idempotency_key.strip()
    if not key:
        raise ValidationFailedError("Idempotency-Key cannot be blank")
    raw = await request.body()
    try:
        body = json.loads(raw) if raw else None
    except ValueError as exc:
        raise ValidationFailedError("request body is not valid JSON") from exc
    canonical = json.dumps(
        {
            "method": request.method,
            "path": request.url.path,
            "query": sorted(request.query_params.multi_items()),
            "body": body,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    claim = IdempotencyClaim(
        project_id=project.id,
        key=key,
        request_hash=hashlib.sha256(canonical.encode()).hexdigest(),
        retention_hours=services.runtime.settings.idempotency_retention_hours,
    )
    return replace(ctx, idempotency=claim)


WriteContextDep = Annotated[WriteContext, Depends(get_write_context)]


def _stored(services: ServicesDep, claim: IdempotencyClaim) -> StoredResponse | None:
    with services.runtime.db.connection(claim.project_id) as conn:
        found = lookup(conn, claim)
        conn.rollback()
    return found


def run_once[T: BaseModel](
    services: ServicesDep,
    ctx: WriteContext,
    response: Response,
    model: type[T],
    action: Callable[[WriteContext], T],
    status_code: int = 200,
) -> T:
    claim = ctx.idempotency
    if claim is None:
        return action(ctx)
    claim = replace(claim, status_code=status_code)
    ctx = replace(ctx, idempotency=claim)
    found = _stored(services, claim)
    if found is None:
        try:
            return action(ctx)
        except (IdempotencyRaceError, AgentMemError) as exc:
            found = _stored(services, claim)
            if found is None:
                if isinstance(exc, AgentMemError):
                    raise
                raise AgentMemError(str(exc)) from exc
    response.headers[REPLAY_HEADER] = "true"
    response.status_code = found.status_code
    return model.model_validate(found.body)
