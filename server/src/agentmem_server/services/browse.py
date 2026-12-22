from __future__ import annotations

from collections.abc import Callable, Sequence
from uuid import UUID

from agentmem_server.db.pool import Connection
from agentmem_server.domain.enums import FactStatus
from agentmem_server.domain.models import EntityView, EpisodeView, FactView, ScopeRef, ScopeView, TimeFilter
from agentmem_server.services.runtime import Runtime
from agentmem_server.store import facts as fact_store
from agentmem_server.store.entities import list_entities
from agentmem_server.store.episodes import get_episode, list_episodes
from agentmem_server.store.predicates import predicate_name
from agentmem_server.store.scopes import Project, known_visible, list_scopes, resolve_visible


class BrowseService:
    def __init__(self, runtime: Runtime) -> None:
        self._rt = runtime

    def scopes(self, project: Project) -> list[ScopeView]:
        with self._rt.db.read(project.id) as conn:
            return list_scopes(conn, project)

    def entities(
        self, project: Project, scope: ScopeRef, query: str | None, limit: int, offset: int
    ) -> list[EntityView]:
        return self._listed(project, scope, lambda conn, visible: list_entities(conn, visible, query, limit, offset))

    def episodes(
        self, project: Project, scope: ScopeRef, run_id: str | None, limit: int, offset: int
    ) -> list[EpisodeView]:
        return self._listed(project, scope, lambda conn, visible: list_episodes(conn, visible, run_id, limit, offset))

    def episode(self, project: Project, scope: ScopeRef, episode_id: UUID) -> EpisodeView:
        return self._visible(project, scope, lambda conn, visible: get_episode(conn, episode_id, visible))

    def facts(
        self,
        project: Project,
        scope: ScopeRef,
        time: TimeFilter,
        *,
        entity_id: UUID | None,
        predicate: str | None,
        statuses: Sequence[FactStatus] | None,
        limit: int,
        offset: int,
    ) -> list[FactView]:
        name = predicate_name(predicate) if predicate else None
        return self._listed(
            project,
            scope,
            lambda conn, visible: fact_store.query_facts(
                conn,
                visible,
                time,
                entity_id=entity_id,
                predicate=name,
                statuses=statuses,
                limit=limit,
                offset=offset,
            ),
        )

    def fact(self, project: Project, scope: ScopeRef, fact_id: UUID) -> FactView:
        return self._visible(project, scope, lambda conn, visible: fact_store.get_fact(conn, fact_id, visible))

    def _visible[T](self, project: Project, scope: ScopeRef, read: Callable[[Connection, list[UUID]], T]) -> T:
        with self._rt.db.read(project.id) as conn:
            visible = resolve_visible(conn, project, scope, create=False)
            return read(conn, visible)

    def _listed[T](
        self, project: Project, scope: ScopeRef, read: Callable[[Connection, list[UUID]], list[T]]
    ) -> list[T]:
        with self._rt.db.read(project.id) as conn:
            visible = known_visible(conn, project, scope)
            return read(conn, visible) if visible is not None else []
