from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import pytest
from agentmem import Memory
from agentmem_server.db.pool import connect
from agentmem_server.domain.enums import OperationKind
from agentmem_server.domain.errors import ValidationFailedError
from agentmem_server.domain.models import ScopeRef
from agentmem_server.domain.reads import SearchRequest
from agentmem_server.services.changes import ChangeService
from agentmem_server.services.reads import ReadService
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.changes import Cursor
from agentmem_server.store.log import WriteContext, record_operation
from agentmem_server.store.scopes import Project, resolve_scope
from fastapi.testclient import TestClient

from .helpers import remember


def drain_once(service: ChangeService, project: Project, scope: ScopeRef | None, since: str, limit: int = 100):
    seen = []
    cursor = since
    while True:
        page = service.since(project, scope, cursor, limit)
        seen.extend(page.changes)
        cursor = page.cursor
        if not page.more:
            return seen, cursor


def drain(
    service: ChangeService,
    project: Project,
    scope: ScopeRef | None,
    since: str,
    limit: int = 100,
    *,
    until: Callable[[list[Any]], bool] = bool,
):
    deadline = time.monotonic() + 10
    while True:
        seen, cursor = drain_once(service, project, scope, since, limit)
        if until(seen) or time.monotonic() > deadline:
            return seen, cursor
        time.sleep(0.05)


def touching(*results: Any) -> Callable[[list[Any]], bool]:
    wanted = {fact.id for result in results for fact in result.facts}
    return lambda seen: wanted <= {fact_id for op in seen for fact_id in op.fact_ids}


def test_changes_since_a_version_list_new_writes_once(runtime: Runtime, project: Project):
    service = ChangeService(runtime)
    start = service.version()
    first = remember(runtime, project, "lives_in", "Pune")
    second = remember(runtime, project, "lives_in", "Chennai")
    seen, cursor = drain(service, project, None, start, until=touching(first, second))
    touched = {fact_id for op in seen for fact_id in op.fact_ids}
    assert {fact.id for fact in first.facts + second.facts} <= touched
    assert [op.seq for op in seen] == sorted({op.seq for op in seen})
    again, later = drain_once(service, project, None, cursor)
    assert again == []
    assert Cursor.decode(later) >= Cursor.decode(cursor)


def test_pages_have_no_gaps_or_repeats(runtime: Runtime, project: Project):
    service = ChangeService(runtime)
    start = service.version()
    written = [remember(runtime, project, "lives_in", city) for city in ["Pune", "Chennai", "Delhi", "Goa"]]
    whole, _ = drain(service, project, None, start, limit=100, until=touching(*written))
    paged, _ = drain(service, project, None, start, limit=1, until=lambda seen: len(seen) >= len(whole))
    assert [op.id for op in paged] == [op.id for op in whole]
    assert len(whole) >= 4


def test_scope_filter_hides_sibling_agents_but_keeps_shared_changes(runtime: Runtime, project: Project):
    service = ChangeService(runtime)
    start = service.version()
    tea = remember(runtime, project, "likes", "tea", scope=ScopeRef(user="hareesh", agent="a"), cardinality="many")
    coffee = remember(
        runtime, project, "likes", "coffee", scope=ScopeRef(user="hareesh", agent="b"), cardinality="many"
    )
    pune = remember(runtime, project, "lives_in", "Pune", scope=ScopeRef(user="hareesh"))
    seen, _ = drain(service, project, ScopeRef(user="hareesh", agent="a"), start, until=touching(tea, pune))
    with runtime.db.transaction(project.id) as conn:
        agent_a = resolve_scope(conn, project, ScopeRef(user="hareesh", agent="a"), create=False)
        agent_b = resolve_scope(conn, project, ScopeRef(user="hareesh", agent="b"), create=False)
        user = resolve_scope(conn, project, ScopeRef(user="hareesh"), create=False)
    scopes = {op.scope_id for op in seen}
    assert agent_a in scopes and user in scopes
    assert agent_b not in scopes
    everything, _ = drain(service, project, None, start, until=touching(tea, coffee, pune))
    assert agent_b in {op.scope_id for op in everything}


def test_a_slow_transaction_is_never_skipped(runtime: Runtime, project: Project):
    service = ChangeService(runtime)
    start = service.version()
    slow = connect(runtime.settings.database_url)
    try:
        with slow.transaction():
            slow_op = record_operation(
                slow,
                project_id=project.id,
                scope_id=None,
                kind=OperationKind.NOOP,
                rule="slow: still running",
                ctx=WriteContext(),
            )
            pune = remember(runtime, project, "lives_in", "Pune")
            seen, cursor = drain_once(service, project, None, start)
            assert all(op.id != slow_op for op in seen)
            assert seen == []
        after, _ = drain(
            service, project, None, cursor, until=lambda ops: touching(pune)(ops) and slow_op in {op.id for op in ops}
        )
    finally:
        slow.close()
    ids = [op.id for op in after]
    assert slow_op in ids
    assert any(op.rule.startswith("add") for op in after)


def test_search_reports_the_version_it_read(runtime: Runtime, project: Project):
    remember(runtime, project, "lives_in", "Pune")
    read = ReadService(runtime).search(project, ScopeRef(user="hareesh"), SearchRequest(query="Pune"), WriteContext())
    chennai = remember(runtime, project, "lives_in", "Chennai")
    seen, _ = drain(
        ChangeService(runtime), project, ScopeRef(user="hareesh"), read.memory_version, until=touching(chennai)
    )
    assert any("Chennai" in str(op.payload) or op.rule.startswith("supersede") for op in seen)


def test_bad_cursor_is_rejected(runtime: Runtime, project: Project):
    with pytest.raises(ValidationFailedError):
        ChangeService(runtime).since(project, None, "not-a-version", 10)


def test_sdk_reads_changes(client: TestClient, api_key: str):
    memory = Memory(api_key=api_key, user="hareesh", http_client=client)
    version = memory.memory_version()
    written = memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
    deadline = time.monotonic() + 10
    page = memory.changes(version)
    while not touching(written)(page.changes) and time.monotonic() < deadline:
        time.sleep(0.05)
        page = memory.changes(version)
    assert touching(written)(page.changes)
    assert not page.more
    assert memory.changes(page.cursor).changes == []
    bad = client.get("/v1/changes", params={"since": "x"}, headers={"Authorization": f"Bearer {api_key}"})
    assert bad.status_code == 422
