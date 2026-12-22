from __future__ import annotations

import threading
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from agentmem_server.db.pool import Database
from agentmem_server.domain.errors import AgentMemError
from agentmem_server.domain.inputs import CorrectionInput, ObjectInput, RetractionInput
from agentmem_server.domain.models import TimeFilter
from agentmem_server.domain.reads import SearchRequest
from agentmem_server.embeddings.factory import build_embedder
from agentmem_server.retrieval.tokens import build_counter
from agentmem_server.services.entities import EntityService
from agentmem_server.services.reads import ReadService
from agentmem_server.services.runtime import Runtime
from agentmem_server.services.writes import WriteService
from agentmem_server.store.log import WriteContext
from agentmem_server.store.scopes import Project, ensure_project

from .conftest import make_settings
from .helpers import USER, current, displays, remember

WORKERS = 16


@pytest.fixture(scope="module")
def wide_runtime(database_url: str) -> Iterator[Runtime]:
    settings = make_settings(database_url, pool_min_size=2, pool_max_size=WORKERS + 4)
    db = Database(settings)
    db.open()
    yield Runtime(
        db=db,
        settings=settings,
        embedder=build_embedder(settings.embedding),
        extractor=None,
        counter=build_counter(settings.retrieval.token_counter),
    )
    db.close()


@pytest.fixture
def fresh(wide_runtime: Runtime) -> Project:
    with wide_runtime.db.transaction(system=True) as conn:
        return ensure_project(conn, "concurrency-" + uuid.uuid4().hex)


def together(tasks: list[Callable[[], Any]]) -> list[Any]:
    gate = threading.Barrier(len(tasks))

    def run(task: Callable[[], Any]) -> Any:
        gate.wait()
        try:
            return task()
        except AgentMemError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
        return list(pool.map(run, tasks))


def open_rows(runtime: Runtime, project: Project, predicate: str) -> list[dict[str, Any]]:
    with runtime.db.read(project.id) as conn:
        return conn.execute(
            "SELECT f.id, f.status, f.object_entity_id FROM facts f JOIN scopes s ON s.id = f.scope_id "
            "WHERE s.project_id = %s AND f.predicate = %s AND f.superseded_at IS NULL "
            "AND f.status = 'asserted' AND f.valid_to IS NULL",
            (project.id, predicate),
        ).fetchall()


def all_objects(runtime: Runtime, project: Project, predicate: str) -> set[str]:
    with runtime.db.read(project.id) as conn:
        rows = conn.execute(
            "SELECT DISTINCT e.name FROM facts f JOIN scopes s ON s.id = f.scope_id "
            "JOIN entities e ON e.id = f.object_entity_id WHERE s.project_id = %s AND f.predicate = %s",
            (project.id, predicate),
        ).fetchall()
    return {row["name"] for row in rows}


def test_parallel_writes_to_one_slot_keep_exactly_one_current_value(wide_runtime: Runtime, fresh: Project):
    cities = [f"City {index}" for index in range(WORKERS)]
    results = together([lambda city=city: remember(wide_runtime, fresh, "lives_in", city) for city in cities])
    assert [type(result).__name__ for result in results] == ["WriteResult"] * WORKERS
    assert len(open_rows(wide_runtime, fresh, "lives_in")) == 1
    assert len(current(wide_runtime, fresh, "lives_in")) == 1
    assert all_objects(wide_runtime, fresh, "lives_in") == set(cities)
    history = current(wide_runtime, fresh, "lives_in", TimeFilter(include_history=True))
    assert set(displays(history)) == set(cities)


def test_parallel_first_use_creates_one_entity_one_predicate_and_one_fact(wide_runtime: Runtime, fresh: Project):
    results = together(
        [lambda: remember(wide_runtime, fresh, "employer", "Acme", subject="Priya") for _ in range(WORKERS)]
    )
    assert [type(result).__name__ for result in results] == ["WriteResult"] * WORKERS
    with wide_runtime.db.read(system=True) as conn:
        entities = conn.execute(
            "SELECT e.name, count(*) AS copies FROM entities e JOIN scopes s ON s.id = e.scope_id "
            "WHERE s.project_id = %s GROUP BY e.name ORDER BY e.name",
            (fresh.id,),
        ).fetchall()
        predicates = conn.execute(
            "SELECT count(*) AS n FROM predicates WHERE project_id = %s AND name = 'employer'", (fresh.id,)
        ).fetchone()
    assert [(row["name"], row["copies"]) for row in entities] == [("Acme", 1), ("Priya", 1)]
    assert predicates is not None
    assert predicates["n"] == 1
    facts = current(wide_runtime, fresh, "employer")
    assert len(facts) == 1
    assert facts[0].reinforcement_count == WORKERS - 1


