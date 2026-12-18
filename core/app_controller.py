"""Application controller orchestrating ORBIT AI lifecycle, state, and persistence."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Protocol

from PySide6.QtCore import QTimer

from config.settings import AVAILABLE_STT_PROVIDERS, AVAILABLE_THEMES, AppSettings
from core.event_manager import EventManager
from core.state import STATE_METADATA, AppState
from database.db_manager import DatabaseError, DatabaseManager
from services.logging_service import get_logger
from services.quick_actions_service import (
    QuickActionResult,
    QuickActionsService,
    StartupPreferenceService,
    get_system_health,
    play_ui_sound,
)
from services.security_service import validate_user_input
from services.voice_controller import VoiceController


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
        quick_actions: QuickActionsService | None = None,
        startup_service: StartupPreferenceService | None = None,
        voice_controller: VoiceController | None = None,
    ) -> None:
        self.settings = settings
        self.db_manager = db_manager
        self.events = event_manager
        self.quick_actions = quick_actions or QuickActionsService(
            screenshots_dir=settings.data_dir / "screenshots"
        )
        self.startup_service = startup_service or StartupPreferenceService()
        self.voice_controller = voice_controller or VoiceController(settings=settings)
        self._logger = get_logger("controller")
        self._state = AppState.INITIALIZING
        self._status_message = STATE_METADATA[AppState.INITIALIZING].default_message
        self._session_id = f"session-{uuid.uuid4().hex[:10]}"
        self._shutting_down = False
        self._idle_reset_timer = QTimer()
        self._idle_reset_timer.setSingleShot(True)
        self._idle_reset_timer.timeout.connect(self._return_to_idle_after_completion)

        # Connect Part 3 Voice Engine to Part 1 boundary; Part 4 reasoning remains unattached.
        self.voice_engine: VoiceEngineBoundary | None = self.voice_controller
        self.reasoning_engine: ReasoningEngineBoundary | None = None
        self._connect_voice_signals()

    def _connect_voice_signals(self) -> None:
        vc = self.voice_controller
        vc.voice_status_changed.connect(self._on_voice_status_changed)
        vc.level_updated.connect(self.events.voice_level_updated.emit)
        vc.voice_mode_changed.connect(self.events.voice_mode_changed.emit)
        vc.recognized_for_input.connect(self.events.voice_text_ready.emit)
        vc.continuous_utterance_ready.connect(self.submit_command)
        vc.activity_requested.connect(self._on_voice_activity)
        vc.notification_requested.connect(self.events.notification_raised.emit)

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
            self._apply_persisted_settings()
            self._record_activity(
                level="INFO",
                category="STARTUP",
                message=f"{self.settings.app_name} v{self.settings.version} initialized successfully.",
                state=AppState.IDLE.value,
            )
            self.set_state(AppState.IDLE, "System online. Part 3 Voice Interface active.")
            self.refresh_system_health()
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
            "launch_on_startup": str(self.settings.launch_on_startup).lower(),
            "sound_effects_enabled": str(self.settings.sound_effects_enabled).lower(),
            "animations_enabled": str(self.settings.animations_enabled).lower(),
            "voice_input_enabled": str(self.settings.voice_input_enabled).lower(),
            "voice_output_enabled": str(self.settings.voice_output_enabled).lower(),
            "voice_name": self.settings.voice_name,
            "speech_rate": str(self.settings.speech_rate),
            "speech_volume": str(self.settings.speech_volume),
            "microphone_device_id": self.settings.microphone_device_id,
            "stt_provider": self.settings.stt_provider,
            "log_level": self.settings.log_level,
            "ai_provider": self.settings.ai_provider.provider_name,
        }
        for key, value in defaults.items():
            if self.db_manager.get_setting(key) is None:
                self.db_manager.set_setting(key, value)
        self.db_manager.set_setting("app_version", self.settings.version)

    def _apply_persisted_settings(self) -> None:
        """Hydrate user-editable settings from SQLite into runtime AppSettings."""
        persisted = self.db_manager.get_all_settings()
        theme = persisted.get("theme")
        if theme in AVAILABLE_THEMES:
            self.settings.theme = theme
        if "launch_on_startup" in persisted:
            self.settings.launch_on_startup = persisted["launch_on_startup"].lower() == "true"
        if "sound_effects_enabled" in persisted:
            self.settings.sound_effects_enabled = persisted["sound_effects_enabled"].lower() == "true"
        if "animations_enabled" in persisted:
            self.settings.animations_enabled = persisted["animations_enabled"].lower() == "true"
        if "voice_input_enabled" in persisted:
            self.settings.voice_input_enabled = persisted["voice_input_enabled"].lower() == "true"
        if "voice_output_enabled" in persisted:
            self.settings.voice_output_enabled = persisted["voice_output_enabled"].lower() == "true"
        if "voice_name" in persisted:
            self.settings.voice_name = persisted["voice_name"]
        if "speech_rate" in persisted:
            try:
                self.settings.speech_rate = max(0.5, min(2.0, float(persisted["speech_rate"])))
            except ValueError:
                pass
        if "speech_volume" in persisted:
            try:
                self.settings.speech_volume = max(0.0, min(1.0, float(persisted["speech_volume"])))
            except ValueError:
                pass
        if "microphone_device_id" in persisted:
            self.settings.microphone_device_id = persisted["microphone_device_id"]
        stt_provider = persisted.get("stt_provider")
        if stt_provider in AVAILABLE_STT_PROVIDERS:
            self.settings.stt_provider = stt_provider

        self.voice_controller.apply_settings(self.settings)
        self.events.settings_updated.emit(self.settings.to_public_dict())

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
            user_ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
            self.db_manager.add_conversation_message(
                session_id=self._session_id,
                role="user",
                content=cleaned_text,
            )
            self.events.conversation_updated.emit(
                {
                    "session_id": self._session_id,
                    "role": "user",
                    "content": cleaned_text,
                    "created_at": user_ts,
                }
            )

            if self.reasoning_engine is not None:
                history = self.db_manager.get_conversation_history(session_id=self._session_id, limit=20)
                reply = self.reasoning_engine.generate_response(cleaned_text, history)
            else:
                reply = (
                    "Input recorded securely in local SQLite storage. "
                    "AI reasoning (Part 4) and desktop automation (Part 5) are not yet connected "
                    "in this Part 3 voice interface build."
                )

            orbit_ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
            self.db_manager.add_conversation_message(
                session_id=self._session_id,
                role="orbit",
                content=reply,
            )
            self.events.conversation_updated.emit(
                {
                    "session_id": self._session_id,
                    "role": "orbit",
                    "content": reply,
                    "created_at": orbit_ts,
                }
            )
            self._record_activity(
                level="INFO",
                category="COMMAND",
                message="User input validated and stored in conversation history.",
                state=AppState.IDLE.value,
            )
            play_ui_sound(self.settings.sound_effects_enabled, "info")
            self.set_state(AppState.IDLE, "Ready for next command.")
            if self.settings.voice_output_enabled and not self._shutting_down:
                QTimer.singleShot(0, lambda text=reply: self._speak_if_active(text))
            return True
        except Exception as exc:
            self._logger.exception("Error handling command input")
            self.set_state(AppState.ERROR, f"Command handling error: {exc}")
            self.events.notification_raised.emit("ERROR", f"Failed to process input: {exc}")
            return False

    def _speak_if_active(self, text: str) -> None:
        if not self._shutting_down and self.settings.voice_output_enabled:
            self.voice_controller.speak_response(text)

    def _on_voice_activity(self, level: str, category: str, message: str) -> None:
        if self.db_manager.is_initialized:
            self._record_activity(level=level, category=category, message=message, state=self._state.value)

    def _on_voice_status_changed(self, phase: str, detail: str) -> None:
        self._idle_reset_timer.stop()
        self.events.voice_status_changed.emit(phase, detail)
        if phase == "listening":
            self.set_state(AppState.LISTENING, detail)
        elif phase == "processing":
            self.set_state(AppState.THINKING, detail)
        elif phase == "speaking":
            self.set_state(AppState.EXECUTING, detail)
        elif phase == "completed":
            self.set_state(AppState.COMPLETED, detail)
            if not self.voice_controller.voice_mode_enabled:
                self._idle_reset_timer.start(1200)
        elif phase == "error":
            self.set_state(AppState.ERROR, detail)
            self._idle_reset_timer.start(2200)
        else:
            self.set_state(AppState.IDLE, detail)

    def request_voice_input(self) -> None:
        """Toggle explicit user-initiated microphone recording."""
        self.voice_controller.toggle_listening()

    def stop_voice_input(self) -> None:
        """Stop active microphone capture and proceed to transcription."""
        self.voice_controller.stop_listening()

    def cancel_voice_input(self) -> None:
        """Cancel active microphone recording immediately without transcribing."""
        self.voice_controller.cancel_listening()

    def stop_speaking(self) -> None:
        """Stop active text-to-speech playback immediately."""
        self.voice_controller.stop_speaking()

    def set_voice_mode(self, enabled: bool) -> None:
        """Enable or disable continuous voice conversation mode."""
        self.voice_controller.set_voice_mode(enabled)

    def update_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        """Validate, apply, and persist non-sensitive user preferences to SQLite."""
        if "theme" in updates:
            theme = str(updates["theme"]).strip()
            if theme not in AVAILABLE_THEMES:
                raise ValueError(f"Unsupported theme: {theme}")
            self.settings.theme = theme
            self.db_manager.set_setting("theme", theme)

        if "sound_effects_enabled" in updates:
            enabled = bool(updates["sound_effects_enabled"])
            self.settings.sound_effects_enabled = enabled
            self.db_manager.set_setting("sound_effects_enabled", str(enabled).lower())

        if "animations_enabled" in updates:
            enabled = bool(updates["animations_enabled"])
            self.settings.animations_enabled = enabled
            self.db_manager.set_setting("animations_enabled", str(enabled).lower())

        if "launch_on_startup" in updates:
            enabled = bool(updates["launch_on_startup"])
            try:
                self.startup_service.set_enabled(enabled)
            except OSError as exc:
                self._logger.warning("Could not update Windows startup entry: %s", exc)
                self.events.notification_raised.emit(
                    "WARNING",
                    f"Saved preference, but Windows startup registry update failed: {exc}",
                )
            self.settings.launch_on_startup = enabled
            self.db_manager.set_setting("launch_on_startup", str(enabled).lower())

        if "voice_input_enabled" in updates:
            enabled = bool(updates["voice_input_enabled"])
            self.settings.voice_input_enabled = enabled
            self.db_manager.set_setting("voice_input_enabled", str(enabled).lower())

        if "voice_output_enabled" in updates:
            enabled = bool(updates["voice_output_enabled"])
            self.settings.voice_output_enabled = enabled
            self.db_manager.set_setting("voice_output_enabled", str(enabled).lower())

        if "voice_name" in updates:
            voice_name = str(updates["voice_name"]).strip()
            self.settings.voice_name = voice_name
            self.db_manager.set_setting("voice_name", voice_name)

        if "speech_rate" in updates:
            rate = max(0.5, min(2.0, float(updates["speech_rate"])))
            self.settings.speech_rate = rate
            self.db_manager.set_setting("speech_rate", f"{rate:.2f}")

        if "speech_volume" in updates:
            volume = max(0.0, min(1.0, float(updates["speech_volume"])))
            self.settings.speech_volume = volume
            self.db_manager.set_setting("speech_volume", f"{volume:.2f}")

        if "microphone_device_id" in updates:
            device_id = str(updates["microphone_device_id"]).strip()
            self.settings.microphone_device_id = device_id
            self.db_manager.set_setting("microphone_device_id", device_id)

        if "stt_provider" in updates:
            provider = str(updates["stt_provider"]).strip()
            if provider not in AVAILABLE_STT_PROVIDERS:
                raise ValueError(f"Unsupported STT provider: {provider}")
            self.settings.stt_provider = provider
            self.db_manager.set_setting("stt_provider", provider)

        self.voice_controller.apply_settings(self.settings)
        public = self.settings.to_public_dict()
        self._record_activity(
            level="INFO",
            category="SETTINGS",
            message="Application settings updated and saved.",
            state=self._state.value,
        )
        self.events.settings_updated.emit(public)
        self.events.notification_raised.emit("INFO", "Settings saved.")
        return public

    def clear_conversations(self) -> int:
        """Delete stored conversation history after user confirmation."""
        removed = self.db_manager.clear_conversations()
        self._record_activity(
            level="INFO",
            category="CONVERSATION",
            message=f"Cleared {removed} conversation message(s).",
            state=self._state.value,
        )
        self.events.conversation_cleared.emit()
        self.events.notification_raised.emit("INFO", f"Cleared {removed} conversation message(s).")
        play_ui_sound(self.settings.sound_effects_enabled, "info")
        return removed

    def execute_quick_action(self, action_id: str) -> QuickActionResult:
        """Run an allow-listed Windows quick action cleanly with state transitions."""
        self._idle_reset_timer.stop()
        action_map = {
            "open_browser": self.quick_actions.open_browser,
            "open_explorer": self.quick_actions.open_file_explorer,
            "open_vscode": self.quick_actions.open_vscode,
            "take_screenshot": self.quick_actions.take_screenshot,
            "system_info": self.quick_actions.get_system_information,
        }
        handler = action_map.get(action_id)
        if handler is None:
            result = QuickActionResult(
                success=False,
                action_id=action_id,
                message=f"Unknown quick action: {action_id}",
            )
            self.set_state(AppState.ERROR, result.message)
            self.events.notification_raised.emit("ERROR", result.message)
            return result

        self.set_state(AppState.EXECUTING, f"Executing quick action: {action_id}...")
        result = handler()
        if result.success:
            self._record_activity(
                level="INFO",
                category="QUICK_ACTION",
                message=result.message,
                state=AppState.COMPLETED.value,
            )
            self.set_state(AppState.COMPLETED, result.message)
            self.events.notification_raised.emit("INFO", result.message)
            play_ui_sound(self.settings.sound_effects_enabled, "info")
            self._idle_reset_timer.start(1400)
        else:
            self._record_activity(
                level="WARNING",
                category="QUICK_ACTION",
                message=result.message,
                state=AppState.ERROR.value,
            )
            self.set_state(AppState.ERROR, result.message)
            self.events.notification_raised.emit("WARNING", result.message)
            play_ui_sound(self.settings.sound_effects_enabled, "warning")
            self._idle_reset_timer.start(2200)
        return result

    def _return_to_idle_after_completion(self) -> None:
        if not self._shutting_down and self._state in {AppState.COMPLETED, AppState.ERROR}:
            self.set_state(AppState.IDLE, "Core systems ready. Waiting for input.")

    def refresh_system_health(self) -> dict[str, Any]:
        """Collect and broadcast live Windows system health telemetry."""
        health = get_system_health(self.settings.data_dir)
        self.events.system_health_updated.emit(health)
        return health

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
        self._idle_reset_timer.stop()
        self.voice_controller.shutdown()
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
