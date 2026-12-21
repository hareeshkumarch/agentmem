from __future__ import annotations

import threading
import uuid

import pytest
from agentmem_server.domain.errors import NotFoundError
from agentmem_server.domain.models import ScopeRef
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.scopes import Project, ensure_project, resolve_scope, resolve_visible, visible_scope_ids


def _visible(runtime: Runtime, project: Project, ref: ScopeRef, *, create: bool) -> list[uuid.UUID]:
    with runtime.db.transaction(project.id) as conn:
        return resolve_visible(conn, project, ref, create=create)


def test_the_project_scope_is_its_own_path(runtime: Runtime, project: Project):
    assert _visible(runtime, project, ScopeRef(), create=False) == [project.root_scope_id]


def test_a_new_path_is_created_and_matches_its_ancestors(runtime: Runtime, project: Project):
    ref = ScopeRef(user="asha", agent="planner", session="s-1")
    created = _visible(runtime, project, ref, create=True)
    assert len(created) == 4 and created[-1] == project.root_scope_id
    with runtime.db.transaction(project.id) as conn:
        assert visible_scope_ids(conn, created[0]) == created
        assert resolve_scope(conn, project, ref, create=False) == created[0]
    assert _visible(runtime, project, ref, create=False) == created


def test_a_partly_existing_path_is_completed(runtime: Runtime, project: Project):
    user = _visible(runtime, project, ScopeRef(user="asha"), create=True)
    deeper = _visible(runtime, project, ScopeRef(user="asha", session="s-2"), create=True)
    assert deeper[1:] == user
    assert len(deeper) == 3


def test_missing_segments_are_not_created_on_reads(runtime: Runtime, project: Project):
    _visible(runtime, project, ScopeRef(user="asha"), create=True)
    with pytest.raises(NotFoundError, match="agent='ghost'"):
        _visible(runtime, project, ScopeRef(user="asha", agent="ghost"), create=False)
    with pytest.raises(NotFoundError, match="user='nobody'"):
        _visible(runtime, project, ScopeRef(user="nobody", agent="ghost"), create=False)
    with runtime.db.transaction(project.id) as conn:
        rows = conn.execute("SELECT name FROM scopes WHERE project_id = %s", (project.id,)).fetchall()
    assert sorted(row["name"] for row in rows) == ["asha", project.name]


def test_same_names_in_other_branches_and_projects_stay_apart(runtime: Runtime, project: Project):
    first = _visible(runtime, project, ScopeRef(user="asha", agent="planner"), create=True)
    second = _visible(runtime, project, ScopeRef(user="ravi", agent="planner"), create=True)
    with runtime.db.transaction(system=True) as conn:
        other = ensure_project(conn, "other-" + uuid.uuid4().hex)
    third = _visible(runtime, other, ScopeRef(user="asha", agent="planner"), create=True)
    assert len({first[0], second[0], third[0]}) == 3
    assert third[-1] == other.root_scope_id


def test_concurrent_creation_yields_one_scope(runtime: Runtime, project: Project):
    ref = ScopeRef(user="race", agent="a", session="s")
    found: list[list[uuid.UUID]] = []
    lock = threading.Lock()
    start = threading.Barrier(6)

    def worker() -> None:
        start.wait()
        path = _visible(runtime, project, ref, create=True)
        with lock:
            found.append(path)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(found) == 6
    assert all(path == found[0] for path in found)
