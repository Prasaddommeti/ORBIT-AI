"""Tests for SQLite database initialization, schema, and safe queries."""

from __future__ import annotations

import pytest

from config.settings import AppSettings
from database.db_manager import CURRENT_SCHEMA_VERSION, DatabaseManager


def test_database_initializes_tables_and_version(isolated_settings: AppSettings) -> None:
    db = DatabaseManager(isolated_settings.db_path)
    db.initialize()

    # Calling initialize twice must be idempotent without duplicating migrations
    db.initialize()

    assert db.is_initialized is True
    assert db.get_schema_version() == CURRENT_SCHEMA_VERSION

    tables = set(db.list_tables())
    assert {"app_settings", "activity_logs", "conversations", "schema_migrations"}.issubset(tables)


def test_database_persists_settings_activity_and_conversations(isolated_settings: AppSettings) -> None:
    db = DatabaseManager(isolated_settings.db_path)
    db.initialize()

    db.set_setting("theme", "dark_orbital")
    assert db.get_setting("theme") == "dark_orbital"

    row_id = db.log_activity("INFO", "TEST", "Verified activity table", state="IDLE")
    assert row_id > 0
    recent = db.get_recent_activities(limit=5)
    assert len(recent) == 1
    assert recent[0]["message"] == "Verified activity table"

    msg_id = db.add_conversation_message("sess-1", "user", "Status report")
    assert msg_id > 0
    history = db.get_conversation_history(session_id="sess-1")
    assert len(history) == 1
    assert history[0]["content"] == "Status report"


def test_database_rejects_sensitive_plaintext_settings(isolated_settings: AppSettings) -> None:
    db = DatabaseManager(isolated_settings.db_path)
    db.initialize()

    with pytest.raises(ValueError):
        db.set_setting("openai_api_key", "sk-should-not-be-stored")
