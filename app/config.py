"""Application settings (CLAUDE.md rule 11: secrets only from `.env`, only via this module).

Every variable in `.env.example` maps to one field here. Values come from real environment
variables first, then the `.env` file, then the defaults below.

Safety rule (M1 decision): placeholder secrets such as ``change-me`` are tolerated only when
``APP_ENV=dev``. With any other environment the app refuses to start.
"""

from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PLACEHOLDER_PREFIX = "change-me"
MIN_JWT_SECRET_LENGTH = 32  # HS256 wants a key of at least 32 bytes


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- App ---
    app_env: Literal["dev", "prod"] = "dev"
    app_host: str = "127.0.0.1"
    app_port: int = 8000
    api_base_url: str = "http://127.0.0.1:8000"  # where the NiceGUI console calls the API
    log_level: str = "INFO"
    ui_enabled: bool = True  # mount the NiceGUI test console at / (tests turn it off)

    # --- LLM ---
    llm_provider: Literal["mock", "gemini"] = "mock"
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3.5-flash-lite"
    # USD per 1M tokens. Confirm against Google's pricing page (PRD open question 3).
    price_input_per_mtok: float = 0.10
    price_output_per_mtok: float = 0.40
    # Mock provider only: pause between streamed chunks so the Stop button can be exercised.
    mock_stream_delay_ms: int = 30

    # --- Auth ---
    jwt_secret: str = "change-me-to-32+-random-bytes"
    jwt_expires_minutes: int = 60
    seed_password_alice: str = "change-me"
    seed_password_viewer: str = "change-me"
    seed_password_admin: str = "change-me"
    nicegui_storage_secret: str = "change-me"

    # --- Database ---
    database_url: str = "sqlite+aiosqlite:///./app.db"

    # --- State store (rate limit, cache, idempotency) ---
    store_backend: Literal["memory", "redis"] = "memory"  # memory => run ONE worker
    redis_url: str | None = None

    # --- Policies ---
    rate_limit_capacity: int = Field(default=20, ge=1)
    rate_limit_refill_per_minute: float = Field(default=20, gt=0)
    cache_ttl_seconds: int = 3600
    idempotency_ttl_seconds: int = 86400

    @field_validator("gemini_api_key", "redis_url", mode="before")
    @classmethod
    def _empty_is_unset(cls, value: object) -> object:
        """`GEMINI_API_KEY=` in .env arrives as "" — treat it as not set."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def _check_consistency(self) -> Self:
        if self.llm_provider == "gemini" and not self.gemini_api_key:
            raise ValueError("LLM_PROVIDER=gemini requires GEMINI_API_KEY")
        if self.store_backend == "redis" and not self.redis_url:
            raise ValueError("STORE_BACKEND=redis requires REDIS_URL")
        if self.app_env != "dev":
            self._reject_placeholder_secrets()
        return self

    def _reject_placeholder_secrets(self) -> None:
        secrets = {
            "JWT_SECRET": self.jwt_secret,
            "SEED_PASSWORD_ALICE": self.seed_password_alice,
            "SEED_PASSWORD_VIEWER": self.seed_password_viewer,
            "SEED_PASSWORD_ADMIN": self.seed_password_admin,
            "NICEGUI_STORAGE_SECRET": self.nicegui_storage_secret,
        }
        placeholders = [k for k, v in secrets.items() if v.startswith(PLACEHOLDER_PREFIX)]
        if placeholders:
            raise ValueError(
                f"APP_ENV={self.app_env}: replace placeholder values for {', '.join(placeholders)}"
            )
        if len(self.jwt_secret) < MIN_JWT_SECRET_LENGTH:
            raise ValueError(f"JWT_SECRET must be at least {MIN_JWT_SECRET_LENGTH} characters")


@lru_cache
def get_settings() -> Settings:
    return Settings()
