"""F1 — login, JWT, scopes (PRD AC1, AC2; ADR-0003)."""

import time
from datetime import UTC, datetime, timedelta

import httpx
import jwt
import pytest
from fastapi import FastAPI

from app.config import Settings
from app.core.security import ALGORITHM
from tests.conftest import STRONG_SECRET, TEST_PASSWORDS
from tests.helpers import bearer, login

# ------------------------------------------------------------------ POST /auth/token


@pytest.mark.parametrize(
    ("username", "scope"),
    [
        ("viewer", "chat:read"),
        ("alice", "chat:read chat:write"),
        ("admin", "chat:read chat:write admin"),
    ],
)
async def test_login_returns_a_bearer_token_with_the_users_scopes(
    api: httpx.AsyncClient, username: str, scope: str
) -> None:
    response = await api.post(
        "/auth/token",
        json={"username": username, "password": TEST_PASSWORDS[f"seed_password_{username}"]},
    )
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"access_token", "token_type", "expires_in", "scope"}
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 3600
    assert body["scope"] == scope


async def test_token_responses_must_not_be_cached(api: httpx.AsyncClient) -> None:
    response = await api.post(
        "/auth/token", json={"username": "alice", "password": TEST_PASSWORDS["seed_password_alice"]}
    )
    assert response.headers["cache-control"] == "no-store"


async def test_jwt_claims_and_signing(api: httpx.AsyncClient, migrated_settings: Settings) -> None:
    token = await login(api, "alice")

    assert jwt.get_unverified_header(token)["alg"] == ALGORITHM == "HS256"
    claims = jwt.decode(token, STRONG_SECRET, algorithms=["HS256"])
    assert set(claims) == {"sub", "scope", "iat", "exp", "jti"}
    assert len(claims["sub"]) == 26  # a ULID
    assert claims["scope"] == "chat:read chat:write"
    assert claims["exp"] - claims["iat"] == migrated_settings.jwt_expires_minutes * 60


async def test_every_login_gets_a_unique_jti(api: httpx.AsyncClient) -> None:
    first, second = await login(api, "alice"), await login(api, "alice")
    decode = lambda t: jwt.decode(t, STRONG_SECRET, algorithms=["HS256"])["jti"]  # noqa: E731
    assert decode(first) != decode(second)


async def test_wrong_password_is_invalid_grant(api: httpx.AsyncClient) -> None:
    response = await api.post("/auth/token", json={"username": "alice", "password": "nope"})
    assert response.status_code == 401
    assert response.json() == {
        "error": "invalid_grant",
        "error_description": "Invalid username or password",
    }


async def test_unknown_user_is_indistinguishable_from_a_wrong_password(
    api: httpx.AsyncClient,
) -> None:
    wrong_password = await api.post("/auth/token", json={"username": "alice", "password": "nope"})
    unknown_user = await api.post("/auth/token", json={"username": "mallory", "password": "nope"})
    assert unknown_user.status_code == wrong_password.status_code == 401
    assert unknown_user.json() == wrong_password.json()


