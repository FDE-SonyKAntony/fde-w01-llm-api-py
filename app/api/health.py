"""Liveness probe. No auth, no rate limit, no LLM call (architecture §4)."""

from fastapi import APIRouter, Request
from pydantic import BaseModel

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    status: str
    provider: str
    model: str


@router.get("/healthz", response_model=HealthResponse)
async def healthz(request: Request) -> HealthResponse:
    provider = request.app.state.provider
    return HealthResponse(status="ok", provider=provider.name, model=provider.model)
