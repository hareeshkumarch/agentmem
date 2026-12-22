from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from typing import Annotated

from fastapi import Depends, Header, Request, Response
from pydantic import BaseModel

from agentmem_server.api.deps import ContextDep, ProjectDep, ServicesDep
from agentmem_server.domain.errors import AgentMemError, ValidationFailedError
from agentmem_server.store.idempotency import (
    JOB_KEY_PREFIX,
    IdempotencyClaim,
    IdempotencyRaceError,
    StoredResponse,
    lookup,
)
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
    if key.startswith(JOB_KEY_PREFIX):
        raise ValidationFailedError(f"Idempotency-Key cannot start with {JOB_KEY_PREFIX}, which background jobs use")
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
        request_hash=hashlib.sha256(canonical.encode("utf-8", "surrogatepass")).hexdigest(),
        retention_hours=services.runtime.settings.idempotency_retention_hours,
    )
    return replace(ctx, idempotency=claim)


WriteContextDep = Annotated[WriteContext, Depends(get_write_context)]


class InFlight:
    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._locks: dict[tuple[str, str], tuple[threading.Lock, int]] = {}

    @contextmanager
    def hold(self, key: tuple[str, str]) -> Iterator[None]:
        with self._guard:
            lock, users = self._locks.get(key, (threading.Lock(), 0))
            self._locks[key] = (lock, users + 1)
        try:
            with lock:
                yield
        finally:
            with self._guard:
                lock, users = self._locks[key]
                if users == 1:
                    del self._locks[key]
                else:
                    self._locks[key] = (lock, users - 1)

    def __len__(self) -> int:
        with self._guard:
            return len(self._locks)


IN_FLIGHT = InFlight()


def _stored(services: ServicesDep, claim: IdempotencyClaim) -> StoredResponse | None:
    with services.runtime.db.read(claim.project_id) as conn:
        return lookup(conn, claim)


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
    with IN_FLIGHT.hold((claim.project_id.hex, claim.key)):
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
