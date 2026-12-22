from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from agentmem_server.config import EmbeddingSettings, ExtractionSettings
from agentmem_server.domain.enums import Cardinality, EpisodeKind, ValueType
from agentmem_server.domain.errors import ProviderError, ProviderNotConfiguredError
from agentmem_server.embeddings.factory import build_embedder
from agentmem_server.extraction.anthropic_provider import AnthropicExtractor
from agentmem_server.extraction.base import ExtractionRequest, KnownEntity, KnownPredicate, RelatedFact
from agentmem_server.extraction.openai_compatible import OpenAICompatibleExtractor
from agentmem_server.extraction.prompt import EXTRACTOR_RULES
from pydantic import SecretStr


@dataclass
class Recorded:
    path: str
    headers: dict[str, str]
    body: dict[str, Any]


@dataclass
class FakeModelServer:
    replies: list[tuple[int, dict[str, Any]]] = field(default_factory=list)
    requests: list[Recorded] = field(default_factory=list)
    url: str = ""


@pytest.fixture
def model_server() -> Iterator[FakeModelServer]:
    state = FakeModelServer()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("content-length", "0"))
            body = json.loads(self.rfile.read(length) or b"{}")
            state.requests.append(Recorded(self.path, {k.lower(): v for k, v in self.headers.items()}, body))
            status, payload = state.replies.pop(0)
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    state.url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()


def request() -> ExtractionRequest:
    return ExtractionRequest(
        content="I moved to Lisbon last month and joined Acme as a designer.",
        kind=EpisodeKind.USER_MESSAGE,
        author="Ana",
        occurred_at=datetime(2026, 3, 10, tzinfo=UTC),
        related_facts=[
            RelatedFact(
                subject="Ana",
                subject_ref="E1",
                predicate="lives_in",
                value="Porto",
                value_ref="E2",
                statement="Ana lives in Porto.",
                valid_from=None,
            )
        ],
        known_entities=[
            KnownEntity(ref="E1", name="Ana", type="person"),
            KnownEntity(ref="E2", name="Porto", type="place"),
        ],
        known_predicates=[KnownPredicate(name="lives_in", cardinality=Cardinality.ONE, description="home city")],
    )


def claim(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "subject": "Ana",
        "subject_type": "person",
        "subject_ref": "E1",
        "subject_is_new": False,
        "subject_local_ref": None,
        "predicate": "lives_in",
        "predicate_description": "home city",
        "cardinality": "one",
        "object_entity": "Lisbon",
        "object_entity_type": "place",
        "object_ref": None,
        "object_is_new": False,
        "object_local_ref": None,
        "object_value": None,
        "value_type": "entity",
        "statement": "Ana lives in Lisbon.",
        "valid_from": "2026-02-01T00:00:00+00:00",
        "valid_from_precision": "month",
        "polarity": "assert",
        "replaces_value": None,
        "origin": "stated",
        "confidence": 0.93,
        "evidence": "I moved to Lisbon last month",
    }
    base.update(overrides)
    return base


def completion(content: str | None, finish_reason: str = "stop", refusal: str | None = None) -> dict[str, Any]:
    return {"choices": [{"message": {"content": content, "refusal": refusal}, "finish_reason": finish_reason}]}


def message(text: str, stop_reason: str = "end_turn", stop_details: dict[str, Any] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "test-model",
        "content": [{"type": "text", "text": text}],
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 10, "output_tokens": 10},
    }
    if stop_details is not None:
        payload["stop_details"] = stop_details
    return payload


def openai_extractor(url: str, **overrides: Any) -> OpenAICompatibleExtractor:
    settings = ExtractionSettings(
        provider="openai_compatible", base_url=url + "/v1", model="test-model", api_key=SecretStr("k-1"), **overrides
    )
    return OpenAICompatibleExtractor(settings)


def anthropic_extractor(url: str, **overrides: Any) -> AnthropicExtractor:
    settings = ExtractionSettings(
        provider="anthropic", base_url=url, model="test-model", api_key=SecretStr("k-2"), max_retries=0, **overrides
    )
    return AnthropicExtractor(settings)


