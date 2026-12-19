from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest
from agentmem import AgentMemError, Memory
from agentmem_server.domain.errors import ValidationFailedError
from agentmem_server.domain.inputs import FactInput
from agentmem_server.services.runtime import Runtime
from agentmem_server.services.writes import WriteService
from agentmem_server.store.log import WriteContext
from agentmem_server.store.scopes import Project
from fastapi.testclient import TestClient

from .helpers import USER, current, displays


def fact(predicate: str, entity: str, subject: str = "Hareesh", **extra: object) -> FactInput:
    return FactInput.model_validate(
        {"subject": subject, "predicate": predicate, "cardinality": "one", "object": {"entity": entity}, **extra}
    )


def test_atomic_batch_writes_everything(runtime: Runtime, project: Project):
    result = WriteService(runtime).remember_many(
        project, USER, [fact("lives_in", "Pune"), fact("works_at", "Acme")], WriteContext(), atomic=True
    )
    assert result.applied == 2 and [item.index for item in result.items] == [0, 1]
    assert displays(current(runtime, project, "lives_in")) == ["Pune"]
    assert displays(current(runtime, project, "works_at")) == ["Acme"]


def test_atomic_batch_writes_nothing_when_one_fact_fails(runtime: Runtime, project: Project):
    bad = FactInput.model_validate({"subject": "Hareesh", "predicate": "never_declared", "object": {"entity": "X"}})
    with pytest.raises(ValidationFailedError, match="fact 1 failed"):
        WriteService(runtime).remember_many(project, USER, [fact("lives_in", "Pune"), bad], WriteContext(), atomic=True)
    assert current(runtime, project, "lives_in") == []


def test_non_atomic_batch_reports_each_item(runtime: Runtime, project: Project):
    bad = FactInput.model_validate({"subject": "Hareesh", "predicate": "never_declared", "object": {"entity": "X"}})
    result = WriteService(runtime).remember_many(
        project, USER, [fact("lives_in", "Pune"), bad, fact("works_at", "Acme")], WriteContext(), atomic=False
    )
    assert result.applied == 2
    assert [item.ok for item in result.items] == [True, False, True]
    assert result.items[1].error_code == "validation_failed"
    assert displays(current(runtime, project, "works_at")) == ["Acme"]


def test_batch_size_is_limited(runtime: Runtime, project: Project):
    small = Runtime(
        db=runtime.db,
        settings=runtime.settings.model_copy(update={"batch_max_items": 2}),
        embedder=runtime.embedder,
        extractor=None,
        counter=runtime.counter,
    )
    with pytest.raises(ValidationFailedError, match="at most 2"):
        WriteService(small).remember_many(
            project, USER, [fact("a", "x"), fact("b", "y"), fact("c", "z")], WriteContext(), atomic=True
        )


def test_overlapping_batches_in_parallel_stay_consistent(runtime: Runtime, project: Project):
    people = [f"Person {index}" for index in range(6)]

    def batch(offset: int) -> object:
        items = [fact("lives_in", f"Town {offset}", subject=name) for name in people[offset:] + people[:offset]]
        try:
            return WriteService(runtime).remember_many(project, USER, items, WriteContext(), atomic=True)
        except AgentMemError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(batch, range(6)))
    assert all(getattr(result, "applied", None) == 6 for result in results)
    facts = current(runtime, project, "lives_in")
    assert len(facts) == len(people)


def test_sdk_batch(client: TestClient, api_key: str):
    memory = Memory(api_key=api_key, user="hareesh", http_client=client)
    result = memory.remember_facts(
        [
            {"subject": "Hareesh", "predicate": "lives_in", "cardinality": "one", "object": {"entity": "Pune"}},
            {"subject": "Hareesh", "predicate": "nope", "object": {"entity": "X"}},
        ],
        atomic=False,
    )
    assert result.applied == 1
    assert [item.ok for item in result.items] == [True, False]
    with pytest.raises(AgentMemError) as failed:
        memory.remember_facts([{"subject": "Hareesh", "predicate": "nope", "object": {"entity": "X"}}])
    assert failed.value.status_code == 422
