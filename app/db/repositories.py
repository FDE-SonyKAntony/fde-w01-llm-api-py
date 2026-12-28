"""Conversation + message persistence. Every lookup is scoped to the owner, so a foreign id is
indistinguishable from a missing one (-> 404, never 403: do not confirm that it exists)."""

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Conversation, Message, utcnow
from app.llm.base import Message as LlmMessage


class ConversationRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def create(self, user_id: str, title: str | None) -> Conversation:
        async with self._session_factory() as session:
            conversation = Conversation(user_id=user_id, title=title)
            session.add(conversation)
            await session.commit()
            return conversation

    async def get_owned(self, user_id: str, conversation_id: str) -> Conversation | None:
        async with self._session_factory() as session:
            return await session.scalar(
                select(Conversation).where(
                    Conversation.id == conversation_id, Conversation.user_id == user_id
                )
            )

    async def list_for_user(
        self, user_id: str, *, limit: int, cursor: str | None
    ) -> list[Conversation]:
        """Newest first. ULIDs sort by creation time, so the cursor is simply the last id seen."""
        query = select(Conversation).where(Conversation.user_id == user_id)
        if cursor:
            query = query.where(Conversation.id < cursor)
        async with self._session_factory() as session:
            return list(await session.scalars(query.order_by(Conversation.id.desc()).limit(limit)))

    async def messages(self, conversation_id: str) -> list[Message]:
        """Oldest first."""
        async with self._session_factory() as session:
            return list(
                await session.scalars(
                    select(Message)
                    .where(Message.conversation_id == conversation_id)
                    .order_by(Message.id)
                )
            )

    async def history(self, conversation_id: str) -> list[LlmMessage]:
        """What the model gets to see: finished messages only.

        Cancelled (partial) and failed replies are shown in the UI but not replayed to the model.
        """
        rows = [m for m in await self.messages(conversation_id) if m.status == "complete"]
        return [LlmMessage(role=m.role, content=m.content) for m in rows]  # type: ignore[arg-type]

    async def add_message(
        self,
        conversation_id: str,
        *,
        role: str,
        content: str,
        status: str = "complete",
        provider: str | None = None,
        model: str | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        message_id: str | None = None,
    ) -> Message:
        async with self._session_factory() as session:
            message = Message(
                conversation_id=conversation_id,
                role=role,
                content=content,
                status=status,
                provider=provider,
                model=model,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
            )
            if message_id:
                message.id = message_id  # pre-allocated so the SSE `start` event can name it
            session.add(message)
            await session.execute(
                update(Conversation)
                .where(Conversation.id == conversation_id)
                .values(updated_at=utcnow())
            )
            await session.commit()
            return message
