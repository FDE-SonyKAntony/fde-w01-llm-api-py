"""POST /chat — stateless chat (PRD F2).

Pipeline (architecture §3): auth 401 -> scope 403 -> rate limit 429 -> cache -> LLM -> usage.
The first three are dependencies declared right here, so this route cannot skip them.
"""

from fastapi import APIRouter, Depends, Request, Response

from app.core.deps import AuthUser, current_user, get_chat_service, rate_limit, require_scope
from app.core.ids import new_id
from app.schemas.chat import ChatRequest, ChatResponse, Usage
from app.services.chat import ChatService

router = APIRouter(tags=["chat"])


@router.post(
    "/chat",
    response_model=ChatResponse,
    dependencies=[Depends(require_scope("chat:write")), Depends(rate_limit)],
)
async def chat(
    body: ChatRequest,
    request: Request,
    response: Response,
    user: AuthUser = Depends(current_user),
    service: ChatService = Depends(get_chat_service),
) -> ChatResponse:
    completion = await service.chat(
        user_id=user.id,
        request_id=request.state.request_id,
        prompt=body.prompt,
        temperature=body.temperature,
    )
    response.headers["X-Cache"] = completion.cache_status  # HIT | MISS | BYPASS
    return ChatResponse(
        id=f"chat_{new_id()}",
        text=completion.text,
        provider=completion.provider,
        model=completion.model,
        temperature=completion.temperature,
        cached=completion.cached,
        usage=Usage(input_tokens=completion.input_tokens, output_tokens=completion.output_tokens),
        cost_usd=float(completion.cost_usd),
        latency_ms=completion.latency_ms,
    )
