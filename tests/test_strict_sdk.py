from __future__ import annotations

import asyncio
import inspect
import json
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from email.utils import format_datetime
from typing import Any

import anyio
import httpx
import pytest
from agentmem import AgentMemError, AmbiguousEntityError, AsyncMemory, Memory, RetryPolicy, calls
from agentmem import __version__ as sdk_version
from agentmem.client import USER_AGENT
from agentmem.retry import _retry_after
from agentmem_mcp.server import Settings, build_server
from fastapi.testclient import TestClient

from mcp import Client

FAST = RetryPolicy(attempts=3, backoff_seconds=0.0, max_wait_seconds=0.0)
WRITE = {"facts": [], "changes": [], "episode_id": None, "skipped": [], "duplicate": False}


def _memory(handler: Callable[[httpx.Request], httpx.Response], **options: Any) -> tuple[Memory, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    client = httpx.Client(transport=httpx.MockTransport(record), base_url="http://test")
    return Memory(api_key="am_test", user="hareesh", http_client=client, retry=FAST, **options), seen


def _provider_error(retryable: bool | None) -> httpx.Response:
    error: dict[str, Any] = {"code": "provider_error", "message": "model declined"}
    if retryable is not None:
        error["retryable"] = retryable
    return httpx.Response(502, json={"error": error})


@pytest.mark.parametrize(("retryable", "calls_made"), [(False, 1), (None, 1), (True, 3)])
def test_provider_errors_are_retried_only_when_the_server_says_so(retryable, calls_made):
    memory, seen = _memory(lambda request: _provider_error(retryable))
    with pytest.raises(AgentMemError) as caught:
        memory.remember("I moved to Pune")
    assert len(seen) == calls_made
    assert caught.value.code == "provider_error"
    assert caught.value.retryable is retryable


@pytest.mark.parametrize("status", [502, 504])
def test_gateway_errors_without_json_are_retried(status):
    memory, seen = _memory(lambda request: httpx.Response(status, text="<html>bad gateway</html>"))
    with pytest.raises(AgentMemError) as caught:
        memory.memory_version()
    assert len(seen) == 3
    assert caught.value.code == "http_error"


def test_one_attempt_never_retries():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(503 if len(seen) > 5 else 502, text="down")

    client = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://test")
    memory = Memory(api_key="k", http_client=client, retry=RetryPolicy(attempts=1))
    with pytest.raises(AgentMemError):
        memory.memory_version()
    assert len(seen) == 1


def test_a_retried_write_keeps_its_idempotency_key():
    responses = [httpx.Response(504, text="timeout"), httpx.Response(200, json=WRITE)]
    memory, seen = _memory(lambda request: responses.pop(0))
    memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
    keys = [request.headers["Idempotency-Key"] for request in seen]
    assert len(keys) == 2 and keys[0] == keys[1]


def test_two_writes_never_share_an_idempotency_key():
    memory, seen = _memory(lambda request: httpx.Response(200, json=WRITE))
    for _ in range(3):
        memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
    assert len({request.headers["Idempotency-Key"] for request in seen}) == 3


@pytest.mark.parametrize(
    "body",
    [{"error": "boom"}, [1, 2], "plain", None, {"error": None}, {"error": {"code": 7}}, {"other": 1}],
)
def test_odd_error_bodies_still_raise_agentmem_errors(body):
    memory, _ = _memory(lambda request: httpx.Response(400, json=body))
    with pytest.raises(AgentMemError) as caught:
        memory.memory_version()
    assert caught.value.status_code == 400
    assert caught.value.code


def test_a_non_json_success_raises_a_clear_error():
    memory, _ = _memory(lambda request: httpx.Response(200, text="<html>welcome</html>"))
    with pytest.raises(AgentMemError) as caught:
        memory.memory_version()
    assert caught.value.code == "invalid_response"


def test_validation_details_reach_the_caller(memory: Memory):
    with pytest.raises(AgentMemError) as caught:
        memory.facts(limit=0)
    assert caught.value.details
    assert caught.value.details[0]["location"][-1] == "limit"


@pytest.mark.parametrize(
    ("header", "expected"),
    [("5", 5.0), ("0", 0.0), ("nan", None), ("inf", None), ("-3", None), ("soon", None)],
)
def test_retry_after_values(header, expected):
    assert _retry_after(httpx.Response(429, headers={"Retry-After": header})) == expected


def test_retry_after_as_a_date():
    later = datetime.now(UTC) + timedelta(seconds=40)
    waited = _retry_after(httpx.Response(429, headers={"Retry-After": format_datetime(later, usegmt=True)}))
    assert waited is not None and 30 <= waited <= 41


def test_retry_after_in_the_past_waits_nothing():
    earlier = datetime.now(UTC) - timedelta(minutes=5)
    assert _retry_after(httpx.Response(429, headers={"Retry-After": format_datetime(earlier, usegmt=True)})) == 0.0


def test_a_wait_is_capped_by_the_policy():
    policy = RetryPolicy(attempts=3, backoff_seconds=1.0, max_wait_seconds=2.0)
    assert policy.delay(0, httpx.Response(429, headers={"Retry-After": "600"})) == 2.0


def test_facts_with_dates_and_ids_in_a_batch_are_sent_as_json():
    memory, seen = _memory(lambda request: httpx.Response(200, json={"items": [], "applied": 0, "atomic": True}))
    entity_id = uuid.uuid4()
    memory.remember_facts(
        [
            {
                "subject": "Hareesh",
                "predicate": "lives_in",
                "object": {"entity_id": entity_id},
                "valid_from": datetime(2026, 1, 1, tzinfo=UTC),
            }
        ]
    )
    sent = json.loads(seen[0].content)["facts"][0]
    assert sent["object"]["entity_id"] == str(entity_id)
    assert sent["valid_from"] == "2026-01-01T00:00:00+00:00"


def test_a_naive_date_in_a_batch_is_refused_before_sending():
    memory, seen = _memory(lambda request: httpx.Response(200, json={}))
    with pytest.raises(ValueError, match="timezone"):
        memory.remember_facts([{"subject": "H", "predicate": "p", "valid_from": datetime(2026, 1, 1)}])
    assert seen == []


def test_metadata_with_dates_is_sent_as_json():
    memory, seen = _memory(lambda request: httpx.Response(200, json=WRITE))
    memory.remember("note", extract=False, metadata={"when": date(2026, 1, 2), "ids": (uuid.UUID(int=1),)})
    sent = json.loads(seen[0].content)["episode"]["metadata"]
    assert sent == {"when": "2026-01-02", "ids": [str(uuid.UUID(int=1))]}


@pytest.mark.parametrize("call", ["remember_fact", "correct"])
def test_a_naive_valid_from_is_refused_locally(call):
    memory, seen = _memory(lambda request: httpx.Response(200, json=WRITE))
    naive = datetime(2026, 1, 1)
    with pytest.raises(ValueError, match="timezone"):
        if call == "remember_fact":
            memory.remember_fact("H", "lives_in", entity="Pune", valid_from=naive)
        else:
            memory.correct(uuid.uuid4(), entity="Pune", valid_from=naive)
    assert seen == []


@pytest.mark.parametrize("field", ["user", "agent", "session"])
@pytest.mark.parametrize("blank", ["", "   "])
def test_a_blank_scope_part_is_refused(field, blank):
    with pytest.raises(ValueError, match="blank"):
        Memory(api_key="k", **{field: blank})


@pytest.mark.parametrize("run_id", ["team/a", "team?a", "a#b", "50%", "a b", "a/b/c"])
def test_run_ids_are_encoded_in_paths(memory: Memory, run_id: str):
    memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
    with memory.run(run_id) as run:
        run.search("where does Hareesh live")
    assert memory.step(run_id, 1).run_id == run_id


@pytest.mark.parametrize("run_id", ["ünï", "tab\there", "new\nline"])
def test_run_ids_that_cannot_travel_in_a_header_are_refused_locally(run_id: str):
    memory, seen = _memory(lambda request: httpx.Response(200, json={"memory_version": "1-0"}))
    with pytest.raises(ValueError, match="ASCII"), memory.run(run_id) as run:
        run.search("anything")
    assert seen == []


@pytest.mark.parametrize("poll", [0, -1])
def test_wait_for_job_refuses_a_poll_interval_that_would_spin(poll):
    memory, seen = _memory(lambda request: httpx.Response(200, json={}))
    with pytest.raises(ValueError, match="poll"):
        memory.wait_for_job(uuid.uuid4(), poll=poll)
    assert seen == []

    async def spin() -> None:
        async with AsyncMemory(api_key="k", http_client=httpx.AsyncClient(base_url="http://test")) as client:
            await client.wait_for_job(uuid.uuid4(), poll=poll)

    with pytest.raises(ValueError, match="poll"):
        asyncio.run(spin())


def test_requests_name_the_client_and_its_version():
    memory, seen = _memory(lambda request: httpx.Response(200, json={"memory_version": "1-0"}))
    memory.memory_version()
    assert seen[0].headers["User-Agent"] == USER_AGENT == f"agentmem-store/{sdk_version}"


def test_an_ambiguous_entity_is_an_agentmem_error():
    error = AmbiguousEntityError("two entities are named Sam")
    assert isinstance(error, AgentMemError) and isinstance(error, ValueError)
    assert error.code == "ambiguous_entity"


def test_forgetting_an_unknown_name_says_so(memory: Memory):
    with pytest.raises(AgentMemError) as caught:
        memory.forget(entity="Nobody At All")
    assert caught.value.code == "ambiguous_entity"


def test_forgetting_a_name_with_many_near_matches_still_finds_the_exact_one(memory: Memory):
    for index in range(60):
        memory.remember_fact(f"Isam {index}", "role", value="filler", cardinality="one")
    memory.remember_fact("Sam", "role", value="target", cardinality="one")
    report = memory.forget(entity="Sam", reason="asked")
    assert report.verified
    assert [fact.object.display for fact in memory.facts(predicate="role") if fact.subject.name == "Sam"] == []


def _public(cls: type) -> dict[str, inspect.Signature]:
    return {
        name: inspect.signature(member)
        for name, member in inspect.getmembers(cls, inspect.isfunction)
        if not name.startswith("_")
    }


def test_the_async_client_accepts_the_same_write_options_as_the_sync_client():
    sync, asynchronous = _public(Memory), _public(AsyncMemory)
    for name in ["correct", "retract", "remember_fact", "remember", "search", "context", "facts", "forget"]:
        assert set(sync[name].parameters) == set(asynchronous[name].parameters), name


def test_async_correct_and_retract_send_their_new_options():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=WRITE)

    async def scenario() -> None:
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://test")
        async with AsyncMemory(api_key="k", http_client=http) as client:
            await client.correct(
                uuid.uuid4(), entity="Pune", valid_from=datetime(2026, 2, 1, tzinfo=UTC), source_text="I said Pune"
            )
            await client.retract(uuid.uuid4(), reason="wrong", source_text="that was wrong")

    anyio.run(scenario)
    corrected = json.loads(seen[0].content)["correction"]
    retracted = json.loads(seen[1].content)["retraction"]
    assert corrected["valid_from"] == "2026-02-01T00:00:00+00:00" and corrected["source_text"] == "I said Pune"
    assert retracted["source_text"] == "that was wrong"


