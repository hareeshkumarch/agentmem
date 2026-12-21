from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from agentmem_server.db.pool import Connection, Database
from agentmem_server.domain.models import ScopeRef
from agentmem_server.domain.reads import SearchRequest
from agentmem_server.embeddings.factory import build_embedder
from agentmem_server.retrieval.tokens import build_counter
from agentmem_server.services.reads import ReadService
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.log import WriteContext
from agentmem_server.store.scopes import Project, ensure_project

from .conftest import make_settings
from .helpers import remember


def count_projects(conn: Connection) -> int:
    row = conn.execute("SELECT count(*) AS n FROM projects").fetchone()
    assert row is not None
    return int(row["n"])


def runtime_with_readers(database_url: str, readers: int) -> Runtime:
    settings = make_settings(database_url, reader_pool_max_size=readers)
    db = Database(settings)
    db.open()
    return Runtime(
        db=db,
        settings=settings,
        embedder=build_embedder(settings.embedding),
        extractor=None,
        counter=build_counter(settings.retrieval.token_counter),
    )


def test_every_task_sees_the_snapshot_of_the_calling_transaction(runtime: Runtime):
    assert runtime.db.parallel_reads
    with runtime.db.snapshot(system=True) as conn:
        before = count_projects(conn)
        with runtime.db.transaction(system=True) as other:
            ensure_project(other, "late-" + uuid.uuid4().hex)
        seen = runtime.db.run_in_snapshot(conn, {name: count_projects for name in ["a", "b", "c", "d"]})
    assert seen == {"a": before, "b": before, "c": before, "d": before}
    with runtime.db.snapshot(system=True) as conn:
        assert count_projects(conn) == before + 1


def test_task_threads_are_not_the_calling_thread(runtime: Runtime):
    def thread_name(conn: Connection) -> str:
        return threading.current_thread().name

    with runtime.db.snapshot(system=True) as conn:
        names = runtime.db.run_in_snapshot(conn, {"first": thread_name, "second": thread_name})
    assert names["first"] == threading.current_thread().name
    assert names["second"].startswith("agentmem-reader")


def test_a_failing_task_raises_after_the_others_finish(runtime: Runtime):
    finished: list[str] = []

    def slow(conn: Connection) -> int:
        conn.execute("SELECT pg_sleep(0.2)")
        finished.append("slow")
        return 1

    def broken(conn: Connection) -> int:
        raise ValueError("channel failed")

    with pytest.raises(ValueError, match="channel failed"), runtime.db.snapshot(system=True) as conn:
        runtime.db.run_in_snapshot(conn, {"broken": broken, "slow": slow})
    assert finished == ["slow"]


def test_parallel_and_sequential_searches_return_the_same_hits(database_url: str, runtime: Runtime, project: Project):
    for city in ["Pune", "Chennai", "Delhi"]:
        remember(runtime, project, "visited", city, cardinality="many")
    remember(runtime, project, "lives_in", "Hyderabad")
    sequential = runtime_with_readers(database_url, 0)
    try:
        assert not sequential.db.parallel_reads
        for query in ["where does Hareesh live", "cities visited", "Delhi trip"]:
            request = SearchRequest(query=query, k=10)
            scope = ScopeRef(user="hareesh")
            parallel_hits = ReadService(runtime).search(project, scope, request, WriteContext()).hits
            sequential_hits = ReadService(sequential).search(project, scope, request, WriteContext()).hits
            assert [hit.fact.id for hit in parallel_hits] == [hit.fact.id for hit in sequential_hits]
    finally:
        sequential.db.close()


def test_many_concurrent_searches_share_a_small_reader_pool(database_url: str, runtime: Runtime, project: Project):
    remember(runtime, project, "lives_in", "Hyderabad")
    small = runtime_with_readers(database_url, 2)
    try:
        reads = ReadService(small)

        def search(index: int) -> int:
            response = reads.search(
                project,
                ScopeRef(user="hareesh"),
                SearchRequest(query=f"where does Hareesh live {index}"),
                WriteContext(),
            )
            return len(response.hits)

        with ThreadPoolExecutor(max_workers=16) as pool:
            counts = list(pool.map(search, range(48), timeout=60))
    finally:
        small.db.close()
    assert len(counts) == 48
    assert all(count >= 1 for count in counts)
