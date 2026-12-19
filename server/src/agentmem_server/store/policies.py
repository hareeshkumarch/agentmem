from __future__ import annotations

from uuid import UUID

from psycopg.types.json import Jsonb

from agentmem_server.db.pool import Connection, fetch_one
from agentmem_server.domain.policy import AdmissionPolicy, PolicyView
from agentmem_server.domain.values import stable_lock_key


def current_policy(conn: Connection, project_id: UUID) -> PolicyView:
    row = conn.execute(
        "SELECT version, policy, actor, created_at FROM project_policies WHERE project_id = %s "
        "ORDER BY version DESC LIMIT 1",
        (project_id,),
    ).fetchone()
    if row is None:
        return PolicyView(version=0, policy=AdmissionPolicy(), actor=None, created_at=None)
    return PolicyView.model_validate(row)


def save_policy(conn: Connection, project_id: UUID, policy: AdmissionPolicy, actor: str) -> PolicyView:
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (stable_lock_key("policy", str(project_id)),))
    row = fetch_one(
        conn,
        "INSERT INTO project_policies (project_id, version, policy, actor) "
        "SELECT %s, coalesce(max(version), 0) + 1, %s, %s FROM project_policies WHERE project_id = %s "
        "RETURNING version, policy, actor, created_at",
        (project_id, Jsonb(policy.model_dump(mode="json")), actor, project_id),
    )
    return PolicyView.model_validate(row)


def policy_versions(conn: Connection, project_id: UUID, limit: int) -> list[PolicyView]:
    rows = conn.execute(
        "SELECT version, policy, actor, created_at FROM project_policies WHERE project_id = %s "
        "ORDER BY version DESC LIMIT %s",
        (project_id, limit),
    ).fetchall()
    return [PolicyView.model_validate(row) for row in rows]
