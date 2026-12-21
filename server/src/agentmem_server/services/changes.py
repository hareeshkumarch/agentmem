from __future__ import annotations

from uuid import UUID

from agentmem_server.domain.changes import ChangePage
from agentmem_server.domain.models import ScopeRef
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.changes import Cursor, changes_since, current_version
from agentmem_server.store.scopes import Project, resolve_scope, visible_scope_ids


class ChangeService:
    def __init__(self, runtime: Runtime) -> None:
        self._rt = runtime

    def version(self) -> str:
        with self._rt.db.snapshot() as conn:
            return current_version(conn).encode()

    def since(self, project: Project, scope: ScopeRef | None, since: str | None, limit: int) -> ChangePage:
        cursor = Cursor.decode(since) if since is not None else Cursor(0, 0)
        visible: list[UUID] | None = None
        if scope is not None:
            with self._rt.db.transaction(project.id) as conn:
                visible = list(visible_scope_ids(conn, resolve_scope(conn, project, scope, create=True)))
        with self._rt.db.snapshot(project.id) as conn:
            return changes_since(conn, project.id, visible, cursor, limit)
