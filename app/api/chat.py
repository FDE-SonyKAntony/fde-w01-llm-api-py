"""POST /chat — stateless chat (PRD F2).

Pipeline (architecture §3): auth 401 -> scope 403 -> rate limit 429 -> idempotency -> cache ->
LLM -> usage. The first three are dependencies declared right here, so this route cannot skip
them; idempotency wraps the rest.
"""

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse

from app.config import Settings
from app.core.deps import (
    AuthUser,
    current_user,
    get_app_settings,
    get_chat_service,
    get_idempotency_store,
    rate_limit,
    require_scope,
)
from app.core.ids import new_id
from app.schemas.chat import ChatRequest, ChatResponse, Usage
from app.services.chat import ChatService
from app.services.idempotency import HandlerResult, run_idempotent
from app.store.base import IdempotencyStore

router = APIRouter(tags=["chat"])


@router.post(
    "/chat",
    response_model=ChatResponse,
    dependencies=[Depends(require_scope("chat:write")), Depends(rate_limit)],
)
async def chat(
    body: ChatRequest,
    request: Request,
    idempotency_key: str | None = Header(default=None, min_length=1, max_length=255),
    user: AuthUser = Depends(current_user),
    service: ChatService = Depends(get_chat_service),
    store: IdempotencyStore = Depends(get_idempotency_store),
    settings: Settings = Depends(get_app_settings),
) -> JSONResponse:
    async def handler() -> HandlerResult:
        completion = await service.chat(
            user_id=user.id,
            request_id=request.state.request_id,
            prompt=body.prompt,
            temperature=body.temperature,
        )
        reply = ChatResponse(
            id=f"chat_{new_id()}",
            text=completion.text,
            provider=completion.provider,
            model=completion.model,
            temperature=completion.temperature,
            cached=completion.cached,
            usage=Usage(
                input_tokens=completion.input_tokens, output_tokens=completion.output_tokens
            ),
            cost_usd=float(completion.cost_usd),
            latency_ms=completion.latency_ms,
        )
        return HandlerResult(
            body=reply.model_dump(by_alias=True, mode="json"),
            headers={"X-Cache": completion.cache_status},  # HIT | MISS | BYPASS
        )

    return await run_idempotent(
        store,
        settings.idempotency_ttl_seconds,
        user_id=user.id,
        route="chat",
        key=idempotency_key,
        request_body=body.model_dump(),
        handler=handler,
        response_headers=request.state.ratelimit_headers,
    )