def test_correction_bodies_are_built_the_same_way_everywhere():
    body = calls.correction_body("Pune", None, None, None, "Hareesh lives in Pune", None, None)
    assert body == {"object": {"entity": "Pune"}, "statement": "Hareesh lives in Pune"}


def _payload(result: Any) -> dict[str, Any]:
    assert not result.is_error, result
    if result.structured_content is not None:
        return result.structured_content
    return json.loads(result.content[0].text)


def _text(result: Any) -> str:
    return " ".join(getattr(item, "text", "") for item in result.content)


def _mcp(client: TestClient, api_key: str, scenario: Callable[[Any], Any]) -> None:
    async def run() -> None:
        transport = httpx.ASGITransport(app=client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            settings = Settings(url="http://test", api_key=api_key, user="hareesh", agent="claude", session=None)
            async with Client(build_server(settings, http_client=http)) as mcp_client:
                await scenario(mcp_client)

    anyio.run(run)


def test_mcp_shows_the_error_code_and_message(client: TestClient, api_key: str):
    async def scenario(mcp_client: Any) -> None:
        result = await mcp_client.call_tool("memory_history", {"fact_id": str(uuid.uuid4())})
        assert result.is_error
        assert "not_found" in _text(result)

    _mcp(client, api_key, scenario)


def test_mcp_explains_a_naive_valid_from(client: TestClient, api_key: str):
    async def scenario(mcp_client: Any) -> None:
        result = await mcp_client.call_tool(
            "memory_remember_fact",
            {"subject": "Hareesh", "predicate": "lives_in", "entity": "Pune", "valid_from": "2026-01-01T00:00:00"},
        )
        assert result.is_error
        assert "timezone" in _text(result)

    _mcp(client, api_key, scenario)


def test_mcp_can_forget_by_entity_name(client: TestClient, api_key: str):
    async def scenario(mcp_client: Any) -> None:
        await mcp_client.call_tool(
            "memory_remember_fact",
            {"subject": "Priya", "predicate": "lives_in", "entity": "Chennai", "cardinality": "one"},
        )
        gone = _payload(await mcp_client.call_tool("memory_forget", {"entity": "Priya", "reason": "asked"}))
        assert gone["verified"] is True
        found = _payload(await mcp_client.call_tool("memory_search", {"query": "where does Priya live"}))
        assert found["facts"] == []

    _mcp(client, api_key, scenario)


def test_mcp_forget_by_an_unknown_name_is_a_readable_error(client: TestClient, api_key: str):
    async def scenario(mcp_client: Any) -> None:
        result = await mcp_client.call_tool("memory_forget", {"entity": "Nobody Here"})
        assert result.is_error
        assert "ambiguous_entity" in _text(result)

    _mcp(client, api_key, scenario)


def test_mcp_forget_needs_exactly_one_target(client: TestClient, api_key: str):
    async def scenario(mcp_client: Any) -> None:
        result = await mcp_client.call_tool("memory_forget", {"entity": "A", "text": "B"})
        assert result.is_error

    _mcp(client, api_key, scenario)


def test_mcp_erased_content_can_be_saved_again_when_allowed(client: TestClient, api_key: str):
    fact = {"subject": "Hareesh", "predicate": "phone", "value": "98480 22338", "cardinality": "one"}

    async def scenario(mcp_client: Any) -> None:
        await mcp_client.call_tool("memory_remember_fact", fact)
        await mcp_client.call_tool("memory_forget", {"text": "98480 22338", "reason": "private"})
        refused = await mcp_client.call_tool("memory_remember_fact", fact)
        assert refused.is_error and "erased_content" in _text(refused)
        allowed = _payload(await mcp_client.call_tool("memory_remember_fact", {**fact, "allow_erased": True}))
        assert allowed["facts"][0]["value"] == "98480 22338"

    _mcp(client, api_key, scenario)


def test_mcp_reports_a_replaced_value_as_superseded(client: TestClient, api_key: str):
    async def scenario(mcp_client: Any) -> None:
        base = {"subject": "Hareesh", "predicate": "works_at", "cardinality": "one"}
        await mcp_client.call_tool("memory_remember_fact", {**base, "entity": "Acme"})
        await mcp_client.call_tool("memory_remember_fact", {**base, "entity": "Globex"})
        found = _payload(await mcp_client.call_tool("memory_search", {"query": "where does Hareesh work"}))
        history = _payload(await mcp_client.call_tool("memory_history", {"fact_id": found["facts"][0]["id"]}))
        assert [version["status"] for version in history["versions"]].count("active") <= 1

    _mcp(client, api_key, scenario)


def test_the_personal_memory_example_reports_an_unknown_name_as_an_error(memory: Memory):
    from .test_examples import personal

    with pytest.raises(AgentMemError):
        personal.run(memory, ["forget", "Nobody At All"])
