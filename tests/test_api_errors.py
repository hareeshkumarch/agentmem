from __future__ import annotations

import uuid

from fastapi.testclient import TestClient


def _headers(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"}


def test_schema_errors_share_the_error_envelope(client: TestClient, api_key: str):
    response = client.post(
        "/v1/facts",
        headers=_headers(api_key),
        json={"fact": {"subject": "a", "predicate": "p", "object": {"entity": "x", "value": "y"}}},
    )
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_failed"
    assert error["message"]
    assert error["details"]
    assert all(set(item) == {"location", "message", "type"} for item in error["details"])
    assert error["details"][0]["location"][0] == "body"


def test_bad_query_parameters_share_the_error_envelope(client: TestClient, api_key: str):
    response = client.get("/v1/facts", headers=_headers(api_key), params={"limit": "many"})
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_failed"
    assert ["query", "limit"] in [item["location"] for item in error["details"]]


def test_domain_errors_have_no_details(client: TestClient, api_key: str):
    response = client.get(f"/v1/facts/{uuid.uuid4()}", headers=_headers(api_key))
    assert response.status_code == 404
    assert response.json() == {"error": {"code": "not_found", "message": response.json()["error"]["message"]}}


def test_unknown_routes_and_methods_share_the_error_envelope(client: TestClient, api_key: str):
    missing = client.get("/v1/nowhere", headers=_headers(api_key))
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "not_found"
    wrong_method = client.delete("/v1/search", headers=_headers(api_key))
    assert wrong_method.status_code == 405
    assert wrong_method.json()["error"]["code"] == "method_not_allowed"
    assert "POST" in wrong_method.headers["allow"]


def test_unexpected_errors_are_logged_and_hidden(client: TestClient, caplog):
    def explode() -> None:
        raise RuntimeError("secret internals")

    client.app.add_api_route("/test-only/explode", explode)  # type: ignore[attr-defined]
    with TestClient(client.app, raise_server_exceptions=False) as plain:
        response = plain.get("/test-only/explode")
    assert response.status_code == 500
    assert response.json() == {
        "error": {"code": "internal_error", "message": "the server failed to handle this request"}
    }
    assert "secret internals" not in response.text
    assert any("unhandled error" in record.getMessage() for record in caplog.records)


def test_error_shapes_are_published_in_the_openapi_schema(client: TestClient):
    schema = client.get("/openapi.json").json()
    assert "ErrorResponse" in schema["components"]["schemas"]
    responses = schema["paths"]["/v1/search"]["post"]["responses"]
    assert {"401", "404", "409", "422", "429", "500", "503"} <= set(responses)
    assert responses["422"]["content"]["application/json"]["schema"]["$ref"].endswith("/ErrorResponse")


def test_time_query_conflicts_are_request_errors(client: TestClient, api_key: str):
    both = client.get(
        "/v1/facts",
        headers=_headers(api_key),
        params={"as_of": "2026-01-01T00:00:00Z", "include_history": "true"},
    )
    assert both.status_code == 422
    assert both.json()["error"]["code"] == "validation_failed"
    assert both.json()["error"]["details"][0]["location"][0] == "query"
    naive = client.get("/v1/facts", headers=_headers(api_key), params={"as_of": "2026-01-01T00:00:00"})
    assert naive.status_code == 422
    assert naive.json()["error"]["code"] == "validation_failed"