async def test_unknown_user_still_runs_a_password_verification(
    api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Timing defence: no Argon2 run for unknown users would make usernames enumerable."""
    calls: list[str] = []
    real_verify = __import__("app.api.auth", fromlist=["verify_password"]).verify_password

    def spy(password: str, password_hash: str) -> bool:
        calls.append(password_hash)
        return real_verify(password, password_hash)

    monkeypatch.setattr("app.api.auth.verify_password", spy)
    await api.post("/auth/token", json={"username": "mallory", "password": "nope"})
    assert len(calls) == 1
    assert calls[0].startswith("$argon2")


@pytest.mark.parametrize("body", [{}, {"username": "alice"}, {"password": "x"}, {"username": ""}])
async def test_missing_or_empty_fields_are_a_422_validation_error(
    api: httpx.AsyncClient, body: dict[str, str]
) -> None:
    response = await api.post("/auth/token", json=body)
    assert response.status_code == 422
    assert response.json()["error"] == "validation_error"
    assert response.json()["details"]


async def test_validation_errors_never_echo_the_password(api: httpx.AsyncClient) -> None:
    response = await api.post("/auth/token", json={"username": "", "password": "s3cret-value"})
    assert "s3cret-value" not in response.text


# ------------------------------------------------------------------ authentication (401)


async def test_ac1_no_authorization_header_is_401_invalid_token(api: httpx.AsyncClient) -> None:
    response = await api.post("/_probe/write")
    assert response.status_code == 401
    assert response.json() == {
        "error": "invalid_token",
        "error_description": "Missing bearer token",
    }
    assert response.headers["www-authenticate"] == "Bearer"


async def test_a_non_bearer_scheme_counts_as_missing(api: httpx.AsyncClient) -> None:
    response = await api.get("/_probe/read", headers={"Authorization": "Basic YWxpY2U6eA=="})
    assert response.status_code == 401
    assert response.json()["error_description"] == "Missing bearer token"


async def test_a_malformed_token_is_invalid(api: httpx.AsyncClient) -> None:
    response = await api.get("/_probe/read", headers=bearer("not.a.jwt"))
    assert response.status_code == 401
    assert response.json() == {"error": "invalid_token", "error_description": "Invalid token"}
    assert response.headers["www-authenticate"] == "Bearer"


def _forge(secret: str = STRONG_SECRET, **overrides: object) -> str:
    now = datetime.now(UTC)
    claims: dict[str, object] = {
        "sub": "01MABKXK4PVRK5X6ABCDEFGHJK",
        "scope": "chat:read chat:write admin",
        "iat": now,
        "exp": now + timedelta(minutes=5),
        "jti": "x",
    }
    claims.update(overrides)
    return jwt.encode(claims, secret, algorithm="HS256")


async def test_an_expired_token_says_so(api: httpx.AsyncClient) -> None:
    token = _forge(exp=datetime.now(UTC) - timedelta(seconds=1))
    response = await api.get("/_probe/read", headers=bearer(token))
    assert response.status_code == 401
    assert response.json() == {"error": "invalid_token", "error_description": "Token expired"}


async def test_a_token_signed_with_another_secret_is_rejected(api: httpx.AsyncClient) -> None:
    response = await api.get("/_probe/read", headers=bearer(_forge(secret="x" * 48)))
    assert response.status_code == 401
    assert response.json()["error_description"] == "Invalid token"


async def test_an_unsigned_alg_none_token_is_rejected(api: httpx.AsyncClient) -> None:
    now = int(time.time())
    unsigned = jwt.encode(
        {"sub": "x", "scope": "admin", "iat": now, "exp": now + 300, "jti": "x"},
        key=None,
        algorithm="none",
    )
    response = await api.get("/_probe/admin", headers=bearer(unsigned))
    assert response.status_code == 401


async def test_a_token_missing_required_claims_is_rejected(api: httpx.AsyncClient) -> None:
    now = datetime.now(UTC)
    incomplete = jwt.encode(
        {"sub": "x", "iat": now, "exp": now + timedelta(minutes=5)}, STRONG_SECRET, "HS256"
    )
    response = await api.get("/_probe/read", headers=bearer(incomplete))
    assert response.status_code == 401


# ------------------------------------------------------------------ authorization (403)


async def test_ac2_viewer_cannot_write(api: httpx.AsyncClient) -> None:
    token = await login(api, "viewer")
    response = await api.post("/_probe/write", headers=bearer(token))
    assert response.status_code == 403
    assert response.json() == {
        "error": "insufficient_scope",
        "error_description": "Requires scope: chat:write",
    }
    assert response.headers["www-authenticate"] == (
        'Bearer error="insufficient_scope", scope="chat:write"'
    )


async def test_viewer_can_read(api: httpx.AsyncClient) -> None:
    token = await login(api, "viewer")
    assert (await api.get("/_probe/read", headers=bearer(token))).status_code == 200


async def test_alice_can_read_and_write_but_is_not_admin(api: httpx.AsyncClient) -> None:
    token = await login(api, "alice")
    assert (await api.get("/_probe/read", headers=bearer(token))).status_code == 200
    assert (await api.post("/_probe/write", headers=bearer(token))).status_code == 200
    forbidden = await api.get("/_probe/admin", headers=bearer(token))
    assert forbidden.status_code == 403
    assert forbidden.json()["error_description"] == "Requires scope: admin"


async def test_admin_can_do_everything(api: httpx.AsyncClient) -> None:
    token = await login(api, "admin")
    for method, path in [
        ("GET", "/_probe/read"),
        ("POST", "/_probe/write"),
        ("GET", "/_probe/admin"),
    ]:
        assert (await api.request(method, path, headers=bearer(token))).status_code == 200


async def test_authentication_is_checked_before_authorization(api: httpx.AsyncClient) -> None:
    """No token on an admin route is 401 (who are you?), never 403 (what may you do?)."""
    assert (await api.get("/_probe/admin")).status_code == 401


async def test_whoami_exposes_the_user_id_and_scopes(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    token = await login(api, "alice")
    body = (await api.get("/_probe/whoami", headers=bearer(token))).json()
    assert body["scopes"] == ["chat:read", "chat:write"]
    claims = jwt.decode(token, STRONG_SECRET, algorithms=["HS256"])
    assert body["id"] == claims["sub"]
