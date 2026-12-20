from __future__ import annotations

import uuid

import psycopg
import pytest
from agentmem_server.db.pool import Database
from agentmem_server.domain.models import ScopeRef
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.scopes import Project, ensure_project

from .conftest import make_settings
from .helpers import remember

OPEN_TABLES = {"projects", "api_keys", "schema_migrations"}


def two_projects(runtime: Runtime) -> tuple[Project, Project]:
    with runtime.db.transaction(system=True) as conn:
        first = ensure_project(conn, "rls-a-" + uuid.uuid4().hex)
        second = ensure_project(conn, "rls-b-" + uuid.uuid4().hex)
    remember(runtime, first, "lives_in", "Pune")
    remember(runtime, second, "lives_in", "Goa")
    return first, second


def visible_counts(runtime: Runtime, viewer: Project | None, owner: Project) -> dict[str, int]:
    with runtime.db.connection(viewer.id if viewer is not None else None) as conn:
        counts = {
            table: int(
                conn.execute(f"SELECT count(*) AS n FROM {table} WHERE project_id = %s", (owner.id,)).fetchone()["n"]
            )
            for table in ["scopes", "episodes", "entities", "entity_aliases", "facts", "fact_embeddings", "operations"]
        }
        conn.rollback()
    return counts


def test_the_pool_runs_as_a_role_that_row_security_applies_to(runtime: Runtime):
    with runtime.db.connection() as conn:
        row = conn.execute(
            "SELECT current_user AS who, r.rolsuper, r.rolbypassrls FROM pg_roles r WHERE r.rolname = current_user"
        ).fetchone()
        conn.rollback()
    assert row is not None
    assert row["who"] == runtime.settings.database_role
    assert not row["rolsuper"] and not row["rolbypassrls"]


def test_every_table_with_a_project_column_is_protected(runtime: Runtime):
    with runtime.db.connection(system=True) as conn:
        rows = conn.execute(
            "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'project_id' AND NOT a.attisdropped "
            "WHERE n.nspname = 'public' AND c.relkind = 'r'"
        ).fetchall()
        conn.rollback()
    unprotected = [
        row["relname"]
        for row in rows
        if row["relname"] not in OPEN_TABLES and not (row["relrowsecurity"] and row["relforcerowsecurity"])
    ]
    assert len(rows) > 15
    assert unprotected == []


def test_a_project_sees_only_its_own_rows(runtime: Runtime):
    first, second = two_projects(runtime)
    own = visible_counts(runtime, first, first)
    assert all(count > 0 for count in own.values()), own
    assert set(visible_counts(runtime, first, second).values()) == {0}
    assert set(visible_counts(runtime, None, first).values()) == {0}


def test_writes_into_another_project_are_refused(runtime: Runtime):
    first, second = two_projects(runtime)
    with pytest.raises(psycopg.errors.InsufficientPrivilege), runtime.db.transaction(first.id) as conn:
        conn.execute(
            "INSERT INTO scopes (project_id, kind, parent_id, name) VALUES (%s, 'user', %s, 'intruder')",
            (second.id, second.root_scope_id),
        )
    refused = (psycopg.errors.InsufficientPrivilege, psycopg.errors.NotNullViolation)
    with pytest.raises(refused), runtime.db.transaction() as conn:
        conn.execute("INSERT INTO runs (run_id) VALUES ('no-project')")


def test_updates_and_deletes_cannot_reach_another_project(runtime: Runtime):
    first, second = two_projects(runtime)
    with runtime.db.transaction(first.id) as conn:
        assert conn.execute("UPDATE facts SET confidence = 0 WHERE project_id = %s", (second.id,)).rowcount == 0
        assert conn.execute("DELETE FROM facts WHERE project_id = %s", (second.id,)).rowcount == 0
    assert visible_counts(runtime, second, second)["facts"] == 1


def test_rows_cannot_point_at_another_projects_scope(runtime: Runtime):
    first, second = two_projects(runtime)
    with pytest.raises(psycopg.errors.ForeignKeyViolation), runtime.db.transaction(system=True) as conn:
        conn.execute(
            "INSERT INTO entities (project_id, scope_id, name) VALUES (%s, %s, 'Crossover')",
            (first.id, second.root_scope_id),
        )


def test_new_rows_take_the_current_project_by_default(runtime: Runtime):
    first, _ = two_projects(runtime)
    with runtime.db.transaction(first.id) as conn:
        row = conn.execute("INSERT INTO runs (run_id) VALUES ('defaulted') RETURNING project_id").fetchone()
    assert row is not None and row["project_id"] == first.id


def test_services_still_work_for_a_scoped_project(runtime: Runtime):
    first, _ = two_projects(runtime)
    result = remember(runtime, first, "works_at", "Contoso", scope=ScopeRef(user="hareesh"))
    assert [fact.object.display for fact in result.facts] == ["Contoso"]


def test_one_pooled_connection_switches_projects_correctly(database_url: str):
    settings = make_settings(database_url, pool_min_size=1, pool_max_size=1, reader_pool_max_size=0)
    db = Database(settings)
    db.open()
    try:
        with db.transaction(system=True) as conn:
            first = ensure_project(conn, "rls-one-a-" + uuid.uuid4().hex)
            second = ensure_project(conn, "rls-one-b-" + uuid.uuid4().hex)
        seen: list[tuple[str | None, str]] = []
        pids: set[int] = set()
        for viewer, system in [(first, False), (second, False), (None, True), (first, False), (None, False)]:
            with db.snapshot(viewer.id if viewer else None, system=system) as conn:
                row = conn.execute(
                    "SELECT current_setting('agentmem.project_id', true) AS project,"
                    " current_setting('agentmem.system', true) AS system, pg_backend_pid() AS pid"
                ).fetchone()
                assert row is not None
                seen.append((row["project"] or None, row["system"] or ""))
                pids.add(row["pid"])
        assert seen == [
            (str(first.id), ""),
            (str(second.id), ""),
            (None, "on"),
            (str(first.id), ""),
            (None, ""),
        ]
        assert len(pids) == 1
    finally:
        db.close()
