"""FastAPI dependencies: the first steps of the request pipeline (architecture §3).

    1. current_user          -> 401 invalid_token   (who are you?)
    2. require_scope(...)    -> 403 insufficient_scope (what may you do?)
    3. rate_limit            -> 429 rate_limited    (every request costs one token)

Routes declare them, so a route cannot forget a check (ADR-0001). Authentication (401) and
authorization (403) are separate on purpose.
"""

from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass

import jwt
from fastapi import Depends, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.errors import ApiError
from app.core.security import decode_access_token
from app.services.chat import ChatService
from app.services.conversations import ConversationService
from app.services.extract import ExtractService
from app.services.usage_report import UsageReportService
from app.store.base import IdempotencyStore, RateLimiter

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


def get_rate_limiter(request: Request) -> RateLimiter:
    return request.app.state.rate_limiter


def get_chat_service(request: Request) -> ChatService:
    return request.app.state.chat_service


def get_conversation_service(request: Request) -> ConversationService:
    return request.app.state.conversation_service


def get_extract_service(request: Request) -> ExtractService:
    return request.app.state.extract_service


def get_usage_report_service(request: Request) -> UsageReportService:
    return request.app.state.usage_report_service


def get_idempotency_store(request: Request) -> IdempotencyStore:
    return request.app.state.idempotency


async def rate_limit(
    request: Request,
    response: Response,
    user: AuthUser = Depends(current_user),
    limiter: RateLimiter = Depends(get_rate_limiter),
) -> None:
    """Token bucket per authenticated user (ADR-0004).

    Runs AFTER auth/scope (the key is the verified user, not a spoofable IP) and BEFORE cache
    and idempotency: every request costs one token, cache hits included. Caching saves money;
    it does not buy extra throughput.
    """
    result = await limiter.take(user.id)
    headers = {
        "RateLimit-Limit": str(result.limit),
        "RateLimit-Remaining": str(result.remaining),
    }
    if not result.allowed:
        raise ApiError(
            429,
            "rate_limited",
            f"Rate limit exceeded. Retry in {result.retry_after} seconds.",
            headers={**headers, "Retry-After": str(result.retry_after)},
        )
    response.headers.update(headers)
    # FastAPI merges `response.headers` only when the route returns a plain model. A route that
    # returns its own Response (an SSE stream, a replayed JSON body) must add these itself.
    request.state.ratelimit_headers = headers
