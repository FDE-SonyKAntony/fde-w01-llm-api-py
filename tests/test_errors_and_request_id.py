"""The shared error format (architecture §4.1) and the X-Request-ID header (PRD §7)."""

import httpx


async def test_unknown_route_uses_the_error_format(client: httpx.AsyncClient) -> None:
    response = await client.get("/nope")
    assert response.status_code == 404
    assert response.json()["error"] == "not_found"
    assert "error_description" in response.json()


async def test_wrong_method_uses_the_error_format(client: httpx.AsyncClient) -> None:
    response = await client.get("/auth/token")
    assert response.status_code == 405
    assert response.json()["error"] == "method_not_allowed"


async def test_invalid_json_body_is_a_validation_error(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/auth/token", content=b"{not json", headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 422
    assert response.json()["error"] == "validation_error"


async def test_every_response_gets_a_request_id(client: httpx.AsyncClient) -> None:
    first = await client.get("/healthz")
    second = await client.get("/healthz")
    assert first.headers["x-request-id"]
    assert first.headers["x-request-id"] != second.headers["x-request-id"]


async def test_a_sane_client_request_id_is_echoed(client: httpx.AsyncClient) -> None:
    response = await client.get("/healthz", headers={"X-Request-ID": "client-trace-42"})
    assert response.headers["x-request-id"] == "client-trace-42"


async def test_an_unsafe_request_id_is_replaced(client: httpx.AsyncClient) -> None:
    response = await client.get("/healthz", headers={"X-Request-ID": "bad id\twith <junk>"})
    assert response.headers["x-request-id"] not in {"bad id\twith <junk>", ""}
    assert response.headers["x-request-id"].isalnum()


async def test_error_responses_carry_a_request_id_too(client: httpx.AsyncClient) -> None:
    response = await client.get("/nope")
    assert response.status_code == 404
    assert response.headers["x-request-id"]
