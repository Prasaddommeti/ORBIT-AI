"""Long-term user-approved memory management for ORBIT AI."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from services.logging_service import get_logger
from services.security_service import contains_sensitive_content

if TYPE_CHECKING:
    from database.db_manager import DatabaseManager


@dataclass(frozen=True, slots=True)
class MemoryRecord:
    """Structured representation of a persisted long-term memory."""

    id: int
    category: str
    content: str
    source: str
    created_at: str
    updated_at: str


class MemoryManager:
    """Manages persistent SQLite memories with sensitive-data safeguards."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self._db = db_manager
        self._logger = get_logger("memory_manager")

    def save_memory(self, content: str, category: str = "general", source: str = "user_approved") -> MemoryRecord:
        """Validate and persist a user-approved memory in SQLite."""
        cleaned = " ".join(content.split()).strip()
        if not cleaned:
            raise ValueError("Memory content cannot be empty.")
        if len(cleaned) < 2:
            raise ValueError("Memory content is too short to save reliably.")
        if contains_sensitive_content(cleaned):
            raise ValueError("Cannot store passwords, tokens, or API keys in long-term memory.")

        # Deduplicate existing equivalent memories so repeat confirmations stay clean
        normalized_new = cleaned.lower().rstrip(".")
        existing_records = self.list_memories(limit=200)
        for existing in existing_records:
            if existing.content.strip().lower().rstrip(".") == normalized_new:
                self._logger.info("Memory #%d already matches '%s'; skipping duplicate insert.", existing.id, cleaned)
                return existing

        row_id = self._db.add_memory(category=category, content=cleaned, source=source)
        if row_id <= 0:
            from database.db_manager import DatabaseError

            raise DatabaseError("Memory could not be persisted to SQLite.")

        for row in self._db.list_memories(limit=10):
            if int(row["id"]) == row_id:
                return MemoryRecord(
                    id=int(row["id"]),
                    category=str(row["category"]),
                    content=str(row["content"]),
                    source=str(row["source"]),
                    created_at=str(row["created_at"]),
                    updated_at=str(row["updated_at"]),
                )
        from database.db_manager import DatabaseError

        raise DatabaseError("Persisted memory record could not be verified.")

    def list_memories(self, limit: int = 100) -> list[MemoryRecord]:
        """Return persisted long-term memories."""
        rows = self._db.list_memories(limit=limit)
        return [
            MemoryRecord(
                id=int(row["id"]),
                category=str(row["category"]),
                content=str(row["content"]),
                source=str(row["source"]),
                created_at=str(row["created_at"]),
                updated_at=str(row["updated_at"]),
            )
            for row in rows
        ]

    def update_memory(self, memory_id: int, content: str, category: str | None = None) -> bool:
        """Update an existing memory safely."""
        return self._db.update_memory(memory_id=memory_id, content=content, category=category)

    def delete_memory(self, memory_id: int) -> bool:
        """Delete a stored memory by ID."""
        return self._db.delete_memory(memory_id)

    def clear_memories(self) -> int:
        """Delete all stored memories."""
        return self._db.clear_memories()

    def format_for_prompt(self, limit: int = 15) -> str:
        """Format approved long-term memories into a concise system context block."""
        memories = self.list_memories(limit=limit)
        if not memories:
            return ""
        lines = [f"- [{m.category}] {m.content}" for m in memories]
        return "User-approved long-term memories:\n" + "\n".join(lines)