def test_openai_compatible_extractor_sends_schema_and_parses_claims(model_server: FakeModelServer) -> None:
    model_server.replies.append((200, completion(json.dumps({"claims": [claim()]}))))
    claims = openai_extractor(model_server.url).extract(request())

    assert [(c.subject, c.predicate, c.object_entity, c.value_type) for c in claims] == [
        ("Ana", "lives_in", "Lisbon", ValueType.ENTITY)
    ]
    sent = model_server.requests[0]
    assert sent.path == "/v1/chat/completions"
    assert sent.headers["authorization"] == "Bearer k-1"
    assert sent.body["model"] == "test-model"
    assert sent.body["messages"][0] == {"role": "system", "content": EXTRACTOR_RULES}
    assert "I moved to Lisbon" in sent.body["messages"][1]["content"]
    assert "Porto" in sent.body["messages"][1]["content"]
    schema = sent.body["response_format"]["json_schema"]
    assert schema["strict"] is True
    assert "claims" in schema["schema"]["properties"]


def test_openai_compatible_extractor_retries_server_errors_then_stops(model_server: FakeModelServer) -> None:
    model_server.replies.extend([(503, {}), (200, completion(json.dumps({"claims": []})))])
    assert openai_extractor(model_server.url, max_retries=1).extract(request()) == []
    assert len(model_server.requests) == 2

    model_server.replies.extend([(500, {}), (502, {})])
    with pytest.raises(ProviderError) as failure:
        openai_extractor(model_server.url, max_retries=1).extract(request())
    assert failure.value.retryable is True
    assert len(model_server.requests) == 4


def test_openai_compatible_extractor_does_not_retry_client_errors(model_server: FakeModelServer) -> None:
    model_server.replies.append((401, {"error": "bad key"}))
    with pytest.raises(ProviderError) as failure:
        openai_extractor(model_server.url, max_retries=3).extract(request())
    assert failure.value.retryable is False
    assert len(model_server.requests) == 1


@pytest.mark.parametrize(
    ("reply", "fragment"),
    [
        (completion(None, refusal="no"), "declined"),
        (completion("{}", finish_reason="length"), "cut off"),
        (completion("not json"), "not valid"),
        (completion(json.dumps({"claims": [claim(confidence=4.0)]})), "not valid"),
        ({"choices": []}, "not valid"),
    ],
)
def test_openai_compatible_extractor_rejects_unusable_replies(
    model_server: FakeModelServer, reply: dict[str, Any], fragment: str
) -> None:
    model_server.replies.append((200, reply))
    with pytest.raises(ProviderError) as failure:
        openai_extractor(model_server.url, max_retries=3).extract(request())
    assert fragment in str(failure.value)
    assert failure.value.retryable is False
    assert len(model_server.requests) == 1


def test_openai_compatible_extractor_needs_url_and_model() -> None:
    with pytest.raises(ProviderNotConfiguredError):
        OpenAICompatibleExtractor(ExtractionSettings(provider="openai_compatible", base_url="", model="m"))


def test_anthropic_extractor_sends_structured_request_and_parses_claims(model_server: FakeModelServer) -> None:
    model_server.replies.append((200, message(json.dumps({"claims": [claim(), claim(predicate="works_at")]}))))
    extractor = anthropic_extractor(model_server.url, effort="low")
    claims = extractor.extract(request())

    assert [c.predicate for c in claims] == ["lives_in", "works_at"]
    assert extractor.version == "anthropic:test-model:prompt-1"
    sent = model_server.requests[0]
    assert sent.path.startswith("/v1/messages")
    assert "k-2" in sent.headers.get("x-api-key", "") + sent.headers.get("authorization", "")
    assert "server-side-fallback-2026-07-01" in sent.headers["anthropic-beta"]
    assert sent.body["model"] == "test-model"
    assert sent.body["system"] == EXTRACTOR_RULES
    assert sent.body["fallbacks"] == "default"
    assert sent.body["output_config"]["effort"] == "low"
    assert sent.body["output_config"]["format"]["type"] == "json_schema"
    assert "claims" in sent.body["output_config"]["format"]["schema"]["properties"]
    assert "I moved to Lisbon" in sent.body["messages"][0]["content"]


