from __future__ import annotations

from agentmem_server.domain.models import ScopeRef
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.changes import ChangePage, Cursor, changes_since, current_version
from agentmem_server.store.scopes import Project, resolve_scope, visible_scope_ids


class ChangeService:
    def __init__(self, runtime: Runtime) -> None:
        self._rt = runtime

    def version(self) -> str:
        with self._rt.db.snapshot() as conn:
            return current_version(conn).encode()

    def since(self, project: Project, scope: ScopeRef | None, since: str | None, limit: int) -> ChangePage:
        cursor = Cursor.decode(since) if since is not None else Cursor(0, 0)
        with self._rt.db.snapshot() as conn:
            visible = (
                list(visible_scope_ids(conn, resolve_scope(conn, project, scope, create=False)))
                if scope is not None
                else None
            )
            return changes_since(conn, project.id, visible, cursor, limit)
