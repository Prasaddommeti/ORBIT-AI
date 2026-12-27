"""SQLite database initialization and persistence layer for ORBIT AI."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from services.logging_service import get_logger
from services.security_service import contains_sensitive_content, is_sensitive_key

CURRENT_SCHEMA_VERSION = 2


class DatabaseError(RuntimeError):
    """Raised when an unrecoverable database initialization or query error occurs."""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class DatabaseManager:
    """Manages SQLite schema initialization, versioning, and safe parameterized queries."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path).resolve()
        self._initialized = False
        self._logger = get_logger("database")
        self._cache_lock = threading.Lock()
        self._history_cache: dict[tuple[str | None, int], list[dict[str, Any]]] = {}
        self._memories_cache: dict[int, list[dict[str, Any]]] = {}

    @property
    def is_initialized(self) -> bool:
        """Return True after initialize() completes successfully."""
        return self._initialized

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        """Yield a managed SQLite connection that always commits/rolls back and closes."""
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(self.db_path, timeout=10.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON;")
            yield conn
            conn.commit()
        except sqlite3.Error as exc:
            if conn is not None:
                conn.rollback()
            self._logger.error("SQLite operation failed: %s", exc)
            raise DatabaseError(f"Database operation failed: {exc}") from exc
        finally:
            if conn is not None:
                conn.close()

    def initialize(self) -> None:
        """Initialize the SQLite database and apply pending migrations idempotently."""
        if self._initialized:
            self._logger.debug("Database already initialized at %s; skipping duplicate init.", self.db_path)
            return

        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._logger.info("Initializing SQLite database at %s", self.db_path)

        with self._connection() as conn:
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    applied_at TEXT NOT NULL,
                    description TEXT NOT NULL
                );
                """
            )

            row = conn.execute("SELECT MAX(version) AS current_version FROM schema_migrations;").fetchone()
            current_version = int(row["current_version"]) if row and row["current_version"] is not None else 0

            if current_version < 1:
                self._apply_migration_v1(conn)
                current_version = 1

            if current_version < 2:
                self._apply_migration_v2(conn)
                current_version = 2

        self._initialized = True
        self._logger.info("SQLite database ready (schema v%s).", current_version)

    def _apply_migration_v1(self, conn: sqlite3.Connection) -> None:
        """Create initial Part 1 tables safely."""
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS activity_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                level TEXT NOT NULL,
                category TEXT NOT NULL,
                message TEXT NOT NULL,
                state TEXT
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_conversations_session
            ON conversations (session_id, id);
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_activity_logs_timestamp
            ON activity_logs (id DESC);
            """
        )
        conn.execute(
            """
            INSERT INTO schema_migrations (version, applied_at, description)
            VALUES (?, ?, ?);
            """,
            (1, _utc_now_iso(), "Initial Part 1 foundation tables"),
        )

    def get_schema_version(self) -> int:
        """Return the highest applied database schema version."""
        with self._connection() as conn:
            row = conn.execute("SELECT MAX(version) AS current_version FROM schema_migrations;").fetchone()
            if row and row["current_version"] is not None:
                return int(row["current_version"])
            return 0

    def list_tables(self) -> list[str]:
        """Return all user table names present in the database."""
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT name FROM sqlite_master
                WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
                ORDER BY name;
                """
            ).fetchall()
            return [str(row["name"]) for row in rows]

    def set_setting(self, key: str, value: str) -> None:
        """Persist a non-sensitive application setting using parameterized SQL."""
        if not key or not key.strip():
            raise ValueError("Setting key cannot be empty.")
        if is_sensitive_key(key):
            raise ValueError(f"Refusing to store sensitive setting '{key}' in plaintext SQLite.")

        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO app_settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at;
                """,
                (key.strip(), str(value), _utc_now_iso()),
            )

    def get_setting(self, key: str, default: str | None = None) -> str | None:
        """Fetch a setting value by key."""
        with self._connection() as conn:
            row = conn.execute(
                "SELECT value FROM app_settings WHERE key = ?;",
                (key.strip(),),
            ).fetchone()
            return str(row["value"]) if row else default

    def get_all_settings(self) -> dict[str, str]:
        """Return all persisted non-sensitive settings."""
        with self._connection() as conn:
            rows = conn.execute("SELECT key, value FROM app_settings ORDER BY key;").fetchall()
            return {str(row["key"]): str(row["value"]) for row in rows}

    def log_activity(
        self,
        level: str,
        category: str,
        message: str,
        state: str | None = None,
    ) -> int:
        """Record an application activity entry in SQLite and return its row ID."""
        with self._connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO activity_logs (timestamp, level, category, message, state)
                VALUES (?, ?, ?, ?, ?);
                """,
                (_utc_now_iso(), level.upper(), category, message, state),
            )
            return int(cursor.lastrowid or 0)

    def get_recent_activities(self, limit: int = 50) -> list[dict[str, Any]]:
        """Retrieve the most recent activity log rows, newest first."""
        safe_limit = max(1, min(limit, 500))
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT id, timestamp, level, category, message, state
                FROM activity_logs
                ORDER BY id DESC
                LIMIT ?;
                """,
                (safe_limit,),
            ).fetchall()
            return [dict(row) for row in rows]

    def add_conversation_message(self, session_id: str, role: str, content: str) -> int:
        """Store a conversation message for the given session ID."""
        with self._connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO conversations (session_id, role, content, created_at)
                VALUES (?, ?, ?, ?);
                """,
                (session_id, role, content, _utc_now_iso()),
            )
            row_id = int(cursor.lastrowid or 0)
        with self._cache_lock:
            self._history_cache.clear()
        return row_id

    def get_conversation_history(
        self,
        session_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Retrieve conversation history chronologically."""
        safe_limit = max(1, min(limit, 500))
        cache_key = (session_id, safe_limit)
        with self._cache_lock:
            cached = self._history_cache.get(cache_key)
            if cached is not None:
                return [dict(row) for row in cached]
        with self._connection() as conn:
            if session_id is not None:
                rows = conn.execute(
                    """
                    SELECT id, session_id, role, content, created_at
                    FROM conversations
                    WHERE session_id = ?
                    ORDER BY id ASC
                    LIMIT ?;
                    """,
                    (session_id, safe_limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, session_id, role, content, created_at
                    FROM conversations
                    ORDER BY id ASC
                    LIMIT ?;
                    """,
                    (safe_limit,),
                ).fetchall()
            result = [dict(row) for row in rows]
        with self._cache_lock:
            self._history_cache[cache_key] = [dict(row) for row in result]
        return result

    def clear_conversations(self) -> int:
        """Delete all stored conversation messages and return the removed row count."""
        with self._connection() as conn:
            cursor = conn.execute("DELETE FROM conversations;")
            removed = int(cursor.rowcount or 0)
        with self._cache_lock:
            self._history_cache.clear()
        return removed

    def _apply_migration_v2(self, conn: sqlite3.Connection) -> None:
        """Create long-term user-approved memories table for Part 4."""
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category TEXT NOT NULL,
                content TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'user_approved',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        conn.execute(
            """
            INSERT INTO schema_migrations (version, applied_at, description)
            VALUES (?, ?, ?);
            """,
            (2, _utc_now_iso(), "Add user-approved long-term memories table"),
        )

    def add_memory(self, category: str, content: str, source: str = "user_approved") -> int:
        """Persist a user-approved memory after rejecting sensitive credentials."""
        cleaned = content.strip()
        if not cleaned:
            raise ValueError("Memory content cannot be empty.")
        if contains_sensitive_content(cleaned):
            raise ValueError("Refusing to store sensitive passwords, tokens, or API keys in memory.")
        now = _utc_now_iso()
        with self._connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO memories (category, content, source, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?);
                """,
                (category.strip() or "general", cleaned, source, now, now),
            )
            row_id = int(cursor.lastrowid or 0)
        with self._cache_lock:
            self._memories_cache.clear()
        return row_id

    def list_memories(self, limit: int = 100) -> list[dict[str, Any]]:
        """Retrieve stored long-term memories ordered newest first."""
        safe_limit = max(1, min(limit, 500))
        with self._cache_lock:
            cached = self._memories_cache.get(safe_limit)
            if cached is not None:
                return [dict(row) for row in cached]
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT id, category, content, source, created_at, updated_at
                FROM memories
                ORDER BY id DESC
                LIMIT ?;
                """,
                (safe_limit,),
            ).fetchall()
            result = [dict(row) for row in rows]
        with self._cache_lock:
            self._memories_cache[safe_limit] = [dict(row) for row in result]
        return result

    def update_memory(self, memory_id: int, content: str, category: str | None = None) -> bool:
        """Update an existing memory entry after validating against sensitive content."""
        cleaned = content.strip()
        if not cleaned:
            raise ValueError("Memory content cannot be empty.")
        if contains_sensitive_content(cleaned):
            raise ValueError("Refusing to store sensitive passwords, tokens, or API keys in memory.")
        now = _utc_now_iso()
        with self._connection() as conn:
            if category is not None:
                cursor = conn.execute(
                    """
                    UPDATE memories
                    SET content = ?, category = ?, updated_at = ?
                    WHERE id = ?;
                    """,
                    (cleaned, category.strip() or "general", now, memory_id),
                )
            else:
                cursor = conn.execute(
                    """
                    UPDATE memories
                    SET content = ?, updated_at = ?
                    WHERE id = ?;
                    """,
                    (cleaned, now, memory_id),
                )
            changed = (cursor.rowcount or 0) > 0
        if changed:
            with self._cache_lock:
                self._memories_cache.clear()
        return changed

    def delete_memory(self, memory_id: int) -> bool:
        """Delete a single long-term memory by ID."""
        with self._connection() as conn:
            cursor = conn.execute("DELETE FROM memories WHERE id = ?;", (memory_id,))
            changed = (cursor.rowcount or 0) > 0
        if changed:
            with self._cache_lock:
                self._memories_cache.clear()
        return changed

    def clear_memories(self) -> int:
        """Delete all long-term memories."""
        with self._connection() as conn:
            cursor = conn.execute("DELETE FROM memories;")
            removed = int(cursor.rowcount or 0)
        with self._cache_lock:
            self._memories_cache.clear()
        return removed
