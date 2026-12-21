from __future__ import annotations

from agentmem_server.domain.enums import OperationKind, PredicateOrigin
from agentmem_server.domain.inputs import PredicateInput, PredicatePatch
from agentmem_server.domain.models import PredicateView
from agentmem_server.services.runtime import Runtime, predicate_text
from agentmem_server.store import predicates as predicate_store
from agentmem_server.store.log import WriteContext, record_operation
from agentmem_server.store.scopes import Project


class PredicateService:
    def __init__(self, runtime: Runtime) -> None:
        self._rt = runtime

    def registered(self, project: Project) -> list[PredicateView]:
        with self._rt.db.connection(project.id) as conn:
            result = predicate_store.list_predicates(conn, project.id)
            conn.rollback()
        return result

    def register(self, project: Project, data: PredicateInput, ctx: WriteContext) -> PredicateView:
        name = predicate_store.predicate_name(data.name)
        vectors = self._rt.embed_many([predicate_text(name, data.description)])
        with self._rt.db.transaction(project.id) as conn:
            existing = predicate_store.get_predicate(conn, project.id, name)
            if existing is not None:
                if (
                    existing.cardinality is data.cardinality
                    and existing.description == data.description
                    and (existing.ttl_seconds == data.ttl_seconds)
                ):
                    return ctx.finish(conn, existing)
                return ctx.finish(
                    conn,
                    predicate_store.update_predicate(
                        conn,
                        project_id=project.id,
                        name=name,
                        cardinality=data.cardinality,
                        ttl_seconds=data.ttl_seconds,
                        clear_ttl=data.ttl_seconds is None,
                        description=data.description,
                    ),
                )
            view = predicate_store.register_predicate(
                conn,
                project_id=project.id,
                name=name,
                cardinality=data.cardinality,
                ttl_seconds=data.ttl_seconds,
                description=data.description,
                origin=PredicateOrigin.DECLARED,
                model=self._rt.embedder.model_id,
                vector=vectors[predicate_text(name, data.description)],
            )
            record_operation(
                conn,
                project_id=project.id,
                scope_id=None,
                kind=OperationKind.PREDICATE,
                rule=f"predicate: {name} declared {data.cardinality.value}",
                ctx=ctx,
                payload={"predicate": name},
            )
            return ctx.finish(conn, view)

    def update(self, project: Project, name: str, patch: PredicatePatch, ctx: WriteContext) -> PredicateView:
        clean = predicate_store.predicate_name(name)
        with self._rt.db.transaction(project.id) as conn:
            view = predicate_store.update_predicate(
                conn,
                project_id=project.id,
                name=clean,
                cardinality=patch.cardinality,
                ttl_seconds=patch.ttl_seconds,
                clear_ttl=patch.clear_ttl,
                description=patch.description,
            )
            record_operation(
                conn,
                project_id=project.id,
                scope_id=None,
                kind=OperationKind.PREDICATE,
                rule=f"predicate: {clean} updated",
                ctx=ctx,
                payload={"predicate": clean},
            )
            return ctx.finish(conn, view)
