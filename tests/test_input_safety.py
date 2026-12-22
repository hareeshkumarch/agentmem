from __future__ import annotations

import math

import pytest
from agentmem_server.api.app import create_app
from agentmem_server.db.pool import Database
from agentmem_server.domain.inputs import FactInput, ObjectInput
from agentmem_server.domain.models import ScopeRef
from agentmem_server.embeddings.factory import build_embedder
from agentmem_server.retrieval.tokens import build_counter
from agentmem_server.services.runtime import Runtime
from fastapi.testclient import TestClient
from pydantic import ValidationError

from .conftest import make_settings
from .helpers import current, displays, remember


def _headers(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"}


def _fact(**changes: object) -> dict[str, object]:
    fact: dict[str, object] = {
        "subject": "Hareesh",
        "predicate": "home",
        "object": {"entity": "Hyderabad"},
        "cardinality": "one",
    }
    fact.update(changes)
    return {"scope": {"user": "hareesh"}, "fact": fact}


@pytest.mark.parametrize("number", [math.nan, math.inf, -math.inf])
def test_non_finite_numbers_are_refused(number: float):
    with pytest.raises(ValidationError):
        ObjectInput(value=number)


@pytest.mark.parametrize(
    "body",
    [
        _fact(subject="Hare\x00esh"),
        _fact(object={"value": "a\x00b"}),
        _fact(statement="lives\x00here"),
        {"scope": {"user": "hare\x00esh"}, "fact": _fact()["fact"]},
    ],
)
def test_nul_characters_in_a_fact_are_a_validation_error(client: TestClient, api_key: str, body: dict[str, object]):
    response = client.post("/v1/facts", headers=_headers(api_key), json=body)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_failed"


def test_nul_characters_in_episode_metadata_are_a_validation_error(client: TestClient, api_key: str):
    episode = {"kind": "user_message", "content": "hello", "extract": False, "metadata": {"tag": "x\x00y"}}
    response = client.post("/v1/episodes", headers=_headers(api_key), json={"episode": episode})
    assert response.status_code == 422


def test_nul_characters_in_search_and_query_parameters_are_validation_errors(client: TestClient, api_key: str):
    search = client.post("/v1/search", headers=_headers(api_key), json={"query": "home\x00"})
    assert search.status_code == 422
    listed = client.get("/v1/entities", headers=_headers(api_key), params={"q": "Hyder\x00abad"})
    assert listed.status_code == 422
    facts = client.get("/v1/facts", headers=_headers(api_key), params={"predicate": "ho\x00me"})
    assert facts.status_code == 422


def test_scalar_values_have_a_size_limit():
    with pytest.raises(ValidationError):
        ObjectInput(value="x" * 4001)
    assert ObjectInput(value="x" * 4000).value == "x" * 4000


@pytest.mark.parametrize("blank", ["   ", "\t", "\n "])
def test_blank_scope_names_are_refused_instead_of_widening_the_scope(blank: str):
    with pytest.raises(ValidationError):
        ScopeRef(user=blank)
    with pytest.raises(ValidationError):
        ScopeRef(user="hareesh", session=blank)


def test_blank_scope_names_in_queries_are_validation_errors(client: TestClient, api_key: str):
    response = client.get("/v1/facts", headers=_headers(api_key), params={"user": "   "})
    assert response.status_code == 422
    assert ["query", "user"] in [item["location"] for item in response.json()["error"]["details"]]


def test_a_named_user_never_sees_another_users_facts(runtime, project):
    remember(runtime, project, "pet", "Cat", scope=ScopeRef(user="hareesh"))
    assert displays(current(runtime, project, "pet", scope=ScopeRef(user="alice"))) == []


def test_fact_inputs_with_finite_numbers_still_work():
    fact = FactInput.model_validate({"subject": "Hareesh", "predicate": "height_cm", "object": {"value": 172.5}})
    assert fact.object is not None and fact.object.value == 172.5


def test_oversized_request_bodies_are_refused(database_url: str, api_key: str):
    settings = make_settings(database_url, max_request_bytes=4096)
    limited = Runtime(
        db=Database(settings),
        settings=settings,
        embedder=build_embedder(settings.embedding),
        extractor=None,
        counter=build_counter(settings.retrieval.token_counter),
    )
    with TestClient(create_app(limited)) as small:
        body = _fact(statement="x" * 3000, source_text="y" * 3000)
        response = small.post("/v1/facts", headers=_headers(api_key), json=body)
        assert response.status_code == 413
        assert response.json()["error"]["code"] == "content_too_large"
        assert small.post("/v1/facts", headers=_headers(api_key), json=_fact()).status_code == 200
