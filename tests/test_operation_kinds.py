from __future__ import annotations

import psycopg
import pytest
from agentmem_server.domain.enums import OperationKind
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.log import WriteContext, record_operation
from agentmem_server.store.scopes import Project


def test_the_database_accepts_every_operation_kind(runtime: Runtime, project: Project):
    with runtime.db.transaction(project.id) as conn:
        for kind in OperationKind:
            record_operation(
                conn, project_id=project.id, scope_id=None, kind=kind, rule=f"{kind}: check", ctx=WriteContext()
            )
        stored = {
            row["kind"] for row in conn.execute("SELECT kind FROM operations WHERE project_id = %s", (project.id,))
        }
    assert stored == {kind.value for kind in OperationKind}


def test_the_database_rejects_unknown_operation_kinds(runtime: Runtime, project: Project):
    with runtime.db.transaction(project.id) as conn, pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "INSERT INTO operations (project_id, kind, actor, rule) VALUES (%s, %s, %s, %s)",
            (project.id, "made_up", "test", "made_up: check"),
        )


def test_operations_filter_takes_only_known_kinds(client, api_key: str):
    headers = {"Authorization": f"Bearer {api_key}"}
    assert client.get("/v1/operations", headers=headers, params={"kind": "add"}).status_code == 200
    unknown = client.get("/v1/operations", headers=headers, params={"kind": "made_up"})
    assert unknown.status_code == 422
    assert unknown.json()["error"]["details"][0]["location"] == ["query", "kind"]
