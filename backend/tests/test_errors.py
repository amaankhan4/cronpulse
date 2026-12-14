from fastapi.testclient import TestClient


def test_unknown_route_uses_error_envelope(client: TestClient) -> None:
    response = client.get("/no-such-route")

    assert response.status_code == 404
    body = response.json()
    assert body["error"]["code"] == "not_found"
    assert body["error"]["message"] == "Not Found"
    assert body["error"]["details"] is None
    assert body["error"]["request_id"] == response.headers["x-request-id"]
    assert response.headers["cache-control"] == "no-store"


def test_method_not_allowed_uses_error_envelope(client: TestClient) -> None:
    response = client.post("/health/live")

    assert response.status_code == 405
    assert response.json()["error"]["code"] == "method_not_allowed"


def test_validation_error_does_not_echo_input(client: TestClient) -> None:
    sensitive_value = "not-an-integer-secret"
    response = client.get("/test/validation", params={"q": sensitive_value})

    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "validation_error"
    assert body["error"]["details"][0]["loc"] == ["query", "q"]
    assert sensitive_value not in response.text


def test_http_exception_uses_error_envelope(client: TestClient) -> None:
    response = client.get("/test/http-error")

    assert response.status_code == 409
    body = response.json()
    assert body["error"]["code"] == "conflict"
    assert body["error"]["message"] == "Test conflict"


def test_unhandled_error_hides_internal_details(client: TestClient) -> None:
    response = client.get("/test/unhandled")

    assert response.status_code == 500
    body = response.json()
    assert body["error"]["code"] == "internal_error"
    assert "sensitive internal detail" not in response.text
    assert body["error"]["request_id"] == response.headers["x-request-id"]


def test_valid_request_id_is_echoed(client: TestClient) -> None:
    response = client.get("/health/live", headers={"X-Request-ID": "client-request-123"})

    assert response.headers["x-request-id"] == "client-request-123"
    assert response.json()["status"] == "ok"


def test_invalid_request_id_is_replaced(client: TestClient) -> None:
    response = client.get("/health/live", headers={"X-Request-ID": "invalid id with spaces"})

    assert response.status_code == 200
    request_id = response.headers["x-request-id"]
    assert request_id != "invalid id with spaces"
    assert len(request_id) == 32
