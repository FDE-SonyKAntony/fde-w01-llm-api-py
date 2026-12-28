"""FastAPI dependencies: the first steps of the request pipeline (architecture §3).

    1. current_user          -> 401 invalid_token   (who are you?)
    2. require_scope(...)    -> 403 insufficient_scope (what may you do?)
    3. rate_limit            -> 429                 (added in M3)

Routes declare them, so a route cannot forget a check (ADR-0001). Authentication (401) and
authorization (403) are separate on purpose.
"""

from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.errors import ApiError
from app.core.security import decode_access_token

# auto_error=False: FastAPI's built-in 403 for a missing header would break our error contract.
bearer_scheme = HTTPBearer(auto_error=False, description="JWT from POST /auth/token")

_WWW_AUTHENTICATE = {"WWW-Authenticate": "Bearer"}


@dataclass(frozen=True)
class AuthUser:
    id: str
    scopes: frozenset[str]


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.session_factory() as session:
        yield session


def _invalid_token(description: str) -> ApiError:
    return ApiError(401, "invalid_token", description, headers=_WWW_AUTHENTICATE)


async def current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    settings: Settings = Depends(get_app_settings),
) -> AuthUser:
    if credentials is None:
        raise _invalid_token("Missing bearer token")
    try:
        claims = decode_access_token(settings, credentials.credentials)
    except jwt.ExpiredSignatureError:
        raise _invalid_token("Token expired") from None
    except jwt.PyJWTError:
        raise _invalid_token("Invalid token") from None
    return AuthUser(id=claims["sub"], scopes=frozenset(str(claims["scope"]).split()))


def require_scope(scope: str) -> Callable[..., Awaitable[AuthUser]]:
    """Dependency factory: `dependencies=[Depends(require_scope("chat:write"))]`."""

    async def dependency(user: AuthUser = Depends(current_user)) -> AuthUser:
        if scope not in user.scopes:
            raise ApiError(
                403,
                "insufficient_scope",
                f"Requires scope: {scope}",
                headers={"WWW-Authenticate": f'Bearer error="insufficient_scope", scope="{scope}"'},
            )
        return user

    return dependency
