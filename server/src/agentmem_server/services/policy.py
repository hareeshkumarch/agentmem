from __future__ import annotations

from agentmem_server.domain.enums import ClaimOrigin, OperationKind
from agentmem_server.domain.errors import PolicyRejectedError
from agentmem_server.domain.policy import AdmissionPolicy, PolicyView
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.log import WriteContext, record_operation
from agentmem_server.store.policies import current_policy, policy_versions, save_policy
from agentmem_server.store.scopes import Project


class PolicyService:
    def __init__(self, runtime: Runtime) -> None:
        self._rt = runtime

    def current(self, project: Project) -> PolicyView:
        with self._rt.db.connection(project.id) as conn:
            view = current_policy(conn, project.id)
            conn.rollback()
        return view

    def versions(self, project: Project, limit: int) -> list[PolicyView]:
        with self._rt.db.connection(project.id) as conn:
            views = policy_versions(conn, project.id, limit)
            conn.rollback()
        return views

    def save(self, project: Project, policy: AdmissionPolicy, ctx: WriteContext) -> PolicyView:
        with self._rt.db.transaction(project.id) as conn:
            view = save_policy(conn, project.id, policy, ctx.actor)
            record_operation(
                conn,
                project_id=project.id,
                scope_id=None,
                kind=OperationKind.POLICY.value,
                rule=f"policy: version {view.version} saved",
                ctx=ctx,
                payload={"version": view.version, "policy": policy.model_dump(mode="json")},
            )
            return ctx.finish(conn, view)

    def reason(
        self, view: PolicyView, predicate: str, confidence: float, origin: ClaimOrigin, *, extracted: bool
    ) -> str | None:
        extraction = self._rt.settings.extraction
        return view.policy.rejects(
            predicate,
            confidence,
            origin,
            default_min=extraction.min_confidence if extracted else 0.0,
            default_inferred=extraction.store_inferred if extracted else True,
        )

    def enforce(self, view: PolicyView, predicate: str, confidence: float, origin: ClaimOrigin) -> None:
        found = self.reason(view, predicate, confidence, origin, extracted=False)
        if found is not None:
            raise PolicyRejectedError(found)
