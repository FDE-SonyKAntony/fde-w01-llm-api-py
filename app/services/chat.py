"""Stateless chat (PRD F2): one prompt in, one answer out. No history is kept."""

from app.llm.base import Message
from app.services.completion import Completion, CompletionService


class ChatService:
    def __init__(self, completions: CompletionService) -> None:
        self._completions = completions

    async def chat(
        self, *, user_id: str, request_id: str, prompt: str, temperature: float
    ) -> Completion:
        return await self._completions.complete(
            user_id=user_id,
            request_id=request_id,
            route="chat",
            messages=[Message("user", prompt)],
            temperature=temperature,
            cache_input=prompt,  # exact text: never normalised (ADR-0009)
        )
