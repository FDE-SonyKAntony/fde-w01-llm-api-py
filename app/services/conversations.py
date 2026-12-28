"""Stateful chat (PRD F3): conversations, history replay, streaming and cancel.

Replay: the model is stateless, so every turn sends `[...finished history, new user message]`.

Streaming (ADR-0007): events `start`, `delta`, `done`, `error`. Streamed replies are NEVER cached.
When the client disconnects (Stop), the server stops reading from the provider — which cancels the
upstream call — and saves the partial reply with `status = "cancelled"`, recording the tokens
actually produced.
"""

import json
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import anyio

from app.config import Settings
from app.core.errors import ApiError, error_body
from app.core.ids import new_id
from app.db.models import Conversation
from app.db.models import Message as MessageRow
from app.db.repositories import ConversationRepository
from app.llm.base import LLMProvider, Message, ProviderError
from app.services.cache_keys import SYSTEM_PROMPT
from app.services.completion import Completion, CompletionService
from app.services.pricing import compute_cost
from app.services.usage import UsageService

logger = logging.getLogger(__name__)

STATUS_CLIENT_CLOSED = 499  # nginx convention: the client went away before the reply finished


def approx_tokens(text: str) -> int:
    """Used only when the provider could not report usage (e.g. the stream was cancelled)."""
    return len(text.split())


@dataclass(frozen=True)
class Reply:
    assistant_message_id: str
    user_message_id: str
    completion: Completion


@dataclass(frozen=True)
class PreparedStream:
    user_id: str
    request_id: str
    conversation_id: str
    user_message_id: str
    assistant_message_id: str
    messages: list[Message]  # finished history + the new user message
    temperature: float


def _event(name: str, payload: dict[str, Any]) -> dict[str, str]:
    return {"event": name, "data": json.dumps(payload, separators=(",", ":"))}


