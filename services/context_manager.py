"""Conversational context builder combining ORBIT identity, memories, and recent history."""

from __future__ import annotations

from typing import TYPE_CHECKING

from config.settings import AppSettings
from services.ai_provider import AIMessage
from services.intent_detector import IntentAnalysis
from services.memory_manager import MemoryManager

if TYPE_CHECKING:
    from database.db_manager import DatabaseManager


class ContextManager:
    """Constructs bounded, persona-consistent message lists for AI providers."""

    def __init__(
        self,
        settings: AppSettings,
        db_manager: DatabaseManager,
        memory_manager: MemoryManager,
        max_history_messages: int = 20,
        max_history_chars: int = 12000,
    ) -> None:
        self._settings = settings
        self._db = db_manager
        self._memory = memory_manager
        self.max_history_messages = max_history_messages
        self.max_history_chars = max_history_chars

    def build_system_prompt(self, intent: IntentAnalysis | None = None) -> str:
        """Build ORBIT AI's consistent personality and safety prompt."""
        parts = [
            f"You are {self._settings.app_name} ({self._settings.tagline}), a native Windows desktop AI assistant.",
            "Personality: intelligent, calm, friendly, professional, direct, and concise.",
            "Rules:",
            "1. Never invent facts, tool results, or personal user details you have not been told.",
            "2. Never claim to have performed a desktop action or saved a memory unless a tool result confirms it.",
            "3. Only use provided allow-listed tools when genuinely needed. Do not propose arbitrary shell commands.",
            "4. If the user shares a fact or preference they may want remembered, ask whether they would like you to save it, or invoke the save_memory tool (which asks for explicit user approval) when they clearly confirm.",
            "5. Avoid repeating introductory greetings mid-conversation.",
        ]

        if self._settings.ai_provider.memory_enabled:
            memory_block = self._memory.format_for_prompt(limit=15)
            if memory_block:
                parts.append(memory_block)
        else:
            parts.append("Long-term memory is currently disabled by user settings.")

        if intent is not None:
            parts.append(
                f"Detected request classification: {intent.intent.value} ({intent.reason})."
            )

        return "\n\n".join(parts)

    def build_messages(
        self,
        session_id: str,
        user_text: str,
        intent: IntentAnalysis | None = None,
        include_current_user_message: bool = True,
    ) -> list[AIMessage]:
        """Assemble system prompt, bounded recent conversation history, and current user input."""
        messages: list[AIMessage] = [AIMessage(role="system", content=self.build_system_prompt(intent))]

        if self._settings.ai_provider.memory_enabled:
            history = self._db.get_conversation_history(
                session_id=session_id,
                limit=self.max_history_messages,
            )
            # Exclude the just-inserted latest user row if we append user_text explicitly below
            if include_current_user_message and history and history[-1].get("role") == "user":
                if str(history[-1].get("content", "")).strip() == user_text.strip():
                    history = history[:-1]

            selected: list[AIMessage] = []
            char_budget = self.max_history_chars
            for row in reversed(history):
                content = str(row.get("content", "")).strip()
                if not content:
                    continue
                if len(content) > char_budget and selected:
                    break
                char_budget = max(0, char_budget - len(content))
                raw_role = str(row.get("role", "user")).lower()
                role = "assistant" if raw_role in {"orbit", "assistant"} else "user"
                selected.append(AIMessage(role=role, content=content))

            messages.extend(reversed(selected))

        if include_current_user_message:
            messages.append(AIMessage(role="user", content=user_text))

        return messages
