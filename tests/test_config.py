import pytest
from pydantic import ValidationError

from app.config import Settings
from tests.conftest import ROOT, STRONG_SECRET


def test_defaults_run_fully_offline() -> None:
    settings = Settings(_env_file=None)
    assert settings.app_env == "dev"
    assert settings.llm_provider == "mock"
    assert settings.store_backend == "memory"
    assert settings.database_url.startswith("sqlite+aiosqlite")
    assert settings.rate_limit_capacity == 20
    assert settings.rate_limit_refill_per_minute == 20
    assert settings.cache_ttl_seconds == 3600
    assert settings.idempotency_ttl_seconds == 86400


def test_env_example_is_loadable_and_offline() -> None:
    """Inline `# comments` and empty values in .env.example must parse (AC14 starts here)."""
    settings = Settings(_env_file=ROOT / ".env.example")
    assert settings.llm_provider == "mock"
    assert settings.gemini_api_key is None
    assert settings.redis_url is None
    assert settings.app_port == 8000


def test_empty_values_count_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("REDIS_URL", "   ")
    settings = Settings(_env_file=None)
    assert settings.gemini_api_key is None
    assert settings.redis_url is None


def test_gemini_requires_an_api_key() -> None:
    with pytest.raises(ValidationError, match="GEMINI_API_KEY"):
        Settings(_env_file=None, llm_provider="gemini")
    assert Settings(_env_file=None, llm_provider="gemini", gemini_api_key="k").gemini_api_key == "k"


def test_redis_backend_requires_a_url() -> None:
    with pytest.raises(ValidationError, match="REDIS_URL"):
        Settings(_env_file=None, store_backend="redis")


def test_dev_tolerates_placeholder_secrets() -> None:
    settings = Settings(_env_file=None, app_env="dev")
    assert settings.jwt_secret.startswith("change-me")


def test_prod_rejects_placeholder_secrets() -> None:
    with pytest.raises(ValidationError, match="placeholder") as error:
        Settings(_env_file=None, app_env="prod")
    assert "JWT_SECRET" in str(error.value)
    assert "SEED_PASSWORD_ALICE" in str(error.value)


def test_prod_rejects_a_short_jwt_secret() -> None:
    with pytest.raises(ValidationError, match="at least 32"):
        Settings(
            _env_file=None,
            app_env="prod",
            jwt_secret="too-short",
            seed_password_alice="a",
            seed_password_viewer="b",
            seed_password_admin="c",
            nicegui_storage_secret="d",
        )


def test_prod_accepts_real_secrets() -> None:
    settings = Settings(
        _env_file=None,
        app_env="prod",
        jwt_secret=STRONG_SECRET,
        seed_password_alice="a",
        seed_password_viewer="b",
        seed_password_admin="c",
        nicegui_storage_secret="d",
    )
    assert settings.app_env == "prod"
