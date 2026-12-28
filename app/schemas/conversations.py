from datetime import UTC, datetime

from pydantic import Field, field_serializer, field_validator

from app.schemas.base import CamelModel
from app.schemas.chat import Usage


def _iso_utc(value: datetime) -> str:
    """SQLite drops the timezone; stored values are always UTC, so re-attach it."""
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).isoformat()


class ConversationCreate(CamelModel):
    title: str | None = Field(default=None, max_length=200)

    @field_validator("title")
    @classmethod
    def _blank_is_none(cls, value: str | None) -> str | None:
        return (value.strip() or None) if value else None


class ConversationOut(CamelModel):
    id: str
    title: str | None
    short_id: str  # last 6 chars of the ULID — display only, never a lookup key
    created_at: datetime
    updated_at: datetime

    @field_serializer("created_at", "updated_at")
    def _serialize_dt(self, value: datetime) -> str:
        return _iso_utc(value)


class ConversationPage(CamelModel):
    items: list[ConversationOut]
    next_cursor: str | None


class MessageOut(CamelModel):
    id: str
    role: str
    content: str
    status: str  # complete | cancelled | error
    provider: str | None
    model: str | None
    input_tokens: int | None
    output_tokens: int | None
    created_at: datetime

    @field_serializer("created_at")
    def _serialize_dt(self, value: datetime) -> str:
        return _iso_utc(value)


class MessageList(CamelModel):
    items: list[MessageOut]


class MessageCreate(CamelModel):
    content: str = Field(min_length=1, max_length=20_000)
    # Chat-style default. Only temperature 0 + stream=false is cacheable (ADR-0009).
    temperature: float = Field(default=0.7, ge=0.0, le=2.0)
    stream: bool = False


class ConversationReply(CamelModel):
    id: str  # the assistant message id
    conversation_id: str
    user_message_id: str
    text: str
    provider: str
    model: str
    temperature: float
    cached: bool
    usage: Usage
    cost_usd: float
    latency_ms: int
