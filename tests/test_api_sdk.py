from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime

import httpx
import pytest
from agentmem import AgentMemError, AsyncMemory, Memory
from agentmem_server.api.app import create_app
from agentmem_server.db.pool import Database
from agentmem_server.domain.enums import Cardinality, Polarity, TimePrecision, ValueType
from agentmem_server.embeddings.factory import build_embedder
from agentmem_server.extraction.base import ExtractedClaim, ExtractionRequest
from agentmem_server.retrieval.tokens import build_counter
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.keys import issue_key
from agentmem_server.store.scopes import ensure_project
from fastapi.testclient import TestClient

from .conftest import make_settings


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


@pytest.fixture
def extractor() -> ScriptedExtractor:
    return ScriptedExtractor()


@pytest.fixture
def client(database_url: str, extractor: ScriptedExtractor) -> Iterator[TestClient]:
    settings = make_settings(database_url)
    runtime = Runtime(
        db=Database(settings),
        settings=settings,
        embedder=build_embedder(settings.embedding),
        extractor=extractor,
        counter=build_counter(settings.retrieval.token_counter),
    )
    with TestClient(create_app(runtime)) as test_client:
        yield test_client


@pytest.fixture
def api_key(runtime: Runtime) -> str:
    with runtime.db.transaction() as conn:
        project = ensure_project(conn, "api-" + datetime.now(UTC).isoformat())
        return issue_key(conn, project.id, "test")


@pytest.fixture
def memory(client: TestClient, api_key: str) -> Memory:
    return Memory(api_key=api_key, user="hareesh", agent="support-bot", http_client=client)


