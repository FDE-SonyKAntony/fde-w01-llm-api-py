"""POST /auth/token — exchange username + password for a JWT (ADR-0003).

Not rate limited in v1 (ADR-0004: brute-force protection is out of scope).
"""

from fastapi import APIRouter, Depends, Response
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.deps import get_app_settings, get_session
from app.core.errors import ApiError
from app.core.security import create_access_token, dummy_hash, verify_password
from app.db.models import User
from app.schemas.auth import TokenRequest, TokenResponse

router = APIRouter(tags=["auth"])


@router.post("/auth/token", response_model=TokenResponse)
async def issue_token(
    body: TokenRequest,
    response: Response,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> TokenResponse:
    user = await session.scalar(select(User).where(User.username == body.username))

    # Always run one Argon2 verification, even for an unknown user, so the response time does
    # not reveal whether the username exists. It runs in a thread: it is CPU-bound.
    password_hash = user.password_hash if user else dummy_hash()
    password_ok = await run_in_threadpool(verify_password, body.password, password_hash)
    if user is None or not password_ok:
        # Same message either way: do not say which half was wrong.
        raise ApiError(401, "invalid_grant", "Invalid username or password")

    token, expires_in = create_access_token(settings, user_id=user.id, scopes=user.scopes)
    response.headers["Cache-Control"] = "no-store"  # RFC 6749 §5.1: tokens must not be cached
    response.headers["Pragma"] = "no-cache"
    return TokenResponse(access_token=token, expires_in=expires_in, scope=user.scopes)
