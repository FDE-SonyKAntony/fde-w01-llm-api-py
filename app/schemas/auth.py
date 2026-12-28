"""Token endpoint models. Field names stay snake_case: RFC 6749 §5.1 fixes them
(`access_token`, `token_type`, ...), so the API's camelCase convention does not apply here."""

from pydantic import BaseModel, Field


class TokenRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    scope: str
