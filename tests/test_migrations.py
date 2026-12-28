"""The Alembic migration is the schema's source of truth — it must match the models exactly."""

from collections.abc import Callable
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy.exc import IntegrityError

from app.config import Settings
from app.core.ids import new_id
from app.db.models import Base
from tests.conftest import alembic_config

APP_TABLES = {"users", "conversations", "messages", "usage_events"}


def _sync_engine(settings: Settings) -> sa.Engine:
    return sa.create_engine(settings.database_url.replace("+aiosqlite", ""))


def test_upgrade_creates_the_data_model(
    migrated_settings: Settings, tables_in: Callable[[str], set[str]]
) -> None:
    assert tables_in(migrated_settings.database_url) == APP_TABLES | {"alembic_version"}


def test_migration_matches_the_models_with_no_drift(migrated_settings: Settings) -> None:
    """If this fails you changed a model without writing a migration (or vice versa)."""
    engine = _sync_engine(migrated_settings)
    with engine.connect() as connection:
        context = MigrationContext.configure(
            connection, opts={"compare_type": True, "compare_server_default": True}
        )
        assert compare_metadata(context, Base.metadata) == []
    engine.dispose()


def test_downgrade_removes_everything(
    migrated_settings: Settings, tables_in: Callable[[str], set[str]]
) -> None:
    command.downgrade(alembic_config(migrated_settings.database_url), "base")
    assert tables_in(migrated_settings.database_url) == {"alembic_version"}


def test_indexes_for_the_admin_window_query_exist(migrated_settings: Settings) -> None:
    engine = _sync_engine(migrated_settings)
    indexes = {i["name"] for i in sa.inspect(engine).get_indexes("usage_events")}
    engine.dispose()
    assert {"ix_usage_events_created_at", "ix_usage_events_user_id_created_at"} <= indexes


def test_database_rejects_an_invalid_message_role(migrated_settings: Settings) -> None:
    engine = _sync_engine(migrated_settings)
    now = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S.%f")  # sqlite text form
    user_id, conversation_id = new_id(), new_id()
    with engine.begin() as connection:
        connection.execute(
            sa.text(
                "INSERT INTO users (id, username, password_hash, scopes, created_at)"
                " VALUES (:id, 'u', 'h', 's', :now)"
            ),
            {"id": user_id, "now": now},
        )
        connection.execute(
            sa.text(
                "INSERT INTO conversations (id, user_id, created_at, updated_at)"
                " VALUES (:id, :user_id, :now, :now)"
            ),
            {"id": conversation_id, "user_id": user_id, "now": now},
        )
    with pytest.raises(IntegrityError), engine.begin() as connection:
        connection.execute(
            sa.text(
                "INSERT INTO messages (id, conversation_id, role, content, status, created_at)"
                " VALUES (:id, :conversation_id, 'robot', 'x', 'complete', :now)"
            ),
            {"id": new_id(), "conversation_id": conversation_id, "now": now},
        )
    engine.dispose()