def test_anthropic_extractor_without_fallbacks_sends_no_beta(model_server: FakeModelServer) -> None:
    model_server.replies.append((200, message(json.dumps({"claims": []}))))
    assert anthropic_extractor(model_server.url, server_fallbacks=False).extract(request()) == []
    sent = model_server.requests[0]
    assert "fallbacks" not in sent.body
    assert "server-side-fallback" not in sent.headers.get("anthropic-beta", "")


@pytest.mark.parametrize(
    ("reply", "fragment", "retryable"),
    [
        (
            (200, message("", stop_reason="refusal", stop_details={"type": "refusal", "category": "cyber"})),
            "declined",
            False,
        ),
        ((200, message('{"claims": [', stop_reason="max_tokens")), "cut off", False),
        ((200, message('{"claims": [')), "not valid", False),
        ((200, message(json.dumps({"claims": [claim(confidence=-1.0)]}))), "not valid", False),
        ((200, message("")), "no structured output", False),
        ((429, {"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}}), "HTTP 429", True),
        ((500, {"type": "error", "error": {"type": "api_error", "message": "boom"}}), "HTTP 500", True),
        ((400, {"type": "error", "error": {"type": "invalid_request_error", "message": "bad"}}), "HTTP 400", False),
    ],
)
def test_anthropic_extractor_maps_failures(
    model_server: FakeModelServer, reply: tuple[int, dict[str, Any]], fragment: str, retryable: bool
) -> None:
    model_server.replies.append(reply)
    with pytest.raises(ProviderError) as failure:
        anthropic_extractor(model_server.url).extract(request())
    assert fragment in str(failure.value)
    assert failure.value.retryable is retryable
    assert len(model_server.requests) == 1


def test_anthropic_extractor_reports_unreachable_model() -> None:
    with pytest.raises(ProviderError) as failure:
        anthropic_extractor("http://127.0.0.1:9").extract(request())
    assert "could not reach" in str(failure.value)


def test_openai_compatible_embedder_orders_and_normalizes(model_server: FakeModelServer) -> None:
    model_server.replies.append(
        (200, {"data": [{"index": 1, "embedding": [0.0, 2.0]}, {"index": 0, "embedding": [3.0, 4.0]}]})
    )
    embedder = build_embedder(
        EmbeddingSettings(
            provider="openai_compatible",
            base_url=model_server.url,
            model="e-model",
            dimensions=2,
            api_key=SecretStr("k"),
        )
    )
    vectors = embedder.embed(["first", "second"])

    assert vectors == [pytest.approx([0.6, 0.8]), pytest.approx([0.0, 1.0])]
    assert embedder.model_id == "openai_compatible:e-model:d2"
    sent = model_server.requests[0]
    assert sent.path == "/embeddings"
    assert sent.body == {"model": "e-model", "input": ["first", "second"], "dimensions": 2}
    assert embedder.embed([]) == []
    assert len(model_server.requests) == 1


@pytest.mark.parametrize(
    "reply",
    [
        (200, {"data": [{"index": 0, "embedding": [1.0, 0.0]}]}),
        (500, {}),
        (200, {"unexpected": True}),
    ],
)
def test_openai_compatible_embedder_rejects_bad_replies(
    model_server: FakeModelServer, reply: tuple[int, dict[str, Any]]
) -> None:
    model_server.replies.append(reply)
    embedder = build_embedder(EmbeddingSettings(provider="openai_compatible", base_url=model_server.url, model="m"))
    with pytest.raises(ProviderError):
        embedder.embed(["a", "b"])


def test_extractors_carry_local_refs_for_new_namesakes(model_server: FakeModelServer) -> None:
    sister = claim(subject="Priya", subject_ref=None, subject_local_ref="N1")
    colleague = claim(subject="Priya", subject_ref=None, subject_local_ref="N2", object_local_ref="N3")
    model_server.replies.append((200, completion(json.dumps({"claims": [sister, colleague]}))))
    claims = openai_extractor(model_server.url).extract(request())
    assert [(c.subject_local_ref, c.object_local_ref) for c in claims] == [("N1", None), ("N2", "N3")]
    schema = model_server.requests[0].body["response_format"]["json_schema"]["schema"]
    claim_schema = schema["$defs"]["WireClaim"]
    assert {"subject_local_ref", "object_local_ref"} <= set(claim_schema["required"])