def test_requests_need_a_valid_key(client: TestClient):
    assert client.get("/v1/facts").status_code == 401
    response = client.get("/v1/facts", headers={"Authorization": "Bearer nope"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


def test_health(client: TestClient):
    assert client.get("/health").json() == {"status": "ok"}


def test_plan_demo_flow_through_sdk(memory: Memory, extractor: ScriptedExtractor):
    moved = "I moved from Pune to Hyderabad on 2 December."
    extractor.script[moved] = [
        claim("Hareesh", "lives_in", "Pune", "Hareesh lived in Pune.", "Pune"),
        claim(
            "Hareesh",
            "lives_in",
            "Hyderabad",
            "Hareesh lives in Hyderabad.",
            "moved from Pune to Hyderabad",
            valid_from="2026-12-02",
            valid_from_precision=TimePrecision.DAY,
        ),
    ]
    with memory.run("demo-run") as run:
        written = run.remember(moved, author="Hareesh", occurred_at=datetime(2026, 12, 9, tzinfo=UTC))
        assert [change.rule for change in written.changes] == ["add", "supersede"]
        ctx = run.context("Where does Hareesh live?", token_budget=800)
        assert "Hyderabad" in ctx.text and "changed from Pune" in ctx.text
        assert run.step == 2
    request = extractor.requests[0]
    assert request.author == "Hareesh" and request.occurred_at == datetime(2026, 12, 9, tzinfo=UTC)
    past = memory.search("where does Hareesh live", as_of=datetime(2026, 11, 1, tzinfo=UTC))
    assert [hit.fact.object.display for hit in past if hit.fact.predicate == "lives_in"] == ["Pune"]
    step = memory.step("demo-run", 2)
    assert step.reads and step.reads[0].facts
    hyderabad = next(fact for fact in memory.facts(predicate="lives_in"))
    provenance = memory.history(hyderabad.id)
    assert provenance.sources[0].excerpt == "moved from Pune to Hyderabad"


def test_duplicate_episode_is_skipped(memory: Memory, extractor: ScriptedExtractor):
    text = "I work at Express Analytics."
    extractor.script[text] = [
        claim("Hareesh", "works_at", "Express Analytics", "Hareesh works at Express Analytics.", text)
    ]
    first = memory.remember(text, author="Hareesh")
    second = memory.remember(text, author="Hareesh")
    assert not first.duplicate and second.duplicate
    assert second.episode_id == first.episode_id
    assert len(extractor.requests) == 1


def test_low_confidence_and_bad_claims_are_reported(memory: Memory, extractor: ScriptedExtractor):
    text = "Maybe I'll learn Rust someday, not sure."
    extractor.script[text] = [
        claim("Hareesh", "learning", "Rust", "Hareesh is learning Rust.", "learn Rust", confidence=0.2),
        claim("Hareesh", "!!!", "Rust", "x", "x"),
        claim(
            "Hareesh",
            "started_on",
            "x",
            "Hareesh started.",
            "",
            valid_from="not a date",
            value_type=ValueType.STRING,
            object_entity=None,
            object_value="job",
        ),
    ]
    result = memory.remember(text, author="Hareesh")
    assert len(result.skipped) == 3
    assert [change.rule for change in result.changes] == ["add"]
    assert result.facts[0].valid_from is None


def test_negation_and_correction_through_extraction(memory: Memory, extractor: ScriptedExtractor):
    memory.remember_fact("Hareesh", "works_at", entity="Acme", cardinality="one", source_kind="user_message")
    quit_text = "I don't work at Acme anymore."
    extractor.script[quit_text] = [
        claim("Hareesh", "works_at", "Acme", "Hareesh no longer works at Acme.", quit_text, polarity=Polarity.NEGATE)
    ]
    assert [change.rule for change in memory.remember(quit_text).changes] == ["close"]
    memory.remember_fact("Hareesh", "city", value="Pune", cardinality="one", source_kind="user_message")
    fix = "Sorry, I said Pune earlier but my city is Hyderabad."
    extractor.script[fix] = [
        claim(
            "Hareesh",
            "city",
            "x",
            "Hareesh's city is Hyderabad.",
            "my city is Hyderabad",
            value_type=ValueType.STRING,
            object_entity=None,
            object_value="Hyderabad",
            replaces_value="Pune",
        )
    ]
    assert [change.rule for change in memory.remember(fix).changes] == ["correct"]
    assert [fact.object.display for fact in memory.facts(predicate="city")] == ["Hyderabad"]


def test_extraction_needs_a_provider(client: TestClient, api_key: str):
    client.app.state.services.runtime.extractor = None
    memory = Memory(api_key=api_key, user="u", http_client=client)
    with pytest.raises(AgentMemError) as error:
        memory.remember("hello")
    assert error.value.status_code == 503
    stored = memory.remember("hello", extract=False)
    assert stored.episode_id is not None and not stored.changes


def test_forget_by_entity_name_with_report(memory: Memory):
    memory.remember_fact("Hareesh", "home_address", entity="12 Baker Street", cardinality="one")
    memory.remember_fact("Hareesh", "lives_in", entity="Hyderabad", cardinality="one")
    preview = memory.preview_forget(entity="12 baker street")
    assert len(preview.facts) == 1
    report = memory.forget(entity="12 Baker Street", reason="user asked")
    assert report.verified
    assert [fact.predicate for fact in memory.facts()] == ["lives_in"]


def test_validation_errors_are_structured(memory: Memory, client: TestClient, api_key: str):
    with pytest.raises(AgentMemError) as error:
        memory.remember_fact("Hareesh", "mystery", value="x")
    assert error.value.status_code == 422 and error.value.code == "validation_failed"
    response = client.post(
        "/v1/facts",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"fact": {"subject": "a", "predicate": "p", "object": {"entity": "x", "value": "y"}}},
    )
    assert response.status_code == 422
    bad_step = client.post(
        "/v1/search",
        headers={"Authorization": f"Bearer {api_key}", "X-Agentmem-Step": "two"},
        json={"query": "x"},
    )
    assert bad_step.status_code == 422


def test_predicates_and_operations(memory: Memory, client: TestClient, api_key: str):
    memory.register_predicate("current_project", "many", ttl_seconds=30 * 86400, description="what they work on")
    memory.remember_fact("Hareesh", "current_project", value="agentmem")
    headers = {"Authorization": f"Bearer {api_key}"}
    names = [item["name"] for item in client.get("/v1/predicates", headers=headers).json()]
    assert names == ["current_project"]
    assert memory.operations(limit=5)
    scopes = client.get("/v1/scopes", headers=headers).json()
    assert [scope["kind"] for scope in scopes] == ["project", "user", "agent"]
    info = client.get("/v1/project", headers=headers).json()
    assert info["embedding_model"].startswith("hashing:")


def test_async_client(client: TestClient, api_key: str):
    import anyio

    async def scenario() -> None:
        transport = httpx.ASGITransport(app=client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            memory = AsyncMemory(api_key=api_key, user="async-user", http_client=http)
            async with memory.run("async-run") as run:
                await run.remember_fact("Ada", "lives_in", entity="London", cardinality="one")
                hits = await run.search("Where does Ada live?")
                assert hits[0].fact.object.display == "London"
                assert run.step == 2
            report = await memory.forget(fact_id=hits[0].fact.id)
            assert report.verified

    anyio.run(scenario)


def test_erased_content_is_not_re_extracted(memory: Memory, extractor: ScriptedExtractor):
    first = "My home address is 12 Baker Street."
    again = "Reminder: home address 12 Baker Street."
    address = claim(
        "Hareesh",
        "home_address",
        "x",
        "Hareesh's home address is 12 Baker Street.",
        "12 Baker Street",
        value_type=ValueType.STRING,
        object_entity=None,
        object_value="12 Baker Street",
    )
    extractor.script[first] = [address]
    extractor.script[again] = [address]
    stored = memory.remember(first, author="Hareesh")
    fact_id = stored.changes[0].result_fact_id
    assert memory.forget(fact_id=fact_id).verified
    with pytest.raises(AgentMemError) as error:
        memory.remember(first, author="Hareesh")
    assert error.value.status_code == 409 and error.value.code == "erased_content"
    result = memory.remember(again, author="Hareesh")
    assert result.changes == [] and "erased" in result.skipped[0]
    assert memory.facts(predicate="home_address", include_history=True) == []


def test_sdk_merge_and_split(memory: Memory):
    memory.remember_fact("Priya", "lives_in", entity="Pune", cardinality="one")
    memory.remember_fact("Priyanka", "works_at", entity="Acme", cardinality="one")
    [pair] = memory.possible_duplicates()
    merged = memory.merge_entities(pair.entity.id, into=pair.candidate.id)
    assert merged.moved_facts == 1
    assert memory.possible_duplicates() == []
    split = memory.split_merge(merged.operation_id)
    assert split.restored.id == pair.entity.id


def test_inferred_claims_are_held_not_applied(memory: Memory, extractor: ScriptedExtractor):
    memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one", source_kind="user_message")
    hint = "Booked my usual Hyderabad cab again today."
    extractor.script[hint] = [
        claim("Hareesh", "lives_in", "Hyderabad", "Hareesh probably lives in Hyderabad.", hint, origin="inferred")
    ]
    result = memory.remember(hint, author="Hareesh")
    assert [change.rule for change in result.changes] == ["hold"]
    facts = memory.facts(predicate="lives_in")
    assert {(fact.object.display, fact.status, fact.origin) for fact in facts} == {
        ("Pune", "asserted", "stated"),
        ("Hyderabad", "contested", "inferred"),
    }