class ConversationService:
    def __init__(
        self,
        settings: Settings,
        provider: LLMProvider,
        repo: ConversationRepository,
        completions: CompletionService,
        usage: UsageService,
    ) -> None:
        self._settings = settings
        self._provider = provider
        self._repo = repo
        self._completions = completions
        self._usage = usage

    # ------------------------------------------------------------------ CRUD

    async def create(self, user_id: str, title: str | None) -> Conversation:
        return await self._repo.create(user_id, title)

    async def list_page(
        self, user_id: str, *, limit: int, cursor: str | None
    ) -> tuple[list[Conversation], str | None]:
        rows = await self._repo.list_for_user(user_id, limit=limit + 1, cursor=cursor)
        page = rows[:limit]
        return page, (page[-1].id if len(rows) > limit else None)

    async def list_messages(self, user_id: str, conversation_id: str) -> list[MessageRow]:
        await self._require_owned(user_id, conversation_id)
        return await self._repo.messages(conversation_id)

    async def _require_owned(self, user_id: str, conversation_id: str) -> Conversation:
        conversation = await self._repo.get_owned(user_id, conversation_id)
        if conversation is None:
            # 404, never 403: do not confirm that someone else's conversation exists.
            raise ApiError(404, "not_found", "Conversation not found")
        return conversation

    # ------------------------------------------------------------------ non-streaming

    async def send(
        self,
        *,
        user_id: str,
        request_id: str,
        conversation_id: str,
        content: str,
        temperature: float,
    ) -> Reply:
        await self._require_owned(user_id, conversation_id)
        history = await self._repo.history(conversation_id)
        messages = [*history, Message("user", content)]

        completion = await self._completions.complete(
            user_id=user_id,
            request_id=request_id,
            route="conversation",
            messages=messages,
            temperature=temperature,
            # The full history is part of the key (ADR-0009): effectively user-specific.
            cache_input=[{"role": m.role, "content": m.content} for m in messages],
        )
        # Saved only after the LLM succeeded: a failed call (502) leaves no half-turn behind, so a
        # retry does not replay the same user message twice. (user id < assistant id: ULIDs.)
        user_message = await self._repo.add_message(conversation_id, role="user", content=content)
        assistant = await self._repo.add_message(
            conversation_id,
            role="assistant",
            content=completion.text,
            provider=completion.provider,
            model=completion.model,
            input_tokens=completion.input_tokens,
            output_tokens=completion.output_tokens,
        )
        return Reply(assistant.id, user_message.id, completion)

    # ------------------------------------------------------------------ streaming

    async def prepare_stream(
        self,
        *,
        user_id: str,
        request_id: str,
        conversation_id: str,
        content: str,
        temperature: float,
    ) -> PreparedStream:
        """Everything that can still fail with a normal JSON error (404...) happens here,
        BEFORE the 200 + event-stream headers are sent."""
        await self._require_owned(user_id, conversation_id)
        history = await self._repo.history(conversation_id)
        user_message = await self._repo.add_message(conversation_id, role="user", content=content)
        return PreparedStream(
            user_id=user_id,
            request_id=request_id,
            conversation_id=conversation_id,
            user_message_id=user_message.id,
            assistant_message_id=new_id(),
            messages=[*history, Message("user", content)],
            temperature=temperature,
        )

    async def stream_events(self, p: PreparedStream) -> AsyncIterator[dict[str, str]]:
        provider = self._provider
        started = time.perf_counter()
        parts: list[str] = []
        chunks = 0
        usage_in: int | None = None
        usage_out: int | None = None
        finished = False

        def latency_ms() -> int:
            return int((time.perf_counter() - started) * 1000)

        yield _event(
            "start",
            {
                "id": f"chat_{p.assistant_message_id}",
                "conversationId": p.conversation_id,
                "userMessageId": p.user_message_id,
                "provider": provider.name,
                "model": provider.model,
            },
        )
        try:
            async for chunk in provider.stream(
                p.messages, temperature=p.temperature, system=SYSTEM_PROMPT
            ):
                if chunk.text:
                    parts.append(chunk.text)
                    chunks += 1
                    yield _event("delta", {"text": chunk.text})
                if chunk.input_tokens is not None:
                    usage_in = chunk.input_tokens
                if chunk.output_tokens is not None:
                    usage_out = chunk.output_tokens

            finished = True
            tokens_in, tokens_out = self._final_tokens(p, usage_in, usage_out, chunks)
            cost = await self._persist(
                p, "".join(parts), "complete", 200, tokens_in, tokens_out, latency_ms()
            )
            yield _event(
                "done",
                {
                    "id": f"chat_{p.assistant_message_id}",
                    "usage": {"inputTokens": tokens_in, "outputTokens": tokens_out},
                    "costUsd": float(cost),
                    "latencyMs": latency_ms(),
                },
            )
        except ProviderError:
            finished = True
            logger.exception("LLM provider failed while streaming")
            tokens_in, tokens_out = self._final_tokens(p, usage_in, usage_out, chunks)
            await self._persist(
                p, "".join(parts), "error", 502, tokens_in, tokens_out, latency_ms()
            )
            yield _event("error", error_body("upstream_error", "The LLM provider failed"))
        finally:
            if not finished:
                # Client disconnected (Stop) or the task was cancelled. We are likely inside a
                # cancelled scope, so shield the save or it would be cancelled too.
                tokens_in, tokens_out = self._final_tokens(p, usage_in, usage_out, chunks)
                await self._persist(
                    p,
                    "".join(parts),
                    "cancelled",
                    STATUS_CLIENT_CLOSED,
                    tokens_in,
                    tokens_out,
                    latency_ms(),
                )

    def _final_tokens(
        self, p: PreparedStream, usage_in: int | None, usage_out: int | None, chunks: int
    ) -> tuple[int, int]:
        """Provider-reported usage when we have it, otherwise an approximation (chunk count)."""
        tokens_in = (
            usage_in
            if usage_in is not None
            else approx_tokens(" ".join(m.content for m in p.messages))
        )
        return tokens_in, usage_out if usage_out is not None else chunks

    async def _persist(
        self,
        p: PreparedStream,
        text: str,
        status: str,
        status_code: int,
        tokens_in: int,
        tokens_out: int,
        latency_ms: int,
    ) -> Decimal:
        """Save the assistant message + a usage row. Shielded: must finish even when cancelled."""
        provider = self._provider
        cost = compute_cost(self._settings, provider.name, tokens_in, tokens_out)
        with anyio.CancelScope(shield=True):
            await self._repo.add_message(
                p.conversation_id,
                role="assistant",
                content=text,
                status=status,
                provider=provider.name,
                model=provider.model,
                input_tokens=tokens_in,
                output_tokens=tokens_out,
                message_id=p.assistant_message_id,
            )
            await self._usage.record(
                user_id=p.user_id,
                request_id=p.request_id,
                route="conversation_stream",
                provider=provider.name,
                model=provider.model,
                llm_called=True,
                cache_hit=False,
                input_tokens=tokens_in,
                output_tokens=tokens_out,
                cost_usd=cost,
                latency_ms=latency_ms,
                status_code=status_code,
            )
        return cost