def test_parallel_corrections_retractions_and_writes_stay_consistent(wide_runtime: Runtime, fresh: Project):
    seed = remember(wide_runtime, fresh, "lives_in", "Hyderabad").facts[0]
    writes = WriteService(wide_runtime)
    ctx = WriteContext()
    tasks: list[Callable[[], Any]] = []
    for index in range(5):
        tasks.append(
            lambda index=index: writes.correct(
                fresh, USER, seed.id, CorrectionInput(object=ObjectInput(entity=f"Correction {index}")), ctx
            )
        )
        tasks.append(lambda: writes.retract(fresh, USER, seed.id, RetractionInput(reason="moved"), ctx))
        tasks.append(lambda index=index: remember(wide_runtime, fresh, "lives_in", f"Fresh {index}"))
    results = together(tasks)
    unexpected = [result for result in results if isinstance(result, Exception) and result.status_code >= 500]
    assert unexpected == []
    assert len(open_rows(wide_runtime, fresh, "lives_in")) <= 1
    with wide_runtime.db.read(system=True) as conn:
        overlaps = conn.execute(
            "SELECT count(*) AS n FROM facts a JOIN facts b ON a.scope_id = b.scope_id "
            "AND a.subject_id = b.subject_id AND a.predicate = b.predicate AND a.id < b.id "
            "JOIN scopes s ON s.id = a.scope_id "
            "WHERE s.project_id = %s AND a.predicate = 'lives_in' "
            "AND a.status = 'asserted' AND b.status = 'asserted' "
            "AND a.superseded_at IS NULL AND b.superseded_at IS NULL "
            "AND tstzrange(a.valid_from, a.valid_to) && tstzrange(b.valid_from, b.valid_to)",
            (fresh.id,),
        ).fetchone()
    assert overlaps is not None
    assert overlaps["n"] == 0


def test_reads_during_writes_never_see_two_current_values(wide_runtime: Runtime, fresh: Project):
    remember(wide_runtime, fresh, "lives_in", "Start")
    reads = ReadService(wide_runtime)
    stop = threading.Event()
    seen: list[int] = []

    def reader() -> None:
        while not stop.is_set():
            response = reads.search(fresh, USER, SearchRequest(query="where does Hareesh live", k=20), WriteContext())
            seen.append(sum(1 for hit in response.hits if hit.fact.predicate == "lives_in"))

    with ThreadPoolExecutor(max_workers=4) as pool:
        readers = [pool.submit(reader) for _ in range(3)]
        try:
            together(
                [lambda index=index: remember(wide_runtime, fresh, "lives_in", f"Town {index}") for index in range(8)]
            )
        finally:
            stop.set()
        for future in readers:
            future.result()
    assert seen
    assert max(seen) == 1


def entity_ids(runtime: Runtime, project: Project) -> dict[str, uuid.UUID]:
    with runtime.db.read(project.id) as conn:
        rows = conn.execute("SELECT id, name FROM entities WHERE project_id = %s", (project.id,)).fetchall()
    return {row["name"]: row["id"] for row in rows}


def facts_on_merged_entities(runtime: Runtime, project: Project) -> int:
    with runtime.db.read(project.id) as conn:
        row = conn.execute(
            "SELECT count(*) AS n FROM facts f JOIN entities e ON e.id IN (f.subject_id, f.object_entity_id) "
            "WHERE e.project_id = %s AND e.merged_into IS NOT NULL",
            (project.id,),
        ).fetchone()
    assert row is not None
    return int(row["n"])


def test_opposite_merges_at_once_keep_one_entity(wide_runtime: Runtime, fresh: Project):
    remember(wide_runtime, fresh, "likes", "Bob", subject="Alice")
    remember(wide_runtime, fresh, "admires", "Carl", subject="Alicia")
    ids = entity_ids(wide_runtime, fresh)
    entities = EntityService(wide_runtime)
    outcomes = together(
        [
            lambda: entities.merge(fresh, USER, ids["Alice"], ids["Alicia"], WriteContext()),
            lambda: entities.merge(fresh, USER, ids["Alicia"], ids["Alice"], WriteContext()),
        ]
    )
    assert sorted(type(outcome).__name__ for outcome in outcomes) == ["MergeResult", "NotFoundError"]
    with wide_runtime.db.read(fresh.id) as conn:
        merged = conn.execute(
            "SELECT count(*) AS n FROM entities WHERE project_id = %s AND name IN ('Alice', 'Alicia') "
            "AND merged_into IS NULL",
            (fresh.id,),
        ).fetchone()
    assert merged is not None and merged["n"] == 1
    assert facts_on_merged_entities(wide_runtime, fresh) == 0


def test_writes_during_a_merge_land_on_the_surviving_entity(wide_runtime: Runtime, fresh: Project):
    remember(wide_runtime, fresh, "likes", "Bob", subject="Dana")
    remember(wide_runtime, fresh, "admires", "Carl", subject="Danae")
    ids = entity_ids(wide_runtime, fresh)
    entities = EntityService(wide_runtime)
    tasks: list[Callable[[], Any]] = [lambda: entities.merge(fresh, USER, ids["Dana"], ids["Danae"], WriteContext())]
    tasks += [
        lambda index=index: remember(wide_runtime, fresh, f"trait_{index}", f"Value {index}", subject="Dana")
        for index in range(WORKERS - 1)
    ]
    outcomes = together(tasks)
    assert not [outcome for outcome in outcomes if isinstance(outcome, AgentMemError)]
    assert facts_on_merged_entities(wide_runtime, fresh) == 0
