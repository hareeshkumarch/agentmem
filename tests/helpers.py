from __future__ import annotations

from datetime import datetime

from agentmem_server.domain.enums import Cardinality, ValueType
from agentmem_server.domain.inputs import FactInput, ObjectInput
from agentmem_server.domain.models import FactView, ScopeRef, TimeFilter, WriteResult
from agentmem_server.extraction.base import ExtractedClaim, ExtractionRequest
from agentmem_server.services.indexing import index_spec
from agentmem_server.services.runtime import Runtime
from agentmem_server.services.writes import WriteService
from agentmem_server.store import facts as fact_store
from agentmem_server.store.log import WriteContext
from agentmem_server.store.scopes import Project, resolve_scope, visible_scope_ids
from agentmem_server.store.vector_index import FACT_VECTORS, IndexSpec, VectorTable

USER = ScopeRef(user="hareesh")


def remember(
    runtime: Runtime,
    project: Project,
    predicate: str,
    entity: str | None = None,
    *,
    value: str | float | bool | None = None,
    subject: str = "Hareesh",
    start: datetime | None = None,
    cardinality: Cardinality | None = Cardinality.ONE,
    scope: ScopeRef = USER,
    ctx: WriteContext | None = None,
    negate: bool = False,
    **extra: object,
) -> WriteResult:
    obj = None
    if entity is not None:
        obj = ObjectInput(entity=entity)
    elif value is not None:
        obj = ObjectInput(value=value)
    data = FactInput.model_validate(
        {
            "subject": subject,
            "predicate": predicate,
            "object": obj,
            "valid_from": start,
            "cardinality": cardinality,
            "negate": negate,
            **extra,
        }
    )
    return WriteService(runtime).remember(project, scope, data, ctx or WriteContext())


def current(
    runtime: Runtime, project: Project, predicate: str, time: TimeFilter | None = None, scope: ScopeRef = USER
) -> list[FactView]:
    with runtime.db.connection(project.id) as conn:
        visible = visible_scope_ids(conn, resolve_scope(conn, project, scope, create=True))
        facts = fact_store.query_facts(
            conn,
            visible,
            time or TimeFilter(),
            entity_id=None,
            predicate=predicate,
            statuses=None,
            limit=1000,
            offset=0,
        )
        conn.commit()
    return facts


def displays(facts: list[FactView]) -> list[str]:
    return sorted(fact.object.display for fact in facts)


def db_now(runtime: Runtime) -> datetime:
    with runtime.db.connection(system=True) as conn:
        row = conn.execute("SELECT clock_timestamp() AS now").fetchone()
        conn.rollback()
    assert row is not None
    value: datetime = row["now"]
    return value


class ScriptedExtractor:
    def __init__(self) -> None:
        self.script: dict[str, list[ExtractedClaim]] = {}
        self.requests: list[ExtractionRequest] = []

    @property
    def version(self) -> str:
        return "scripted-test/1"

    def extract(self, request: ExtractionRequest) -> list[ExtractedClaim]:
        self.requests.append(request)
        return self.script.get(request.content, [])


def claim(subject: str, predicate: str, obj: str, statement: str, evidence: str, **extra: object) -> ExtractedClaim:
    return ExtractedClaim.model_validate(
        {
            "subject": subject,
            "predicate": predicate,
            "cardinality": Cardinality.ONE,
            "object_entity": obj,
            "value_type": ValueType.ENTITY,
            "statement": statement,
            "confidence": 0.9,
            "evidence": evidence,
            **extra,
        }
    )


def built_spec(runtime: Runtime, vectors: VectorTable = FACT_VECTORS) -> IndexSpec:
    shape = runtime.vector_indexes.shape_for(runtime.embedder.model_id, vectors)
    if shape is None:
        raise AssertionError("the vector index is not ready")
    return index_spec(runtime, vectors, shape.precision)
