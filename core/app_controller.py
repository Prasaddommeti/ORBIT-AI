"""Application controller orchestrating ORBIT AI lifecycle, state, and persistence."""

from __future__ import annotations

import uuid
from typing import Any, Protocol

from config.settings import AppSettings
from core.event_manager import EventManager
from core.state import STATE_METADATA, AppState
from database.db_manager import DatabaseError, DatabaseManager
from services.logging_service import get_logger
from services.security_service import validate_user_input


class ReasoningEngineBoundary(Protocol):
    """Integration contract for Part 4 AI reasoning engine."""

    def generate_response(self, prompt: str, history: list[dict[str, Any]]) -> str:
        """Produce a response for a validated user prompt."""


class VoiceEngineBoundary(Protocol):
    """Integration contract for Part 3 voice & wake-word engine."""

    def is_available(self) -> bool:
        """Return True when voice capture hardware and models are ready."""


class AppController:
    """Coordinates startup, state transitions, input validation, and clean shutdown."""

    def __init__(
        self,
        settings: AppSettings,
        db_manager: DatabaseManager,
        event_manager: EventManager,
    ) -> None:
        self.settings = settings
        self.db_manager = db_manager
        self.events = event_manager
        self._logger = get_logger("controller")
        self._state = AppState.INITIALIZING
        self._status_message = STATE_METADATA[AppState.INITIALIZING].default_message
        self._session_id = f"session-{uuid.uuid4().hex[:10]}"
        self._shutting_down = False

        # Future module boundaries (unattached in Part 1).
        self.voice_engine: VoiceEngineBoundary | None = None
        self.reasoning_engine: ReasoningEngineBoundary | None = None

    @property
    def state(self) -> AppState:
        """Return the current application state."""
        return self._state

    @property
    def status_message(self) -> str:
        """Return the current human-readable status message."""
        return self._status_message

    @property
    def session_id(self) -> str:
        """Return the active conversation session identifier."""
        return self._session_id

    def set_state(self, new_state: AppState, message: str | None = None) -> None:
        """Transition application state and emit a state_changed signal."""
        self._state = new_state
        resolved_message = message or STATE_METADATA[new_state].default_message
        self._status_message = resolved_message
        self._logger.info("State -> %s (%s)", new_state.value, resolved_message)
        self.events.state_changed.emit(new_state.value, resolved_message)

    def initialize(self) -> None:
        """Initialize core persistence, record startup, and transition to IDLE."""
        self.set_state(AppState.INITIALIZING, "Initializing local database and configuration...")
        try:
            self.settings.ensure_directories()
            self.db_manager.initialize()
            self._sync_default_settings()
            self._record_activity(
                level="INFO",
                category="STARTUP",
                message=f"{self.settings.app_name} v{self.settings.version} initialized successfully.",
                state=AppState.IDLE.value,
            )
            self.set_state(AppState.IDLE, "System online. Part 1 foundation active.")
            self.events.startup_completed.emit()
        except (DatabaseError, OSError) as exc:
            self._logger.exception("Critical initialization failure")
            self.set_state(AppState.ERROR, f"Startup failed: {exc}")
            self.events.notification_raised.emit("ERROR", f"Initialization error: {exc}")
            raise

    def _sync_default_settings(self) -> None:
        """Persist baseline non-sensitive configuration metadata to SQLite."""
        defaults = {
            "app_name": self.settings.app_name,
            "app_version": self.settings.version,
            "theme": self.settings.theme,
            "log_level": self.settings.log_level,
            "ai_provider": self.settings.ai_provider.provider_name,
        }
        for key, value in defaults.items():
            if self.db_manager.get_setting(key) is None:
                self.db_manager.set_setting(key, value)

    def _record_activity(
        self,
        level: str,
        category: str,
        message: str,
        state: str | None = None,
    ) -> dict[str, Any]:
        """Persist an activity log entry and notify listeners."""
        row_id = self.db_manager.log_activity(level=level, category=category, message=message, state=state)
        recent = self.db_manager.get_recent_activities(limit=1)
        entry = recent[0] if recent else {
            "id": row_id,
            "timestamp": "",
            "level": level,
            "category": category,
            "message": message,
            "state": state,
        }
        self.events.activity_recorded.emit(entry)
        return entry

    def submit_command(self, raw_text: str) -> bool:
        """Validate, persist, and acknowledge a user message without fake execution."""
        is_valid, cleaned_text, error_msg = validate_user_input(raw_text)
        if not is_valid:
            self.events.notification_raised.emit("WARNING", error_msg)
            return False

        self.set_state(AppState.THINKING, "Validating and recording input...")
        try:
            self.db_manager.add_conversation_message(
                session_id=self._session_id,
                role="user",
                content=cleaned_text,
            )
            self.events.conversation_updated.emit(
                {"session_id": self._session_id, "role": "user", "content": cleaned_text}
            )

            if self.reasoning_engine is not None:
                history = self.db_manager.get_conversation_history(session_id=self._session_id, limit=20)
                reply = self.reasoning_engine.generate_response(cleaned_text, history)
            else:
                reply = (
                    "Input recorded securely in local SQLite storage. "
                    "AI reasoning (Part 4) and desktop automation (Part 5) are not yet connected "
                    "in this Part 1 foundation build."
                )

            self.db_manager.add_conversation_message(
                session_id=self._session_id,
                role="orbit",
                content=reply,
            )
            self.events.conversation_updated.emit(
                {"session_id": self._session_id, "role": "orbit", "content": reply}
            )
            self._record_activity(
                level="INFO",
                category="COMMAND",
                message="User input validated and stored in conversation history.",
                state=AppState.IDLE.value,
            )
            self.set_state(AppState.IDLE, "Ready for next command.")
            return True
        except Exception as exc:
            self._logger.exception("Error handling command input")
            self.set_state(AppState.ERROR, f"Command handling error: {exc}")
            self.events.notification_raised.emit("ERROR", f"Failed to process input: {exc}")
            return False

    def request_voice_input(self) -> None:
        """Handle microphone placeholder action honestly without faking voice capture."""
        if self.voice_engine is not None and self.voice_engine.is_available():
            self.set_state(AppState.LISTENING, "Listening for voice input...")
            return

        message = "Voice engine and wake-word detection are scheduled for Part 3."
        self._logger.info("Voice input requested while voice engine unattached.")
        if self.db_manager.is_initialized:
            self._record_activity(
                level="INFO",
                category="VOICE",
                message=message,
                state=self._state.value,
            )
        self.events.notification_raised.emit("INFO", message)

    def load_initial_data(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Load recent activity and conversation history for initial UI hydration."""
        activities = self.db_manager.get_recent_activities(limit=25)
        conversations = self.db_manager.get_conversation_history(limit=50)
        return activities, conversations

    def report_unhandled_error(self, summary: str) -> None:
        """Surface an unexpected exception cleanly in state and notifications."""
        self.set_state(AppState.ERROR, "Unexpected error logged. See application logs.")
        self.events.notification_raised.emit("ERROR", summary)

    def shutdown(self) -> None:
        """Perform clean, idempotent controller shutdown."""
        if self._shutting_down:
            return
        self._shutting_down = True
        self._logger.info("Shutting down %s controller...", self.settings.app_name)
        if self.db_manager.is_initialized:
            try:
                self.db_manager.log_activity(
                    level="INFO",
                    category="SHUTDOWN",
                    message=f"{self.settings.app_name} shut down cleanly.",
                    state=self._state.value,
                )
            except DatabaseError:
                self._logger.warning("Could not write shutdown activity record to SQLite.")
