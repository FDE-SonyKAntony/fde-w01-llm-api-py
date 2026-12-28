"""POST /extract — unstructured text to validated JSON (PRD F4). Supports `Idempotency-Key`."""

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse

from app.config import Settings
from app.core.deps import (
    AuthUser,
    current_user,
    get_app_settings,
    get_extract_service,
    get_idempotency_store,
    rate_limit,
    require_scope,
)
from app.schemas.extract import ExtractRequest, ExtractResponse
from app.services.extract import ExtractService
from app.services.idempotency import HandlerResult, run_idempotent
from app.store.base import IdempotencyStore

router = APIRouter(tags=["extract"])


@router.post(
    "/extract",
    response_model=ExtractResponse,
    dependencies=[Depends(require_scope("chat:write")), Depends(rate_limit)],
)
async def extract(
    body: ExtractRequest,
    request: Request,
    idempotency_key: str | None = Header(default=None, min_length=1, max_length=255),
    user: AuthUser = Depends(current_user),
    service: ExtractService = Depends(get_extract_service),
    store: IdempotencyStore = Depends(get_idempotency_store),
    settings: Settings = Depends(get_app_settings),
) -> JSONResponse:
    async def handler() -> HandlerResult:
        outcome = await service.extract(
            user_id=user.id,
            request_id=request.state.request_id,
            text=body.text,
            method=body.method,
        )
        return HandlerResult(
            body=outcome.response.model_dump(by_alias=True, mode="json"),
            headers={"X-Cache": outcome.cache_status},
        )

    return await run_idempotent(
        store,
        settings.idempotency_ttl_seconds,
        user_id=user.id,
        route="extract",
        key=idempotency_key,
        request_body=body.model_dump(),
        handler=handler,
        response_headers=request.state.ratelimit_headers,
    )
