"""Conversations API (PRD F3): create / list / read messages / send (plain or streamed).

Reads need `chat:read`; anything that triggers the LLM needs `chat:write` and is rate limited.
Another user's conversation is a 404 (never 403).
"""

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import JSONResponse
from sse_starlette import EventSourceResponse

from app.config import Settings
from app.core.deps import (
    AuthUser,
    current_user,
    get_app_settings,
    get_conversation_service,
    get_idempotency_store,
    rate_limit,
    require_scope,
)
from app.core.ids import short_id
from app.db.models import Conversation
from app.schemas.chat import Usage
from app.schemas.conversations import (
    ConversationCreate,
    ConversationOut,
    ConversationPage,
    ConversationReply,
    MessageCreate,
    MessageList,
    MessageOut,
)
from app.services.conversations import ConversationService
from app.services.idempotency import HandlerResult, run_idempotent
from app.store.base import IdempotencyStore

router = APIRouter(tags=["conversations"])

SSE_HEADERS = {
    "X-Cache": "BYPASS",  # streamed replies are never cached
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",  # tell nginx-style proxies not to buffer the stream
}
SSE_PING_SECONDS = 15


def _out(conversation: Conversation) -> ConversationOut:
    return ConversationOut(
        id=conversation.id,
        title=conversation.title,
        short_id=short_id(conversation.id),
        created_at=conversation.created_at,
        updated_at=conversation.updated_at,
    )


@router.post(
    "/conversations",
    status_code=201,
    response_model=ConversationOut,
    dependencies=[Depends(require_scope("chat:write"))],
)
async def create_conversation(
    body: ConversationCreate,
    user: AuthUser = Depends(current_user),
    service: ConversationService = Depends(get_conversation_service),
) -> ConversationOut:
    return _out(await service.create(user.id, body.title))


@router.get(
    "/conversations",
    response_model=ConversationPage,
    dependencies=[Depends(require_scope("chat:read"))],
)
async def list_conversations(
    limit: int = Query(default=20, ge=1, le=50),
    cursor: str | None = Query(default=None, max_length=26),
    user: AuthUser = Depends(current_user),
    service: ConversationService = Depends(get_conversation_service),
) -> ConversationPage:
    rows, next_cursor = await service.list_page(user.id, limit=limit, cursor=cursor)
    return ConversationPage(items=[_out(c) for c in rows], next_cursor=next_cursor)


@router.get(
    "/conversations/{conversation_id}/messages",
    response_model=MessageList,
    dependencies=[Depends(require_scope("chat:read"))],
)
async def list_messages(
    conversation_id: str,
    user: AuthUser = Depends(current_user),
    service: ConversationService = Depends(get_conversation_service),
) -> MessageList:
    rows = await service.list_messages(user.id, conversation_id)
    return MessageList(items=[MessageOut.model_validate(m, from_attributes=True) for m in rows])


@router.post(
    "/conversations/{conversation_id}/messages",
    response_model=ConversationReply,
    dependencies=[Depends(require_scope("chat:write")), Depends(rate_limit)],
)
async def send_message(
    conversation_id: str,
    body: MessageCreate,
    request: Request,
    idempotency_key: str | None = Header(default=None, min_length=1, max_length=255),
    user: AuthUser = Depends(current_user),
    service: ConversationService = Depends(get_conversation_service),
    store: IdempotencyStore = Depends(get_idempotency_store),
    settings: Settings = Depends(get_app_settings),
) -> JSONResponse | EventSourceResponse:
    request_id = request.state.request_id

    if body.stream:
        # Streams ignore Idempotency-Key in v1 (ADR-0010 "Revisit when").
        prepared = await service.prepare_stream(
            user_id=user.id,
            request_id=request_id,
            conversation_id=conversation_id,
            content=body.content,
            temperature=body.temperature,
        )
        return EventSourceResponse(
            service.stream_events(prepared),
            headers={**SSE_HEADERS, **request.state.ratelimit_headers},
            ping=SSE_PING_SECONDS,
        )

    async def handler() -> HandlerResult:
        reply = await service.send(
            user_id=user.id,
            request_id=request_id,
            conversation_id=conversation_id,
            content=body.content,
            temperature=body.temperature,
        )
        completion = reply.completion
        out = ConversationReply(
            id=reply.assistant_message_id,
            conversation_id=conversation_id,
            user_message_id=reply.user_message_id,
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
            body=out.model_dump(by_alias=True, mode="json"),
            headers={"X-Cache": completion.cache_status},
        )

    return await run_idempotent(
        store,
        settings.idempotency_ttl_seconds,
        user_id=user.id,
        route=f"conversation:{conversation_id}",
        key=idempotency_key,
        request_body=body.model_dump(),
        handler=handler,
        response_headers=request.state.ratelimit_headers,
    )
