from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from agentmem_server.db.pool import Connection
from agentmem_server.domain.enums import OperationKind
from agentmem_server.domain.errors import ErasedContentError
from agentmem_server.domain.fingerprints import (
    FenceKind,
    claim_fingerprint,
    entity_fingerprint,
    episode_fingerprint,
    statement_fingerprint,
)
from agentmem_server.store.fences import FenceHit, find_fences
from agentmem_server.store.log import WriteContext, record_operation


def _enforce(
    conn: Connection,
    hits: Sequence[FenceHit],
    *,
    what: str,
    allow: bool,
    project_id: UUID,
    scope_id: UUID,
    ctx: WriteContext,
) -> None:
    if not hits:
        return
    erasures = sorted({str(hit.erasure_id) for hit in hits})
    if not allow:
        raise ErasedContentError(
            f"{what} matches content erased by erasure {', '.join(erasures)}; send allow_erased=true to store it again"
        )
    record_operation(
        conn,
        project_id=project_id,
        scope_id=scope_id,
        kind=OperationKind.ERASE_OVERRIDE.value,
        rule=f"erase_override: {what} re-stored on request",
        ctx=ctx,
        payload={"erasure_ids": erasures, "kinds": sorted({hit.kind.value for hit in hits})},
    )


def check_episode(
    conn: Connection,
    *,
    project_id: UUID,
    scope_id: UUID,
    visible: Sequence[UUID],
    content: str,
    allow: bool,
    ctx: WriteContext,
) -> None:
    hits = find_fences(conn, project_id, visible, [(FenceKind.EPISODE, episode_fingerprint(content))])
    _enforce(conn, hits, what="this episode", allow=allow, project_id=project_id, scope_id=scope_id, ctx=ctx)


def check_claim(
    conn: Connection,
    *,
    project_id: UUID,
    scope_id: UUID,
    visible: Sequence[UUID],
    subject: str,
    predicate: str,
    obj: str | None,
    statement: str,
    allow: bool,
    ctx: WriteContext,
) -> None:
    checks = [
        (FenceKind.STATEMENT, statement_fingerprint(statement)),
        (FenceKind.ENTITY, entity_fingerprint(subject)),
    ]
    if obj:
        checks.append((FenceKind.CLAIM, claim_fingerprint(subject, predicate, obj)))
        checks.append((FenceKind.ENTITY, entity_fingerprint(obj)))
    hits = find_fences(conn, project_id, visible, checks)
    _enforce(
        conn, hits, what=f"the claim {statement!r}", allow=allow, project_id=project_id, scope_id=scope_id, ctx=ctx
    )
