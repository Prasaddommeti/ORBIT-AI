"""Application controller orchestrating ORBIT AI lifecycle, state, and persistence."""

from __future__ import annotations

import re
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Protocol

from PySide6.QtCore import QCoreApplication, QObject, QThread, QTimer, Signal

from config.settings import (
    AVAILABLE_AI_PROVIDERS,
    AVAILABLE_EMAIL_SERVICES,
    AVAILABLE_GEMINI_LIVE_MODELS,
    AVAILABLE_GEMINI_LIVE_VOICES,
    AVAILABLE_STT_PROVIDERS,
    AVAILABLE_THEMES,
    AVAILABLE_VOICE_ENGINES,
    AppSettings,
)
from core.event_manager import EventManager
from core.state import STATE_METADATA, AppState
from core.task_context import (
    TaskContext,
    generate_email_subject,
    is_explicit_cancel,
    is_explicit_confirmation,
    is_explicit_decline,
    looks_like_explicit_new_task,
    parse_email_intent,
    parse_terminal_or_project_intent,
    parse_whatsapp_intent,
    parse_youtube_intent,
)
from database.db_manager import DatabaseError, DatabaseManager
from services.ai_engine import AIEngine
from services.context_manager import ContextManager
from services.desktop_agent_service import DesktopAgentService, parse_realtime_voice_command
from services.desktop_automation_service import DesktopAutomationService
from services.gemini_live_service import GeminiLiveService
from services.logging_service import get_logger
from services.memory_manager import MemoryManager, MemoryRecord
from services.permission_service import ToolPermissionPolicy
from services.screen_perception_service import ScreenPerceptionService
from services.user_input_monitor import UserInputMonitor
from services.visual_grounding_service import VisualGroundingService
from services.visual_mouse_service import VisualMouseService
from services.quick_actions_service import (
    QuickActionResult,
    QuickActionsService,
    StartupPreferenceService,
    check_internet_connectivity,
    get_system_health,
    play_ui_sound,
)
from services.security_service import CredentialStoreInterface, WindowsCredentialStore, validate_user_input
from services.speech_to_text import is_unclear_or_non_command_speech, is_voice_exit_command
from services.tool_registry import ToolExecutionResult, ToolRegistry
from services.voice_controller import VoiceController
from services.windows_control_service import AppDiscoveryLauncher, SafeFileManager


_TOOL_POLICY_BINDINGS: tuple[tuple[str, str], ...] = (
    ("tool_policy_open_chrome", "open_chrome"),
    ("tool_policy_open_browser", "open_browser"),
    ("tool_policy_open_file_explorer", "open_file_explorer"),
    ("tool_policy_open_vscode", "open_vscode"),
    ("tool_policy_get_system_info", "get_system_info"),
    ("tool_policy_take_screenshot", "take_screenshot"),
    ("tool_policy_save_memory", "save_memory"),
    ("tool_policy_desktop_interact", "desktop_interact"),
    ("tool_policy_prepare_email_draft", "prepare_email_draft"),
    ("tool_policy_send_email", "send_email"),
    ("tool_policy_app_control", "app_control"),
    ("tool_policy_clipboard_action", "clipboard_action"),
    ("tool_policy_keyboard_action", "keyboard_action"),
    ("tool_policy_browser_tabs", "browser_tabs"),
    ("tool_policy_manage_window", "manage_window"),
    ("tool_policy_launch_app", "launch_app"),
    ("tool_policy_ui_inspect", "ui_inspect"),
)

_CATEGORY_POLICY_BINDINGS: tuple[tuple[str, str], ...] = (
    ("perm_cat_desktop_observation", "desktop_observation"),
    ("perm_cat_app_launch_activation", "app_launch_activation"),
    ("perm_cat_keyboard_mouse_control", "keyboard_mouse_control"),
    ("perm_cat_text_typing_editing", "text_typing_editing"),
    ("perm_cat_clipboard_operations", "clipboard_operations"),
    ("perm_cat_browser_navigation_tabs", "browser_navigation_tabs"),
    ("perm_cat_scrolling_ui_inspection", "scrolling_ui_inspection"),
    ("perm_cat_file_reading", "file_reading"),
)


class ReasoningEngineBoundary(Protocol):
    """Integration contract for Part 4 AI reasoning engine."""

    def generate_response(self, prompt: str, history: list[dict[str, Any]]) -> str:
        """Produce a response for a validated user prompt."""


class VoiceEngineBoundary(Protocol):
    """Integration contract for Part 3 voice & wake-word engine."""

    def is_available(self) -> bool:
        """Return True when voice capture hardware and models are ready."""


class _LiveToolBridge(QObject):
    """Thread-safe Qt signal relay for asynchronous Live and AI tool completion."""

    tool_finished = Signal(str, int, object)  # (call_id, conversation_epoch, ToolExecutionResult)
    ai_tool_finished = Signal(str, int, object)  # (request_id, conversation_epoch, ToolExecutionResult)
    agent_approval_requested = Signal(str, str, dict)  # (req_id, tool_name, arguments)
    agent_state_updated = Signal(dict)  # thread-safe forward to EventManager.agent_status_changed
    agent_task_finished = Signal(str, str, str)  # (task_id, phase, summary)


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
        credential_store: CredentialStoreInterface | None = None,
        ai_engine: AIEngine | None = None,
        approval_handler: Callable[[str, dict[str, Any]], bool] | None = None,
        desktop_automation: DesktopAutomationService | None = None,
        gemini_live: GeminiLiveService | None = None,
        connectivity_checker: Callable[[], bool] | None = None,
    ) -> None:
        self.settings = settings
        self.db_manager = db_manager
        self.events = event_manager
        self.quick_actions = quick_actions or QuickActionsService(
            screenshots_dir=settings.data_dir / "screenshots"
        )
        self.startup_service = startup_service or StartupPreferenceService()
        self.voice_controller = voice_controller or VoiceController(settings=settings)
        self.credential_store = credential_store or WindowsCredentialStore()
        self.memory_manager = MemoryManager(db_manager=db_manager)
        self.desktop_automation = desktop_automation or DesktopAutomationService(
            quick_actions=self.quick_actions,
            preferred_email_service=settings.preferred_email_service,
        )
        self.app_launcher = AppDiscoveryLauncher()
        self.file_manager = SafeFileManager()
        self.permission_policy = ToolPermissionPolicy(
            trusted_desktop_mode=settings.trusted_desktop_mode,
            policies={tool_name: str(getattr(settings, attr)) for attr, tool_name in _TOOL_POLICY_BINDINGS},
            category_policies={cat: str(getattr(settings, attr)) for attr, cat in _CATEGORY_POLICY_BINDINGS},
            remember_approved_permissions=settings.remember_approved_permissions,
        )
        self.tool_registry = ToolRegistry(
            quick_actions=self.quick_actions,
            memory_manager=self.memory_manager,
            permission_policy=self.permission_policy,
            desktop_automation=self.desktop_automation,
            app_launcher=self.app_launcher,
            file_manager=self.file_manager,
        )
        self.context_manager = ContextManager(
            settings=settings,
            db_manager=db_manager,
            memory_manager=self.memory_manager,
        )
        self.ai_engine = ai_engine or AIEngine(
            settings=settings,
            context_manager=self.context_manager,
            tool_registry=self.tool_registry,
            credential_store=self.credential_store,
        )
        self.gemini_live = gemini_live or GeminiLiveService(
            credential_store=self.credential_store,
            audio_manager=self.voice_controller.audio_manager,
            credential_reference=settings.ai_provider.gemini_credential_reference,
        )
        self._custom_vc_without_live = voice_controller is not None and gemini_live is None
        self._live_tool_bridge = _LiveToolBridge()
        self._live_tool_bridge.tool_finished.connect(self._on_live_tool_finished)
        self._live_tool_bridge.ai_tool_finished.connect(self._on_ai_tool_finished)
        self._live_tool_bridge.agent_approval_requested.connect(self._on_agent_approval_requested)
        self._live_tool_bridge.agent_state_updated.connect(self._on_agent_state_updated)
        self._live_tool_bridge.agent_task_finished.connect(self._on_agent_task_finished)
        self._agent_approval_lock = threading.RLock()
        self._agent_approval_waiters: dict[str, tuple[threading.Event, list[bool]]] = {}
        self.screen_perception = ScreenPerceptionService()
        self.user_input_monitor = UserInputMonitor()
        self.visual_grounding = VisualGroundingService(perception=self.screen_perception)
        self.visual_mouse = VisualMouseService(
            desktop_automation=self.desktop_automation,
            perception=self.screen_perception,
            grounding=self.visual_grounding,
            input_monitor=self.user_input_monitor,
        )
        self.desktop_agent = DesktopAgentService(
            tool_registry=self.tool_registry,
            desktop_automation=self.desktop_automation,
            perception=self.screen_perception,
            input_monitor=self.user_input_monitor,
            visual_grounding=self.visual_grounding,
            visual_mouse=self.visual_mouse,
            enable_visual_grounding=True,
            provider_getter=self._get_active_agent_provider,
            approval_handler=self._request_agent_tool_approval,
        )
        self.desktop_agent.state_updated.connect(self._live_tool_bridge.agent_state_updated.emit)
        self.desktop_agent.task_finished.connect(self._live_tool_bridge.agent_task_finished.emit)
        self._conversation_epoch = 0
        self._active_ai_epoch = 0
        self._live_stream_chunks: dict[str, tuple[int, list[str]]] = {}
        self._approval_handler = approval_handler
        self._connectivity_checker = connectivity_checker or check_internet_connectivity
        self._active_stream_chunks: dict[str, list[str]] = {}
        self._stream_tts_buffers: dict[str, str] = {}
        self._stream_tts_started: set[str] = set()
        self._ai_stream_start_mono: dict[str, float] = {}
        self._ai_first_chunk_logged: set[str] = set()
        self._turn_start_mono: float = 0.0
        self._turn_first_token_logged: bool = False
        self._turn_first_audio_logged: bool = False
        self._last_submitted_norm = ""
        self._last_submitted_ts = 0.0
        self._last_finalized_reply_norm = ""
        self._last_finalized_reply_ts = 0.0
        self._last_live_user_text = ""
        self._last_live_user_ts = 0.0
        self._low_disk_warned = False
        self._task_context = TaskContext()
        self._pending_tool_args: dict[str, dict[str, Any]] = {}

        self._logger = get_logger("controller")
        self._state = AppState.INITIALIZING
        self._status_message = STATE_METADATA[AppState.INITIALIZING].default_message
        self._session_id = f"session-{uuid.uuid4().hex[:10]}"
        self._shutting_down = False
        self._idle_reset_timer = QTimer()
        self._idle_reset_timer.setSingleShot(True)
        self._idle_reset_timer.timeout.connect(self._return_to_idle_after_completion)

        self.voice_engine: VoiceEngineBoundary | None = self.voice_controller
        self.reasoning_engine: ReasoningEngineBoundary | None = self.ai_engine
        self._connect_voice_signals()
        self._connect_ai_signals()
        self._connect_live_signals()

    def set_approval_handler(self, handler: Callable[[str, dict[str, Any]], bool]) -> None:
        """Register the UI confirmation callback used for approval-gated tools."""
        self._approval_handler = handler

    def _connect_ai_signals(self) -> None:
        ai = self.ai_engine
        ai.stream_started.connect(self._on_ai_stream_started)
        ai.stream_chunk.connect(self._on_ai_stream_chunk)
        ai.stream_finished.connect(self._on_ai_stream_finished)
        ai.stream_cancelled.connect(self._on_ai_stream_cancelled)
        ai.tool_execution_requested.connect(self._on_ai_tool_requested)
        ai.notice_raised.connect(self.events.notification_raised.emit)
        ai.failed.connect(self._on_ai_failed)

    def _connect_voice_signals(self) -> None:
        vc = self.voice_controller
        vc.voice_status_changed.connect(self._on_voice_status_changed)
        vc.level_updated.connect(self.events.voice_level_updated.emit)
        vc.voice_mode_changed.connect(self.events.voice_mode_changed.emit)
        vc.wake_word_mode_changed.connect(self.events.wake_word_mode_changed.emit)
        vc.recognized_for_input.connect(self.events.voice_text_ready.emit)
        if hasattr(vc, "partial_text_ready"):
            vc.partial_text_ready.connect(self.events.voice_partial_text_ready.emit)
        vc.continuous_utterance_ready.connect(lambda text: self.submit_command(text, source="voice"))
        vc.wake_phrase_triggered.connect(self._on_wake_phrase_triggered)
        vc.activity_requested.connect(self._on_voice_activity)
        vc.notification_requested.connect(self.events.notification_raised.emit)

    def _connect_live_signals(self) -> None:
        gl = self.gemini_live
        gl.voice_phase_changed.connect(self._on_voice_status_changed)
        gl.level_updated.connect(self.events.voice_level_updated.emit)
        gl.user_transcript_ready.connect(self._on_live_user_transcript)
        gl.assistant_stream_started.connect(self._on_live_assistant_started)
        gl.assistant_stream_chunk.connect(self._on_live_assistant_chunk)
        gl.assistant_stream_finished.connect(self._on_live_assistant_finished)
        gl.assistant_stream_interrupted.connect(self._on_live_assistant_interrupted)
        gl.tool_call_requested.connect(self._on_live_tool_requested)
        gl.session_connected.connect(
            lambda model: self._record_activity(
                "INFO", "LIVE_VOICE", f"Gemini Live session active ({model}).", AppState.LISTENING.value
            )
        )
        gl.session_ended.connect(self._on_live_session_ended)
        gl.session_error.connect(self._on_live_session_error)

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

    @property
    def task_context(self) -> TaskContext:
        """Return the active multi-turn task context."""
        return self._task_context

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
            self.set_state(AppState.IDLE, "System online. Desktop & Voice Ready.")
            self.memory_manager.list_memories(limit=15)
            self.db_manager.get_conversation_history(session_id=self._session_id, limit=20)
            self.refresh_system_health()
            self._sync_live_wake_routing()
            if (
                self.settings.wake_word_enabled
                and self.settings.voice_input_enabled
                and self.voice_controller.wake_word_service.is_available
            ):
                self.voice_controller.set_wake_word_enabled(True)
            if self.settings.launch_on_startup:
                try:
                    self.startup_service.set_enabled(True)
                except OSError as exc:
                    self._logger.warning("Could not refresh Windows startup entry: %s", exc)
            self.events.startup_completed.emit()
            if hasattr(self.voice_controller, "warmup_offline_model"):
                self.voice_controller.warmup_offline_model()
            if (
                self._connectivity_checker is check_internet_connectivity
                and getattr(self.ai_engine.gemini_provider, "_client_factory", None) is None
                and self.ai_engine.gemini_provider.is_configured()
            ):
                key = self.ai_engine.gemini_provider.resolve_api_key() or ""
                if len(key) >= 20 and "fake" not in key.lower():
                    warmup_model = self.settings.ai_provider.gemini_model

                    def _bg_warmup() -> None:
                        try:
                            self._connectivity_checker()
                        except Exception:
                            pass
                        self.ai_engine.gemini_provider.warmup(model=warmup_model)

                    threading.Thread(
                        target=_bg_warmup,
                        name="orbit-gemini-warmup",
                        daemon=True,
                    ).start()
                    if self.settings.voice_output_enabled and hasattr(self.voice_controller, "prewarm_tts"):
                        self.voice_controller.prewarm_tts()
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
            "minimize_to_tray": str(self.settings.minimize_to_tray).lower(),
            "sound_effects_enabled": str(self.settings.sound_effects_enabled).lower(),
            "animations_enabled": str(self.settings.animations_enabled).lower(),
            "voice_input_enabled": str(self.settings.voice_input_enabled).lower(),
            "voice_output_enabled": str(self.settings.voice_output_enabled).lower(),
            "wake_word_enabled": str(self.settings.wake_word_enabled).lower(),
            "voice_name": self.settings.voice_name,
            "speech_rate": str(self.settings.speech_rate),
            "speech_volume": str(self.settings.speech_volume),
            "microphone_device_id": self.settings.microphone_device_id,
            "audio_output_device_id": self.settings.audio_output_device_id,
            "mic_sensitivity": str(self.settings.mic_sensitivity),
            "playback_tail_delay_ms": str(self.settings.playback_tail_delay_ms),
            "voice_barge_in_enabled": str(self.settings.voice_barge_in_enabled).lower(),
            "stop_speaking_shortcut": self.settings.stop_speaking_shortcut,
            "stt_provider": self.settings.stt_provider,
            "voice_engine_mode": self.settings.voice_engine_mode,
            "gemini_live_model": self.settings.gemini_live_model,
            "gemini_live_voice": self.settings.gemini_live_voice,
            "preferred_email_service": self.settings.preferred_email_service,
            "trusted_desktop_mode": str(self.settings.trusted_desktop_mode).lower(),
            "remember_approved_permissions": str(self.settings.remember_approved_permissions).lower(),
            **{attr: str(getattr(self.settings, attr)) for attr, _ in _TOOL_POLICY_BINDINGS},
            **{attr: str(getattr(self.settings, attr)) for attr, _ in _CATEGORY_POLICY_BINDINGS},
            "log_level": self.settings.log_level,
            "ai_provider": self.settings.ai_provider.provider_name,
            "ai_gemini_model": self.settings.ai_provider.gemini_model,
            "ai_model": self.settings.ai_provider.model_name,
            "ai_endpoint_url": self.settings.ai_provider.endpoint_url,
            "ai_ollama_endpoint_url": self.settings.ai_provider.ollama_endpoint_url,
            "ai_ollama_model": self.settings.ai_provider.ollama_model,
            "ai_temperature": str(self.settings.ai_provider.temperature),
            "ai_max_tokens": str(self.settings.ai_provider.max_tokens),
            "ai_streaming_enabled": str(self.settings.ai_provider.streaming_enabled).lower(),
            "ai_memory_enabled": str(self.settings.ai_provider.memory_enabled).lower(),
            "ai_ollama_fallback_enabled": str(self.settings.ai_provider.ollama_fallback_enabled).lower(),
        }
        for key, value in defaults.items():
            if self.db_manager.get_setting(key) is None:
                self.db_manager.set_setting(key, value)
        # Part 8 one-time upgrade: enable Trusted Automation Mode on existing pre-Part-8 databases
        # once without overriding explicit user toggles on later restarts.
        if self.db_manager.get_setting("trusted_automation_migrated_v8") is None:
            if self.settings.trusted_desktop_mode and self.db_manager.get_setting("trusted_desktop_mode") == "false":
                self.db_manager.set_setting("trusted_desktop_mode", "true")
            self.db_manager.set_setting("trusted_automation_migrated_v8", "true")
        if self.db_manager.get_setting("wake_word_migrated_v9") is None:
            if self.settings.wake_word_enabled and self.db_manager.get_setting("wake_word_enabled") == "false":
                self.db_manager.set_setting("wake_word_enabled", "true")
            self.db_manager.set_setting("wake_word_migrated_v9", "true")
        if self.db_manager.get_setting("speech_rate_migrated_v051") is None:
            saved_rate = (self.db_manager.get_setting("speech_rate") or "").strip()
            if saved_rate in {"0.93", "0.930"}:
                self.db_manager.set_setting("speech_rate", "1.15")
            self.db_manager.set_setting("speech_rate_migrated_v051", "true")
        self.db_manager.set_setting("app_version", self.settings.version)

    def _apply_persisted_settings(self) -> None:
        """Hydrate user-editable settings from SQLite into runtime AppSettings."""
        persisted = self.db_manager.get_all_settings()
        theme = persisted.get("theme")
        if theme in AVAILABLE_THEMES:
            self.settings.theme = theme
        if "launch_on_startup" in persisted:
            self.settings.launch_on_startup = persisted["launch_on_startup"].lower() == "true"
        if "start_minimized_to_tray" in persisted:
            self.settings.start_minimized_to_tray = persisted["start_minimized_to_tray"].lower() == "true"
        if "onboarding_completed" in persisted:
            self.settings.onboarding_completed = persisted["onboarding_completed"].lower() == "true"
        if "offline_mode_only" in persisted:
            self.settings.offline_mode_only = persisted["offline_mode_only"].lower() == "true"
        if "auto_check_updates" in persisted:
            self.settings.auto_check_updates = persisted["auto_check_updates"].lower() == "true"
        if "auto_download_updates" in persisted:
            self.settings.auto_download_updates = persisted["auto_download_updates"].lower() == "true"
        if "update_manifest_url" in persisted:
            self.settings.update_manifest_url = persisted["update_manifest_url"].strip()
        if "update_allowed_hosts" in persisted:
            self.settings.update_allowed_hosts = persisted["update_allowed_hosts"].strip()
        if "update_remind_after" in persisted:
            self.settings.update_remind_after = persisted["update_remind_after"].strip()
        if "update_skipped_version" in persisted:
            self.settings.update_skipped_version = persisted["update_skipped_version"].strip()
        if "minimize_to_tray" in persisted:
            self.settings.minimize_to_tray = persisted["minimize_to_tray"].lower() == "true"
        if "sound_effects_enabled" in persisted:
            self.settings.sound_effects_enabled = persisted["sound_effects_enabled"].lower() == "true"
        if "animations_enabled" in persisted:
            self.settings.animations_enabled = persisted["animations_enabled"].lower() == "true"
        if "voice_input_enabled" in persisted:
            self.settings.voice_input_enabled = persisted["voice_input_enabled"].lower() == "true"
        if "voice_output_enabled" in persisted:
            self.settings.voice_output_enabled = persisted["voice_output_enabled"].lower() == "true"
        if "wake_word_enabled" in persisted:
            self.settings.wake_word_enabled = persisted["wake_word_enabled"].lower() == "true"
        if "trusted_desktop_mode" in persisted:
            self.settings.trusted_desktop_mode = persisted["trusted_desktop_mode"].lower() == "true"
            self.permission_policy.set_trusted_desktop_mode(self.settings.trusted_desktop_mode)
        if "remember_approved_permissions" in persisted:
            self.settings.remember_approved_permissions = persisted["remember_approved_permissions"].lower() == "true"
            self.permission_policy.set_remember_approved_permissions(self.settings.remember_approved_permissions)
        for attr, tool_name in _TOOL_POLICY_BINDINGS:
            if attr in persisted:
                resolved = self.permission_policy.set_policy(tool_name, persisted[attr])
                setattr(self.settings, attr, resolved)
        for attr, cat_name in _CATEGORY_POLICY_BINDINGS:
            if attr in persisted:
                resolved_cat = self.permission_policy.set_category_policy(cat_name, persisted[attr])
                setattr(self.settings, attr, resolved_cat)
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
        if "audio_output_device_id" in persisted:
            self.settings.audio_output_device_id = persisted["audio_output_device_id"]
        if "mic_sensitivity" in persisted:
            try:
                self.settings.mic_sensitivity = max(0.5, min(1.5, float(persisted["mic_sensitivity"])))
            except ValueError:
                pass
        if "playback_tail_delay_ms" in persisted:
            try:
                self.settings.playback_tail_delay_ms = max(150, min(1500, int(persisted["playback_tail_delay_ms"])))
            except ValueError:
                pass
        if "voice_barge_in_enabled" in persisted:
            self.settings.voice_barge_in_enabled = persisted["voice_barge_in_enabled"].lower() == "true"
        if "stop_speaking_shortcut" in persisted and persisted["stop_speaking_shortcut"].strip():
            self.settings.stop_speaking_shortcut = persisted["stop_speaking_shortcut"].strip()
        stt_provider = persisted.get("stt_provider")
        if stt_provider in AVAILABLE_STT_PROVIDERS:
            self.settings.stt_provider = stt_provider
        voice_engine = persisted.get("voice_engine_mode")
        if voice_engine in AVAILABLE_VOICE_ENGINES:
            self.settings.voice_engine_mode = voice_engine
        if persisted.get("gemini_live_model"):
            self.settings.gemini_live_model = persisted["gemini_live_model"]
        live_voice = persisted.get("gemini_live_voice")
        if live_voice in AVAILABLE_GEMINI_LIVE_VOICES:
            self.settings.gemini_live_voice = live_voice
        email_svc = persisted.get("preferred_email_service")
        if email_svc in AVAILABLE_EMAIL_SERVICES:
            self.settings.preferred_email_service = email_svc
            self.desktop_automation.preferred_email_service = email_svc

        ai_cfg = self.settings.ai_provider
        ai_provider = persisted.get("ai_provider")
        if ai_provider in AVAILABLE_AI_PROVIDERS:
            ai_cfg.provider_name = ai_provider
        if persisted.get("ai_gemini_model"):
            ai_cfg.gemini_model = persisted["ai_gemini_model"]
        if persisted.get("ai_model"):
            ai_cfg.model_name = persisted["ai_model"]
        if persisted.get("ai_endpoint_url"):
            ai_cfg.endpoint_url = persisted["ai_endpoint_url"]
        if persisted.get("ai_ollama_endpoint_url"):
            ai_cfg.ollama_endpoint_url = persisted["ai_ollama_endpoint_url"]
        if persisted.get("ai_ollama_model"):
            ai_cfg.ollama_model = persisted["ai_ollama_model"]
        if "ai_temperature" in persisted:
            try:
                ai_cfg.temperature = max(0.0, min(1.5, float(persisted["ai_temperature"])))
            except ValueError:
                pass
        if "ai_max_tokens" in persisted:
            try:
                ai_cfg.max_tokens = max(100, min(4000, int(persisted["ai_max_tokens"])))
            except ValueError:
                pass
        if "ai_streaming_enabled" in persisted:
            ai_cfg.streaming_enabled = persisted["ai_streaming_enabled"].lower() == "true"
        if "ai_memory_enabled" in persisted:
            ai_cfg.memory_enabled = persisted["ai_memory_enabled"].lower() == "true"
        if "ai_ollama_fallback_enabled" in persisted:
            ai_cfg.ollama_fallback_enabled = persisted["ai_ollama_fallback_enabled"].lower() == "true"

        self.voice_controller.apply_settings(self.settings)
        self.ai_engine.apply_settings(self.settings)
        self.gemini_live.update_audio_preferences(
            volume=self.settings.speech_volume,
            output_device_id=self.settings.audio_output_device_id,
            playback_tail_delay_ms=self.settings.playback_tail_delay_ms,
            voice_barge_in_enabled=self.settings.voice_barge_in_enabled,
        )
        self._sync_live_wake_routing()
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

    def _is_ai_provider_ready(self) -> bool:
        """Return True if an async AI reasoning provider should handle the request."""
        cfg = self.settings.ai_provider
        if cfg.provider_name in {"gemini", "openai", "ollama"}:
            return True
        return (
            self.ai_engine.gemini_provider.is_configured()
            or self.ai_engine.openai_provider.is_configured()
        )

    @staticmethod
    def _friendly_ai_error(raw_error: str) -> str:
        """Convert detailed provider errors into clean user-facing conversation messages."""
        low = raw_error.lower()
        if "503" in raw_error or "temporarily unavailable" in low or "high demand" in low:
            return "Google Gemini is temporarily busy (service 503). Please try again in a moment."
        if "429" in raw_error or "rate limit" in low or "quota" in low:
            return "AI usage rate limit or quota reached. Please wait briefly or check your provider settings."
        if "401" in raw_error or "403" in raw_error or "authentication" in low or "api key not valid" in low:
            return "AI authentication failed. Check your API key in Settings -> AI Configuration."
        if "thought_signature" in low:
            return "Google Gemini rejected the tool turn payload. Technical details have been logged."
        if "network" in low or "timed out" in low or "not reachable" in low or "connection" in low or "getaddrinfo" in low:
            return (
                "No internet connection or AI service unreachable. Offline commands (Chrome, File Explorer, "
                "VS Code, screenshots, system info) still work; online Gemini features require internet."
            )
        clean = raw_error.strip()
        if len(clean) > 180:
            clean = clean[:177].rstrip() + "..."
        return f"Unable to complete AI request: {clean}"

    def _try_offline_utility_reply(self, cleaned_text: str) -> str | None:
        """Handle basic local clock/date/offline-help queries safely without internet."""
        low = " ".join(cleaned_text.lower().split()).rstrip(".!?")
        if re.match(r"^(?:hey\s+)?orbit$", low):
            return "Yes, I am listening. How can I help?"
        if re.match(r"^(?:what\s+time\s+is\s+it|current\s+time|tell\s+me\s+the\s+time)$", low):
            return f"The current local time is {datetime.now().strftime('%I:%M %p')}."
        if re.match(
            r"^(?:what(?:'s|\s+is)\s+(?:today'?s\s+)?date|what\s+date\s+is\s+it|today'?s\s+date|current\s+date|what\s+day\s+is\s+(?:it|today))$",
            low,
        ):
            return f"Today is {datetime.now().strftime('%A, %B %d, %Y')}."
        if re.match(r"^(?:offline\s+help|what\s+can\s+you\s+do\s+offline)$", low):
            return (
                "While offline, I can listen for 'Hey ORBIT' via offline Vosk, run desktop commands "
                "(open Chrome, default browser, File Explorer, VS Code, take screenshot, system info), "
                "check current time/date, and speak via local Windows TTS. Online Gemini chat requires internet."
            )
        return None

    _KNOWN_WEBSITES = {
        "youtube": "https://www.youtube.com",
        "google": "https://www.google.com",
        "gmail": "https://mail.google.com",
        "chatgpt": "https://chatgpt.com",
        "github": "https://github.com",
        "linkedin": "https://www.linkedin.com",
        "whatsapp web": "https://web.whatsapp.com",
    }

    def _try_match_local_command(self, cleaned_text: str) -> tuple[str, dict[str, Any]] | None:
        """Match unambiguous direct desktop/website commands without invoking Gemini."""
        stripped_raw = re.sub(r"^(?:hey\s+)?orbit[,:\s]+", "", " ".join(cleaned_text.split()).strip(), flags=re.I).strip()
        low = stripped_raw.lower().rstrip(".!?")

        if re.match(
            r"^(?:tell\s+me\s+)?(?:which|what)\s+(?:application|app|program|window)\s+is\s+(?:currently\s+)?(?:active|open|in\s+focus)$",
            low,
        ):
            return "ui_inspect", {"action": "active_window"}

        if re.match(r"^(?:please\s+)?select\s+all(?:\s+text)?$", low):
            return "keyboard_action", {"shortcut": "ctrl+a"}

        if re.match(r"^(?:please\s+)?save\s+(?:the\s+)?(?:current\s+)?file$", low):
            return "keyboard_action", {"shortcut": "ctrl+s"}

        if re.match(r"^(?:please\s+)?copy\s+(?:the\s+)?selected\s+(?:code|text|content)$", low):
            return "clipboard_action", {"action": "copy_selected"}

        shortcut_match = re.match(r"^(?:please\s+)?(?:press|hit|send)\s+(.+)$", low)
        if shortcut_match:
            from services.desktop_automation_service import ALLOWED_SHORTCUTS, normalize_shortcut

            norm_shortcut = normalize_shortcut(shortcut_match.group(1).strip())
            if norm_shortcut in ALLOWED_SHORTCUTS:
                return "keyboard_action", {"shortcut": norm_shortcut}

        # Paste commands into Antigravity / other applications (NEVER auto-submits!)
        paste_inline_match = re.match(
            r"^(?:please\s+)?paste(?:\s+this(?:\s+prompt|\s+text|\s+code)?)?\s+(?:into|in|to)\s+([a-z0-9 ._+-]+?)\s*[:\-]\s*(.+)$",
            stripped_raw,
            flags=re.I | re.S,
        )
        if paste_inline_match:
            target_app = paste_inline_match.group(1).strip()
            pasted_body = paste_inline_match.group(2).strip()
            if pasted_body:
                return "clipboard_action", {
                    "action": "paste",
                    "window_title": target_app,
                    "text": pasted_body,
                    "restore_clipboard": False,
                }

        paste_cb_match = re.match(
            r"^(?:please\s+)?paste(?:\s+(?:the\s+)?(?:clipboard|this\s+prompt|this\s+text|it))?\s+(?:into|in|to)\s+([a-z0-9 ._+-]+)$",
            low,
        )
        if paste_cb_match:
            target_app = paste_cb_match.group(1).strip()
            return "clipboard_action", {
                "action": "paste",
                "window_title": target_app,
            }

        switch_app_match = re.match(
            r"^(?:please\s+)?(?:switch\s+to|activate|focus|bring\s+up)\s+([a-z0-9 ._+-]+)$",
            low,
        )
        if switch_app_match:
            target_app = switch_app_match.group(1).strip()
            if target_app in {
                "antigravity",
                "anti-gravity",
                "anti gravity",
                "google antigravity",
                "chrome",
                "google chrome",
                "edge",
                "microsoft edge",
                "whatsapp",
                "vs code",
                "vscode",
                "windows terminal",
                "terminal",
                "powershell",
                "notepad",
            }:
                if "antigravity" in target_app or "anti-gravity" in target_app or "anti gravity" in target_app:
                    target_app = "Antigravity"
                return "app_control", {"action": "activate", "app_name": target_app}

        open_app_match = re.match(
            r"^(?:please\s+)?(?:open|launch|start)\s+(google\s+antigravity|anti[-\s]?gravity|antigravity|microsoft\s+edge|edge|whatsapp(?:\s+desktop)?|notepad)$",
            low,
        )
        if open_app_match:
            target_app = open_app_match.group(1).strip()
            if "antigravity" in target_app or "anti-gravity" in target_app or "anti gravity" in target_app:
                target_app = "Antigravity"
            return "app_control", {"action": "launch", "app_name": target_app}

        exec_cmd_match = re.match(
            r"^(?:please\s+)?(?:run|execute)\s+(?:the\s+)?(?:powershell|terminal)\s+(?:command\s+)?[:\-]?\s*(.+)$",
            stripped_raw,
            flags=re.I | re.S,
        )
        if exec_cmd_match:
            cmd_body = exec_cmd_match.group(1).strip()
            if cmd_body:
                return "execute_command", {"command": cmd_body, "shell": "powershell"}

        exec_generic_match = re.match(
            r"^(?:please\s+)?execute\s+command\s*[:\-]?\s*(.+)$",
            stripped_raw,
            flags=re.I | re.S,
        )
        if exec_generic_match:
            cmd_body = exec_generic_match.group(1).strip()
            if cmd_body:
                return "execute_command", {"command": cmd_body, "shell": "powershell"}

        slow_scroll_match = re.match(
            r"^(?:please\s+)?scroll\s+(?:slowly\s+(up|down|page\s+up|page\s+down)|(up|down|page\s+up|page\s+down)\s+slowly)$",
            low,
        )
        if slow_scroll_match:
            raw_dir = (slow_scroll_match.group(1) or slow_scroll_match.group(2) or "down").strip()
            dir_norm = raw_dir.replace(" ", "_")
            return "desktop_interact", {
                "window_title": "",
                "action": "scroll",
                "direction": dir_norm,
                "speed": "slow",
                "amount": 3,
            }

        web_search_match = re.match(
            r"^(?:please\s+)?(?:search\s+(?:the\s+web\s+|on\s+google\s+|google\s+)?for|look\s+up)\s+(.+)$",
            stripped_raw.rstrip(".!?"),
            flags=re.I,
        )
        if web_search_match:
            search_query = web_search_match.group(1).strip()
            if search_query and not re.search(r"\b(?:on\s+youtube|song|music|video|in\s+whatsapp|in\s+files)\b", search_query, flags=re.I):
                return "web_search", {"query": search_query}

        local_patterns: tuple[tuple[re.Pattern[str], str], ...] = (
            (re.compile(r"^(?:please\s+)?(?:open|launch|start)\s+(?:google\s+)?chrome(?:\s+browser)?$"), "open_chrome"),
            (
                re.compile(r"^(?:please\s+)?(?:open|launch|start)\s+(?:my\s+)?(?:default\s+)?(?:web\s+)?browser$"),
                "open_browser",
            ),
            (
                re.compile(r"^(?:please\s+)?(?:open|show|launch)\s+(?:windows\s+)?(?:file\s+)?explorer$"),
                "open_file_explorer",
            ),
            (
                re.compile(r"^(?:please\s+)?(?:open|launch|start)\s+(?:vs\s*code|vscode|visual\s+studio\s+code)$"),
                "open_vscode",
            ),
            (
                re.compile(r"^(?:please\s+)?(?:take|capture|grab)\s+(?:a\s+)?screenshot$"),
                "take_screenshot",
            ),
            (
                re.compile(
                    r"^(?:please\s+)?(?:show|get|check|display)?\s*(?:system\s+info(?:rmation)?|system\s+health)$"
                ),
                "get_system_info",
            ),
        )
        for pattern, tool_name in local_patterns:
            if pattern.match(low):
                return tool_name, {}

        # Chrome new tab / separate window without requiring a URL upfront
        if re.match(r"^(?:please\s+)?(?:open|create)\s+(?:a\s+)?new\s+(?:chrome\s+|browser\s+)?tab$", low):
            return "browser_tabs", {"action": "open_new_tab", "url": ""}

        if re.match(r"^(?:please\s+)?(?:open|create)\s+(?:a\s+)?(?:new|separate)\s+(?:chrome|browser)\s+window$", low):
            return "browser_tabs", {"action": "open_new_window", "url": ""}

        # Chrome current page refresh (preserves active tab)
        if re.match(
            r"^(?:please\s+)?(?:refresh|reload)(?:\s+(?:this|the|current|active))?(?:\s+(?:page|tab|browser|chrome|website))?$",
            low,
        ):
            return "browser_tabs", {"action": "refresh"}

        # Explicit YouTube Home button click (distinct from 'open YouTube' navigation!)
        if re.match(
            r"^(?:please\s+)?click\s+(?:the\s+)?(?:youtube\s+home(?:\s+button)?|home\s+(?:button\s+)?(?:on|in)\s+youtube)$",
            low,
        ):
            return "desktop_interact", {
                "window_title": "Chrome",
                "action": "click",
                "control_name": "YouTube Home",
            }

        # YouTube homepage / search queries
        if re.match(r"^(?:please\s+)?search\s+(?:on\s+)?youtube$", low):
            return "desktop_interact", {
                "window_title": "Chrome",
                "action": "navigate",
                "url": "https://www.youtube.com",
            }
        yt_search_q = re.match(
            r"^(?:please\s+)?search\s+(?:on\s+)?youtube\s+(?:for\s+)?(.+)$",
            stripped_raw.rstrip(".!?"),
            flags=re.I,
        )
        if yt_search_q:
            topic = yt_search_q.group(1).strip()
            if topic:
                return "youtube_control", {"action": "play_song", "query": topic}

        # Run QuickFixe project even if user omits the word "project" or says "my QuickFixe project"
        if re.match(r"^(?:please\s+)?(?:run|start|launch)\s+(?:(?:my|the)\s+)?quick\s*fixe?(?:\s+(?:project|app|server|dev\s+server))?$", low):
            return "run_project", {"project_name": "QuickFixe"}

        # Open QuickFixe in Chrome using dynamic detected localhost port (default 5173)
        if re.match(
            r"^(?:please\s+)?open\s+quick\s*fixe(?:\s+(?:app|customer|website))?(?:\s+in\s+(?:chrome|browser))?$",
            low,
        ):
            info = self.tool_registry.terminal_project.detect_running_project_url("QuickFixe")
            target_url = str(info.get("url") or "http://localhost:5173")
            return "desktop_interact", {
                "window_title": "Chrome",
                "action": "navigate",
                "url": target_url,
            }

        # Locate customer login mobile number field without inventing or typing any value
        if re.match(
            r"^(?:please\s+)?(?:find|locate|select|focus)\s+(?:the\s+)?(?:customer\s+login\s+)?(?:mobile|phone)(?:\s+number)?\s+(?:field|input|box)$",
            low,
        ):
            return "ui_inspect", {
                "action": "find",
                "window_title": "Chrome",
                "control_type": "EditControl",
                "name": "mobile",
            }

        # Type text into selected field, Antigravity, or Notepad
        type_sel_m = re.match(
            r"^(?:please\s+)?type\s+(.+?)\s+(?:into|in)\s+(?:the\s+)?(selected\s+(?:text\s+)?field|focused\s+field|current\s+field|antigravity|notepad|mobile\s+(?:number\s+)?field|phone\s+(?:number\s+)?field)$",
            stripped_raw,
            flags=re.I | re.S,
        )
        if type_sel_m:
            raw_val = type_sel_m.group(1).strip()
            dest = type_sel_m.group(2).strip().lower()
            if "mobile" in dest or "phone" in dest:
                from services.speech_to_text import extract_dictated_mobile_number

                digits = extract_dictated_mobile_number(raw_val)
                val_to_type = digits or raw_val
                return "desktop_interact", {
                    "window_title": "Chrome",
                    "action": "type",
                    "control_name": "mobile",
                    "text": val_to_type,
                    "press_enter": False,
                }
            if "antigravity" in dest:
                target_w = "Antigravity"
            elif "notepad" in dest:
                target_w = "Notepad"
            else:
                target_w = ""
            ctrl_n = "selected field" if "selected" in dest or "focused" in dest or "current" in dest else ""
            return "desktop_interact", {
                "window_title": target_w,
                "action": "type",
                "control_name": ctrl_n,
                "text": raw_val,
                "press_enter": False,
            }

        type_colon_m = re.match(
            r"^(?:please\s+)?type(?:\s+text)?\s*:\s*(.+)$",
            stripped_raw,
            flags=re.I | re.S,
        )
        if type_colon_m:
            raw_val = type_colon_m.group(1).strip()
            if raw_val:
                return "desktop_interact", {
                    "window_title": "",
                    "action": "type",
                    "control_name": "selected field",
                    "text": raw_val,
                    "press_enter": False,
                }

        site_match = re.match(
            r"^(?:please\s+)?(?:open|launch|start|go\s+to|visit|navigate\s+to)\s+"
            r"((?:https?://)?localhost(?::\d{2,5})?(?:/[^\s]*)?|[a-z0-9.\-]+(?:\s+web)?)"
            r"(?:\s+(?:in|on)\s+(?:google\s+chrome|chrome|web\s+browser|browser))?$",
            low,
        )
        if site_match:
            target = site_match.group(1).strip()
            if target == "whatsapp" and ("chrome" in low or "browser" in low):
                return "desktop_interact", {
                    "window_title": "Chrome",
                    "action": "navigate",
                    "url": "https://web.whatsapp.com",
                }
            if target in self._KNOWN_WEBSITES:
                return "desktop_interact", {
                    "window_title": "Chrome",
                    "action": "navigate",
                    "url": self._KNOWN_WEBSITES[target],
                }
            if target.startswith(("http://", "https://")):
                return "desktop_interact", {
                    "window_title": "Chrome",
                    "action": "navigate",
                    "url": target,
                }
            if target.startswith("localhost"):
                return "desktop_interact", {
                    "window_title": "Chrome",
                    "action": "navigate",
                    "url": f"http://{target}",
                }
            if re.match(r"^[a-z0-9-]+\.(?:com|org|net|ai|io|edu|gov)$", target):
                return "desktop_interact", {
                    "window_title": "Chrome",
                    "action": "navigate",
                    "url": f"https://{target}",
                }

        # --------------------------------------------------------------
        # Part 7.3: Chrome Tab & Window Management + Scroll + Targeted UI
        # --------------------------------------------------------------
        def _resolve_site_url(site_tok: str) -> str:
            t = site_tok.strip().lower()
            if t in self._KNOWN_WEBSITES:
                return self._KNOWN_WEBSITES[t]
            if t.startswith(("http://", "https://")):
                return t
            if t.startswith("localhost"):
                return f"http://{t}"
            if re.match(r"^[a-z0-9-]+\.(?:com|org|net|ai|io|edu|gov)$", t):
                return f"https://{t}"
            return ""

        if re.match(r"^(?:tell\s+me|list|show|what\s+are)\s+(?:all\s+)?(?:currently\s+)?open\s+(?:chrome|browser)\s+tabs$", low):
            return "browser_tabs", {"action": "list_tabs"}

        if re.match(r"^(?:please\s+)?close\s+(?:only\s+)?(?:the\s+)?(?:active|current)\s+(?:chrome\s+)?tab$", low):
            return "browser_tabs", {"action": "close_tab"}

        if re.match(r"^(?:please\s+)?(?:switch\s+to|go\s+to|open)\s+(?:the\s+)?next\s+(?:chrome\s+)?tab$", low):
            return "browser_tabs", {"action": "next_tab"}

        if re.match(r"^(?:please\s+)?(?:switch\s+to|go\s+to|go\s+back\s+to|open)\s+(?:the\s+)?previous\s+(?:chrome\s+)?tab$", low):
            return "browser_tabs", {"action": "previous_tab"}

        if re.match(r"^(?:please\s+)?(?:restore|reopen)\s+(?:the\s+)?(?:last\s+)?closed\s+(?:chrome\s+)?tab$", low):
            return "browser_tabs", {"action": "restore_tab"}

        idx_tab_m = re.match(
            r"^(?:please\s+)?(?:switch\s+to|go\s+to|open)\s+(?:the\s+)?(first|second|third|fourth|fifth|sixth|seventh|eighth|last|1st|2nd|3rd|4th|5th|6th|7th|8th|9th|\d)\s+(?:chrome\s+)?tab$",
            low,
        )
        if idx_tab_m:
            ord_map = {
                "first": 1, "1st": 1, "1": 1,
                "second": 2, "2nd": 2, "2": 2,
                "third": 3, "3rd": 3, "3": 3,
                "fourth": 4, "4th": 4, "4": 4,
                "fifth": 5, "5th": 5, "5": 5,
                "sixth": 6, "6th": 6, "6": 6,
                "seventh": 7, "7th": 7, "7": 7,
                "eighth": 8, "8th": 8, "8": 8,
                "last": 9, "9th": 9, "9": 9,
            }
            num = ord_map.get(idx_tab_m.group(1), 1)
            return "browser_tabs", {"action": "switch_tab", "tab_index": num}

        sep_win_m = re.match(
            r"^(?:please\s+)?open\s+([a-z0-9.:/\-]+)\s+in\s+(?:a\s+)?separate\s+(?:chrome\s+)?window$",
            low,
        )
        if sep_win_m:
            resolved_u = _resolve_site_url(sep_win_m.group(1))
            if resolved_u:
                return "browser_tabs", {"action": "open_new_window", "url": resolved_u}

        new_tab_m = re.match(
            r"^(?:please\s+)?(?:keep\s+(?:the\s+)?current\s+tab\s+open\s+and\s+)?open\s+([a-z0-9.:/\-]+)(?:\s+in\s+(?:a|another)\s+new\s+tab)?$",
            low,
        )
        if new_tab_m and ("new tab" in low or "keep the current tab open" in low):
            resolved_u = _resolve_site_url(new_tab_m.group(1))
            if resolved_u:
                return "browser_tabs", {"action": "open_new_tab", "url": resolved_u}

        keep_open_m = re.match(
            r"^(?:please\s+)?keep\s+(?:the\s+)?current\s+tab\s+open\s+and\s+open\s+([a-z0-9.:/\-]+)$",
            low,
        )
        if keep_open_m:
            resolved_u = _resolve_site_url(keep_open_m.group(1))
            if resolved_u:
                return "browser_tabs", {"action": "open_new_tab", "url": resolved_u}

        back_tab_m = re.match(
            r"^(?:please\s+)?(?:go\s+back\s+to|switch\s+to|focus)\s+(?:the\s+)?([a-z0-9 ._\-]+?)\s+tab$",
            low,
        )
        if back_tab_m:
            return "browser_tabs", {"action": "back_to_tab", "tab_query": back_tab_m.group(1).strip()}

        # Standalone & container scrolling (works cleanly in ChatGPT, Chrome, Antigravity, sidebar)
        scroll_m = re.match(
            r"^(?:please\s+)?scroll\s*(?:the\s+)?(sidebar|page|window|chatgpt|chrome|antigravity)?\s*(up|down|to\s+top|to\s+bottom|top|bottom|page\s+up|page\s+down)$",
            low,
        )
        if scroll_m:
            scope_tok = (scroll_m.group(1) or "").strip()
            raw_dir = scroll_m.group(2).strip().replace("to ", "").replace(" ", "_")
            target_win = ""
            ctrl_name = ""
            if scope_tok in {"chatgpt", "chrome"}:
                target_win = scope_tok
            elif scope_tok == "antigravity":
                target_win = "Antigravity"
            elif scope_tok == "sidebar":
                ctrl_name = "sidebar"
            return "desktop_interact", {
                "window_title": target_win,
                "action": "scroll",
                "direction": raw_dir,
                "control_name": ctrl_name,
            }

        # Targeted click (e.g. "Click the prompt input field in Antigravity" / "Click Recents")
        click_in_m = re.match(
            r"^(?:please\s+)?click\s+(?:the\s+)?(.+?)\s+in\s+(antigravity|chrome|google\s+chrome|chatgpt|whatsapp)$",
            low,
        )
        if click_in_m:
            return "desktop_interact", {
                "window_title": click_in_m.group(2).strip(),
                "action": "click",
                "control_name": click_in_m.group(1).strip(),
            }
        if re.match(r"^(?:please\s+)?click\s+(?:the\s+)?recents$", low):
            return "desktop_interact", {
                "window_title": "Chrome",
                "action": "click",
                "control_name": "Recents",
            }
        return None

    def _try_handle_permission_command(self, cleaned_text: str) -> str | None:
        """Handle explicit user voice/text permission grants & revocations cleanly."""
        stripped = re.sub(r"^(?:hey\s+)?orbit[,:\s]+", "", " ".join(cleaned_text.split()).strip(), flags=re.I).strip()
        low = stripped.lower().rstrip(".!?")

        if re.match(
            r"^(?:please\s+)?(?:enable|turn\s+on|activate)\s+(?:trusted\s+(?:automation|desktop)(?:\s+mode)?|trusted\s+mode)$",
            low,
        ):
            self.update_settings({"trusted_desktop_mode": True})
            return (
                "Trusted Automation Mode is enabled and saved. Ordinary desktop, Chrome, YouTube, screenshot, "
                "and dev-server tasks run without repeated prompts; protected actions still require confirmation."
            )

        if re.match(
            r"^(?:please\s+)?(?:disable|turn\s+off|deactivate)\s+(?:trusted\s+(?:automation|desktop)(?:\s+mode)?|trusted\s+mode)$",
            low,
        ):
            self.update_settings({"trusted_desktop_mode": False})
            return (
                "Trusted Automation Mode is disabled and saved. "
                "ORBIT will ask for confirmation before running desktop automation actions."
            )

        if re.match(
            r"^(?:please\s+)?(?:allow|grant|enable)\s+(?:orbit\s+(?:to\s+)?)?(?:control\s+my\s+desktop|desktop\s+control|desktop\s+permissions?)(?:\s+for\s+(?:this\s+)?session)?(?:\s+and\s+remember)?$",
            low,
        ):
            remember = "remember" in low or self.settings.remember_approved_permissions
            granted = self.grant_session_desktop_control(remember=remember)
            scope_note = "and remembered across restarts" if remember else "for this session"
            return (
                f"Desktop control is enabled {scope_note} across {len(granted)} safe categories. "
                "Sending emails or messages, overwriting/deleting files, closing windows, and submitting forms still require confirmation."
            )

        if re.match(r"^(?:please\s+)?(?:revoke|disable|clear)\s+(?:all\s+)?(?:trusted\s+)?desktop\s+permissions?$", low):
            self.revoke_trusted_permissions()
            return "Revoked all trusted and session desktop permissions. ORBIT will ask before running desktop actions."
        return None

    def grant_session_desktop_control(self, remember: bool = False) -> list[str]:
        """Grant session permissions across all non-restricted desktop control categories."""
        granted = self.permission_policy.grant_session_desktop_control()
        if remember:
            self.settings.remember_approved_permissions = True
            self.permission_policy.set_remember_approved_permissions(True)
            self.db_manager.set_setting("remember_approved_permissions", "true")
            for attr, cat_name in _CATEGORY_POLICY_BINDINGS:
                if cat_name in granted:
                    resolved = self.permission_policy.set_category_policy(cat_name, "always_allow")
                    setattr(self.settings, attr, resolved)
                    self.db_manager.set_setting(attr, resolved)
        self._record_activity(
            "INFO",
            "PERMISSION",
            f"Granted desktop control permissions ({'remembered' if remember else 'session'}) across {len(granted)} categories.",
            self._state.value,
        )
        self.events.settings_updated.emit(self.settings.to_public_dict())
        return granted

    def _request_tool_approval(self, tool_name: str, args: dict[str, Any], decision: Any = None) -> bool:
        """Invoke approval handler and apply scoped session/remembered grants safely."""
        if self._approval_handler is None:
            return False
        raw = self._approval_handler(tool_name, args)
        if isinstance(raw, bool):
            return raw
        choice = str(raw or "").strip().lower()
        restricted = bool(getattr(decision, "restricted", False))
        category = str(getattr(decision, "category", "") or "").strip().lower()

        if choice in {"allow_session_desktop", "session_desktop"} and not restricted:
            self.grant_session_desktop_control(remember=self.settings.remember_approved_permissions)
            return True
        if choice in {"allow_session_category", "session_category", "session"} and not restricted:
            if category:
                self.permission_policy.grant_session_category(category)
                if self.settings.remember_approved_permissions:
                    self.permission_policy.set_category_policy(category, "always_allow")
                    for attr, cname in _CATEGORY_POLICY_BINDINGS:
                        if cname == category:
                            setattr(self.settings, attr, "always_allow")
                            self.db_manager.set_setting(attr, "always_allow")
            else:
                self.permission_policy.grant_session_tool(tool_name)
            return True
        if choice in {"allow_remembered_category", "remember_category"} and not restricted and category:
            self.permission_policy.grant_session_category(category)
            self.permission_policy.set_category_policy(category, "always_allow")
            for attr, cname in _CATEGORY_POLICY_BINDINGS:
                if cname == category:
                    setattr(self.settings, attr, "always_allow")
                    self.db_manager.set_setting(attr, "always_allow")
            self.events.settings_updated.emit(self.settings.to_public_dict())
            return True
        return choice in {"allow_once", "allow", "yes", "true", "confirm"}

    def _execute_local_command(self, tool_name: str, arguments: dict[str, Any] | None = None) -> bool:
        """Execute a deterministic local command respecting permission policy and approval gates."""
        args = dict(arguments or {})
        decision = self.tool_registry.evaluate_permission(tool_name, arguments=args)
        if not decision.allowed:
            reply = decision.reason or f"Action '{tool_name}' is blocked by permission settings."
            self._record_activity("WARNING", "PERMISSION", reply, AppState.IDLE.value)
            return self._finalize_sync_reply(reply)

        if decision.needs_confirmation:
            self.set_state(AppState.WAITING_FOR_APPROVAL, f"Approval required for '{tool_name}'...")
            approved = self._request_tool_approval(tool_name, args, decision)
            if not approved:
                self._record_activity(
                    "INFO", "TOOL", f"User declined permission for '{tool_name}'.", AppState.IDLE.value
                )
                return self._finalize_sync_reply(f"Cancelled '{tool_name}' because permission was not granted.")

        self.set_state(AppState.EXECUTING, f"Running local action: {tool_name}...")
        res = self.tool_registry.execute_tool(tool_name, args)
        self._record_task_context_from_tool(tool_name, args, res)
        if tool_name == "prepare_email_draft" and res.success:
            reply = self._task_context.format_email_draft_summary()
        else:
            reply = res.output if res.success else (res.error or f"Could not complete '{tool_name}'.")
        return self._finalize_sync_reply(reply)

    def _record_task_context_from_tool(
        self,
        tool_name: str,
        args: dict[str, Any],
        res: ToolExecutionResult,
    ) -> None:
        """Keep TaskContext aligned with actual verified tool execution outcomes."""
        if not res.success:
            if tool_name == "youtube_control" and args.get("action") == "play_song":
                self._task_context.set_youtube_state(
                    query=str(args.get("query", "")),
                    playing=False,
                    stage="blocked",
                )
            return

        if tool_name == "youtube_control":
            act = str(args.get("action", "")).strip().lower()
            query = str(args.get("query", "")).strip()
            playing = act in {"play_song", "resume", "next", "previous"}
            if act in {"pause", "stop"}:
                playing = False
            self._task_context.set_youtube_state(
                query=query or self._task_context.youtube_query,
                title=self._task_context.youtube_title or res.output,
                playing=playing,
                stage="playing" if playing else "paused",
            )
        elif tool_name == "prepare_email_draft":
            recipient = str(args.get("recipient", "")).strip()
            body = str(args.get("body", "")).strip()
            subject = str(args.get("subject", "")).strip() or generate_email_subject(body)
            svc = str(args.get("service", "") or self.settings.preferred_email_service or "gmail")
            self._task_context.email_service = svc
            self._task_context.set_email_draft_ready(
                recipient=recipient,
                subject=subject,
                body=body,
                verified=True,
            )
        elif tool_name == "send_email":
            self._task_context.reset()
        elif tool_name == "whatsapp_prepare_message":
            det = dict(res.details or {})
            if det.get("draft_entered"):
                self._task_context.begin_whatsapp(
                    recipient=str(det.get("recipient") or args.get("selected_contact") or args.get("contact_name") or ""),
                    body=str(det.get("message") or args.get("message") or ""),
                    stage="awaiting_send_confirmation",
                )
                self._task_context.draft_verified = True
        elif tool_name == "whatsapp_send_message":
            self._task_context.reset()
        elif tool_name in {"open_terminal", "run_project"}:
            self._task_context.set_desktop_state(
                action=tool_name,
                window_title=str(args.get("project_name", "") or "Terminal"),
            )
        elif tool_name == "desktop_interact":
            act = str(args.get("action", "")).strip().lower()
            if act == "navigate":
                url = str(args.get("url", ""))
                if "youtube.com" in url.lower():
                    self._task_context.set_youtube_state(query="", title="", playing=False, stage="browsing")
                else:
                    self._task_context.set_browser_state(url=url, window_title=str(args.get("window_title", "Chrome")))
            else:
                self._task_context.set_desktop_state(action=act, window_title=str(args.get("window_title", "")))
        elif tool_name in {"open_chrome", "open_browser"}:
            self._task_context.set_browser_state(
                url=str(args.get("url", "")),
                window_title="Chrome" if tool_name == "open_chrome" else "Browser",
            )
        elif tool_name in {
            "open_file_explorer",
            "open_vscode",
            "manage_window",
            "launch_app",
            "app_control",
            "clipboard_action",
            "keyboard_action",
        }:
            self._task_context.set_desktop_state(
                action=str(args.get("action", "") or tool_name),
                window_title=str(args.get("window_title", "") or args.get("app_name", "")),
            )

    def _run_tool_sync_with_gate(self, tool_name: str, args: dict[str, Any]) -> ToolExecutionResult:
        """Evaluate permission + approval handler synchronously for multi-turn task workflows."""
        decision = self.tool_registry.evaluate_permission(tool_name, arguments=args)
        if not decision.allowed:
            reason = decision.reason or f"Action '{tool_name}' is blocked by permission settings."
            self._record_activity("WARNING", "PERMISSION", reason, AppState.IDLE.value)
            return ToolExecutionResult(False, tool_name, "", reason)
        if decision.needs_confirmation:
            self.set_state(AppState.WAITING_FOR_APPROVAL, f"Approval required for '{tool_name}'...")
            approved = self._request_tool_approval(tool_name, args, decision)
            if not approved:
                self._record_activity("INFO", "TOOL", f"User declined permission for '{tool_name}'.", AppState.IDLE.value)
                return ToolExecutionResult(False, tool_name, "", f"Cancelled '{tool_name}' because permission was not granted.")
        self.set_state(AppState.EXECUTING, f"Running action: {tool_name}...")
        res = self.tool_registry.execute_tool(tool_name, args)
        self._record_task_context_from_tool(tool_name, args, res)
        return res

    def _handle_task_context_turn(self, cleaned_text: str) -> str | None:
        """Handle explicit cancellation, multi-turn email dictation/confirmation, and YouTube controls."""
        # 1. Explicit cancellation of active task
        if self._task_context.active_task != "none" and is_explicit_cancel(cleaned_text):
            prev = self._task_context.active_task
            self.desktop_automation.cancel()
            self._task_context.reset()
            if prev == "email_composition":
                return "Cancelled email composition and cleared the active draft task. How can I help next?"
            return f"Cancelled the active {prev.replace('_', ' ')} task."

        # 2. If email composition is in progress and user didn't give an explicit new command:
        if self._task_context.active_task == "email_composition":
            stage = self._task_context.stage
            new_email = parse_email_intent(cleaned_text)
            explicit_switch = looks_like_explicit_new_task(cleaned_text) or (
                parse_youtube_intent(cleaned_text, youtube_active=False) is not None
            )

            if not explicit_switch and new_email is None:
                if stage == "awaiting_recipient":
                    m = re.search(r"([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})", cleaned_text)
                    if not m:
                        return (
                            "Please share a valid recipient email address (for example, name@example.com), "
                            "or say 'Cancel' to stop composing."
                        )
                    self._task_context.recipient = m.group(1).strip()
                    self._task_context.stage = "awaiting_body"
                    self._task_context.touch()
                    return f"What message would you like to send to {self._task_context.recipient}?"

                if stage == "awaiting_body":
                    body = cleaned_text.strip()
                    if not body:
                        return "What message would you like to include in the email?"
                    recipient = self._task_context.recipient.strip()
                    if not recipient:
                        self._task_context.stage = "awaiting_recipient"
                        return "I still need the recipient's email address before preparing the draft."
                    subject = self._task_context.subject or generate_email_subject(body)
                    self._task_context.body = body
                    self._task_context.subject = subject
                    res = self._run_tool_sync_with_gate(
                        "prepare_email_draft",
                        {
                            "recipient": recipient,
                            "subject": subject,
                            "body": body,
                            "service": self._task_context.email_service,
                        },
                    )
                    if res.success:
                        return self._task_context.format_email_draft_summary()
                    return (
                        f"Could not complete browser email draft preparation: {res.error}\n\n"
                        f"Draft held (NOT sent):\n- To: {recipient}\n- Subject: {subject}\n- Message: {body}"
                    )

                if stage == "awaiting_send_confirmation":
                    if is_explicit_confirmation(cleaned_text):
                        if not self._task_context.recipient.strip() or not self._task_context.body.strip():
                            return "Refused to send: both a recipient email address and message body are required."
                        res = self._run_tool_sync_with_gate(
                            "send_email",
                            {"recipient": self._task_context.recipient.strip()},
                        )
                        if res.success:
                            return res.output
                        return f"Could not send email: {res.error or 'Unknown error.'} Draft remains unsent."
                    if is_explicit_decline(cleaned_text):
                        rec = self._task_context.recipient
                        self._task_context.reset()
                        return f"Understood. I did not send the email to {rec}; it remains unsent."
                    return (
                        f"Your email draft to {self._task_context.recipient} (Subject: \"{self._task_context.subject}\") "
                        "is waiting for your confirmation. Say 'Yes, send it' to send or 'Cancel' to leave it unsent."
                    )

            # User switched explicitly to another command or started a new email request
            if explicit_switch:
                self._task_context.reset()

        # 2b. If WhatsApp messaging is in progress and user didn't switch explicitly:
        if self._task_context.active_task == "whatsapp_messaging":
            stage = self._task_context.stage
            new_wa = parse_whatsapp_intent(cleaned_text)
            explicit_switch = looks_like_explicit_new_task(cleaned_text) or (
                parse_youtube_intent(cleaned_text, youtube_active=False) is not None
            ) or (parse_email_intent(cleaned_text) is not None) or (
                parse_terminal_or_project_intent(cleaned_text) is not None
            )

            if not explicit_switch and new_wa is None:
                if stage == "awaiting_contact":
                    res = self._run_tool_sync_with_gate(
                        "whatsapp_prepare_message",
                        {"contact_name": cleaned_text.strip(), "message": self._task_context.body},
                    )
                    return self._process_whatsapp_prepare_outcome(res, pending_msg=self._task_context.body)

                if stage == "awaiting_contact_choice":
                    cands = list(self._task_context.whatsapp_candidates)
                    chosen = self._resolve_candidate_choice(cleaned_text, cands)
                    if not chosen:
                        listed = ", ".join(f"'{c}'" for c in cands)
                        return f"Please tell me the exact contact name from: {listed}, or say 'Cancel'."
                    pending_msg = self._task_context.body
                    res = self._run_tool_sync_with_gate(
                        "whatsapp_prepare_message",
                        {"contact_name": chosen, "selected_contact": chosen, "message": pending_msg},
                    )
                    return self._process_whatsapp_prepare_outcome(res, pending_msg=pending_msg)

                if stage == "awaiting_body":
                    body = cleaned_text.strip()
                    recipient = self._task_context.recipient.strip()
                    if not body:
                        return f"What message would you like to send to {recipient} on WhatsApp?"
                    res = self._run_tool_sync_with_gate(
                        "whatsapp_prepare_message",
                        {"contact_name": recipient, "selected_contact": recipient, "message": body},
                    )
                    return self._process_whatsapp_prepare_outcome(res, pending_msg=body)

                if stage == "awaiting_send_confirmation":
                    if is_explicit_confirmation(cleaned_text):
                        if not self._task_context.recipient.strip() or not self._task_context.body.strip():
                            return "Refused to send WhatsApp message: verified contact and message body are required."
                        res = self._run_tool_sync_with_gate(
                            "whatsapp_send_message",
                            {"recipient": self._task_context.recipient.strip(), "message": self._task_context.body.strip()},
                        )
                        if res.success:
                            return res.output
                        return f"Could not send WhatsApp message: {res.error or 'Verification failed.'} Draft remains unsent."
                    if is_explicit_decline(cleaned_text):
                        rec = self._task_context.recipient
                        self._task_context.reset()
                        return f"Understood. I did not send the WhatsApp message to {rec}; it remains unsent."
                    return (
                        f"Your WhatsApp message to {self._task_context.recipient} is waiting for confirmation. "
                        "Say 'Yes, send it' to send or 'Cancel' to leave it unsent."
                    )

            if explicit_switch:
                self._task_context.reset()

        # 3a. Terminal / Project startup commands ("open a new terminal and run QuickFixe")
        term_cmd = parse_terminal_or_project_intent(cleaned_text)
        if term_cmd is not None:
            t_name, t_args = term_cmd
            self._execute_local_command(t_name, t_args)
            return "__HANDLED_VIA_LOCAL_TOOL__"

        # 3b. WhatsApp search & message request
        wa_req = parse_whatsapp_intent(cleaned_text)
        if wa_req is not None:
            contact = wa_req.get("contact", "")
            msg_body = wa_req.get("message", "")
            if not contact:
                self._task_context.begin_whatsapp(recipient="", body=msg_body, stage="awaiting_contact")
                nav_res = self._run_tool_sync_with_gate("desktop_interact", {"window_title": "WhatsApp", "action": "focus"})
                if not nav_res.success:
                    opened = self.tool_registry.whatsapp_service.ensure_whatsapp_open()
                    if not opened.success:
                        self._task_context.reset()
                        return opened.message
                return "Opened WhatsApp. Which contact would you like to search or message?"
            res = self._run_tool_sync_with_gate(
                "whatsapp_prepare_message",
                {"contact_name": contact, "message": msg_body},
            )
            return self._process_whatsapp_prepare_outcome(res, pending_msg=msg_body)

        # 3. New email composition request
        email_req = parse_email_intent(cleaned_text)
        if email_req is not None:
            svc = email_req.get("service") or self.settings.preferred_email_service or "gmail"
            recipient = email_req.get("recipient", "")
            subject = email_req.get("subject", "")
            body = email_req.get("body", "")
            self._task_context.begin_email(recipient=recipient, subject=subject, body=body, service=svc)
            if not recipient:
                # Open webmail inbox cleanly so user can see Gmail/Outlook while giving recipient
                webmail_url = "https://outlook.live.com/mail/" if svc == "outlook_web" else "https://mail.google.com"
                self._run_tool_sync_with_gate(
                    "desktop_interact",
                    {"window_title": "Chrome", "action": "navigate", "url": webmail_url},
                )
                return "Who would you like to send the email to? Please provide their email address."
            if not body:
                return f"What message would you like to send to {recipient}?"
            final_subject = subject or generate_email_subject(body)
            self._task_context.subject = final_subject
            res = self._run_tool_sync_with_gate(
                "prepare_email_draft",
                {"recipient": recipient, "subject": final_subject, "body": body, "service": svc},
            )
            if res.success:
                return self._task_context.format_email_draft_summary()
            return (
                f"Could not complete browser email draft preparation: {res.error}\n\n"
                f"Draft held (NOT sent):\n- To: {recipient}\n- Subject: {final_subject}\n- Message: {body}"
            )

        # 4. YouTube song playback or media control (explicit OR contextual when youtube_playback active)
        yt_match = parse_youtube_intent(
            cleaned_text,
            youtube_active=(self._task_context.active_task == "youtube_playback"),
        )
        if yt_match is not None:
            yt_action, yt_query = yt_match
            args: dict[str, Any] = {"action": yt_action}
            if yt_query:
                args["query"] = yt_query
            self._execute_local_command("youtube_control", args)
            return "__HANDLED_VIA_LOCAL_TOOL__"

        return None

    @staticmethod
    def _resolve_candidate_choice(user_text: str, candidates: list[str]) -> str:
        low = " ".join((user_text or "").lower().split()).rstrip(".!?")
        if not candidates or not low:
            return ""
        ordinals = {
            "1": 0, "first": 0, "the first": 0, "first one": 0, "the first one": 0, "option 1": 0,
            "2": 1, "second": 1, "the second": 1, "second one": 1, "the second one": 1, "option 2": 1,
            "3": 2, "third": 2, "the third": 2, "third one": 2, "the third one": 2, "option 3": 2,
            "4": 3, "fourth": 3, "fourth one": 3, "option 4": 3,
        }
        if low in ordinals and ordinals[low] < len(candidates):
            return candidates[ordinals[low]]
        for cand in candidates:
            if cand.lower() == low or low in cand.lower() or cand.lower() in low:
                return cand
        return ""

    def _process_whatsapp_prepare_outcome(self, res: ToolExecutionResult, pending_msg: str = "") -> str:
        det = dict(res.details or {})
        if det.get("ambiguous"):
            cands = list(det.get("candidates") or [])
            self._task_context.begin_whatsapp(
                recipient=str(det.get("contact") or ""),
                body=str(det.get("pending_message") or pending_msg or ""),
                candidates=cands,
                stage="awaiting_contact_choice",
            )
            return res.error or res.output
        if res.success and det.get("awaiting_body"):
            self._task_context.begin_whatsapp(
                recipient=str(det.get("recipient") or ""),
                body="",
                stage="awaiting_body",
            )
            return res.output
        if res.success and det.get("draft_entered"):
            self._task_context.begin_whatsapp(
                recipient=str(det.get("recipient") or ""),
                body=str(det.get("message") or pending_msg or ""),
                stage="awaiting_send_confirmation",
            )
            self._task_context.draft_verified = True
            return self._task_context.format_whatsapp_draft_summary()
        self._task_context.reset()
        return res.error or res.output or "Could not prepare WhatsApp message."

    def submit_command(self, raw_text: str, source: str = "text") -> bool:
        """Validate, persist, and route a user message through local commands or AI reasoning."""
        is_valid, cleaned_text, error_msg = validate_user_input(raw_text)
        if not is_valid:
            self.events.notification_raised.emit("WARNING", error_msg)
            return False

        # Immediate real-time interruption / pause / redirect handling while ORBIT agent/voice is active
        rt_kind, rt_payload = parse_realtime_voice_command(cleaned_text)
        if rt_kind and (self.desktop_agent.is_active or self.ai_engine.is_busy or self.voice_controller.is_speaking):
            if rt_kind == "stop":
                self.stop_voice_and_ai()
                return True
            if rt_kind == "pause" and self.desktop_agent.is_active:
                self.pause_agent_for_user("Paused by user command — manual control active.")
                return True
            if rt_kind == "redirect" and self.desktop_agent.is_active:
                self.redirect_agent(rt_payload)
                return True

        # Guard against duplicate AI requests / voice captures while busy or speaking
        if source == "voice" and (
            self.ai_engine.is_busy or self.voice_controller.is_speaking or self._state == AppState.EXECUTING
        ):
            self._logger.info("Ignoring voice submission while ORBIT is already speaking or processing.")
            return False

        # Guard against accidental duplicate submissions (double click or echo)
        norm_text = " ".join(cleaned_text.lower().split())
        now = time.monotonic()
        if norm_text == self._last_submitted_norm and (
            self.ai_engine.is_busy or (now - self._last_submitted_ts) < 1.5
        ):
            self._logger.info("Ignoring duplicate command submission within cooldown window.")
            return False
        self._last_submitted_norm = norm_text
        self._last_submitted_ts = now
        self._turn_start_mono = time.perf_counter()
        self._turn_first_token_logged = False
        self._turn_first_audio_logged = False

        self.set_state(AppState.THINKING, "Validating and processing input...")
        try:
            user_ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
            self.events.conversation_updated.emit(
                {
                    "session_id": self._session_id,
                    "role": "user",
                    "content": cleaned_text,
                    "created_at": user_ts,
                }
            )
            user_persisted = False

            def _ensure_user_persisted() -> None:
                nonlocal user_persisted
                if not user_persisted:
                    user_persisted = True
                    self.db_manager.add_conversation_message(
                        session_id=self._session_id,
                        role="user",
                        content=cleaned_text,
                    )

            # Explicit conversation voice exit ("Goodbye ORBIT" / "Stop Listening")
            exit_voice, exit_kind = is_voice_exit_command(cleaned_text)
            if exit_voice and self.reasoning_engine is self.ai_engine:
                _ensure_user_persisted()
                self.voice_controller._voice_mode = False
                self.voice_controller._auto_submit_single_turn = False
                self.events.voice_mode_changed.emit(False)
                self.events.voice_partial_text_ready.emit("")
                if self.gemini_live.is_active:
                    self.gemini_live.stop_session("Stopped by voice command.")
                if self.voice_controller.is_listening:
                    self.voice_controller.cancel_listening()
                exit_reply = (
                    "Goodbye! Say Hey ORBIT whenever you need me."
                    if exit_kind == "goodbye"
                    else "Stopped listening. Say Hey ORBIT or click Start Talking when you are ready."
                )
                return self._finalize_sync_reply(exit_reply)

            # Multi-turn task context routing (active email composition, YouTube playback/controls, explicit cancel)
            if self.reasoning_engine is self.ai_engine:
                context_reply = self._handle_task_context_turn(cleaned_text)
                if context_reply == "__HANDLED_VIA_LOCAL_TOOL__":
                    _ensure_user_persisted()
                    return True
                if context_reply is not None:
                    _ensure_user_persisted()
                    return self._finalize_sync_reply(context_reply)

            # Ambiguous / unclear speech safety gate (prevents accidental clicks/actions on e.g. "Qué no")

            unclear, clarify_msg = is_unclear_or_non_command_speech(
                cleaned_text,
                expected_language=getattr(self.settings, "stt_language", "en-IN"),
            )
            if unclear and self.reasoning_engine is self.ai_engine:
                _ensure_user_persisted()
                return self._finalize_sync_reply(clarify_msg)

            # Fast permission grant/revocation commands
            perm_reply = self._try_handle_permission_command(cleaned_text)
            if perm_reply is not None and self.reasoning_engine is self.ai_engine:
                _ensure_user_persisted()
                return self._finalize_sync_reply(perm_reply)

            # Fast deterministic routing for simple desktop/website commands (avoids extra Gemini calls)
            local_match = self._try_match_local_command(cleaned_text)
            if local_match is not None and self.reasoning_engine is self.ai_engine:
                _ensure_user_persisted()
                tool_name, tool_args = local_match
                return self._execute_local_command(tool_name, tool_args)

            # Explicit multi-step desktop goal routing (Phase 1 Skydive-style agent)
            if self.reasoning_engine is self.ai_engine:
                goal_text = self._extract_desktop_goal(cleaned_text)
                if goal_text:
                    _ensure_user_persisted()
                    if not self._is_ai_provider_ready():
                        return self._finalize_sync_reply(
                            "To run multi-step desktop goals, configure a Gemini or OpenAI API key (or Ollama) in Settings -> AI Configuration."
                        )
                    self.run_desktop_goal(goal_text)
                    return True

            offline_reply = self._try_offline_utility_reply(cleaned_text)
            if offline_reply is not None and self.reasoning_engine is self.ai_engine:
                _ensure_user_persisted()
                return self._finalize_sync_reply(offline_reply)

            # Route typed follow-ups straight into an active Gemini Live voice session
            if self.gemini_live.is_active and self.gemini_live.send_text_message(cleaned_text):
                _ensure_user_persisted()
                self._record_activity(
                    level="INFO",
                    category="LIVE_VOICE",
                    message="Sent typed message into active Gemini Live session.",
                    state=AppState.THINKING.value,
                )
                return True

            # Custom synchronous reasoning_engine (e.g. injected test double)
            if self.reasoning_engine is not None and self.reasoning_engine is not self.ai_engine:
                _ensure_user_persisted()
                history = self.db_manager.get_conversation_history(session_id=self._session_id, limit=20)
                reply = self.reasoning_engine.generate_response(cleaned_text, history)
                return self._finalize_sync_reply(reply)

            # Async streaming Part 4 AI reasoning when a provider is configured
            if self.reasoning_engine is self.ai_engine and self._is_ai_provider_ready():
                # Detect offline Gemini/online provider explicitly before blocking on network timeouts
                cfg = self.settings.ai_provider
                using_real_gemini = (
                    cfg.provider_name in {"gemini", "unconfigured"}
                    and getattr(self.ai_engine.gemini_provider, "_client_factory", None) is None
                    and self.ai_engine.gemini_provider.is_configured()
                )
                if using_real_gemini and not self._connectivity_checker():
                    _ensure_user_persisted()
                    fallback_prov = getattr(self.ai_engine, "ollama_provider", None) or getattr(
                        self.ai_engine, "fallback_provider", None
                    )
                    ollama_ready = bool(
                        cfg.ollama_fallback_enabled
                        and fallback_prov is not None
                        and fallback_prov.is_configured()
                    )
                    if not ollama_ready:
                        offline_msg = (
                            "Gemini is currently offline (no internet connection). "
                            "Offline desktop commands (Chrome, Antigravity, QuickFixe, Explorer, screenshots) still work; "
                            "online Gemini responses require internet."
                        )
                        self.events.voice_status_changed.emit("offline", "Gemini offline — no internet connection.")
                        self.events.notification_raised.emit("WARNING", offline_msg)
                        return self._finalize_sync_reply(offline_msg)

                self._active_ai_epoch = self._conversation_epoch
                self._turn_start_mono = time.perf_counter()
                self._turn_first_token_logged = False
                self._turn_first_audio_logged = False
                if (
                    self.settings.voice_output_enabled
                    and not self._shutting_down
                    and hasattr(self.voice_controller, "prewarm_tts")
                ):
                    self.voice_controller.prewarm_tts()
                msg_id = f"stream-{uuid.uuid4().hex[:10]}"
                intent = self.ai_engine.start_request(
                    session_id=self._session_id,
                    user_text=cleaned_text,
                    message_id=msg_id,
                )
                # Persist user row & activity AFTER AI worker thread starts so Gemini HTTP call overlaps SQLite commit
                _ensure_user_persisted()
                self._record_activity(
                    level="INFO",
                    category="AI_REASONING",
                    message=f"Intent={intent.intent.value}; streaming AI response...",
                    state=AppState.THINKING.value,
                )
                return True

            _ensure_user_persisted()
            # Honest fallback when no API key or Ollama provider is configured yet
            reply = (
                "Input recorded securely in local SQLite storage. "
                "No AI provider is configured yet — open Settings -> AI Configuration to add a "
                "Google Gemini or OpenAI-compatible API key, or connect local Ollama."
            )
            return self._finalize_sync_reply(reply)
        except Exception as exc:
            self._logger.exception("Error handling command input")
            self.set_state(AppState.ERROR, f"Command handling error: {exc}")
            self.events.notification_raised.emit("ERROR", f"Failed to process input: {exc}")
            self.voice_controller.ensure_standby_if_idle()
            return False

    def _finalize_sync_reply(self, reply: str) -> bool:
        norm = " ".join((reply or "").split()).strip()
        now = time.monotonic()
        if norm and norm == self._last_finalized_reply_norm and (now - self._last_finalized_reply_ts) < 1.8:
            self._logger.debug("Suppressed duplicate assistant reply within cooldown.")
            self.set_state(AppState.IDLE, "Ready for next command.")
            return True
        self._last_finalized_reply_norm = norm
        self._last_finalized_reply_ts = now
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
        else:
            self.voice_controller.ensure_standby_if_idle()
        return True

    def _on_ai_stream_started(self, message_id: str) -> None:
        if self._active_ai_epoch != self._conversation_epoch:
            return
        self._active_stream_chunks[message_id] = []
        self._ai_stream_start_mono[message_id] = time.perf_counter()
        self._ai_first_chunk_logged.discard(message_id)
        if (
            self.settings.voice_output_enabled
            and not self._shutting_down
            and self.voice_controller.supports_streaming_tts()
        ):
            self._stream_tts_buffers[message_id] = ""
            self._stream_tts_started.discard(message_id)
            # Pre-open streaming TTS worker & audio output device while sentence 1 tokens stream
            if self.voice_controller.begin_streaming_speech():
                self._stream_tts_started.add(message_id)
        created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.events.ai_stream_started.emit(
            {
                "stream_id": message_id,
                "session_id": self._session_id,
                "role": "orbit",
                "content": "",
                "created_at": created_at,
            }
        )

    def _on_ai_stream_chunk(self, message_id: str, delta: str) -> None:
        if self._active_ai_epoch != self._conversation_epoch or message_id not in self._active_stream_chunks:
            return
        if delta and message_id not in self._ai_first_chunk_logged:
            self._ai_first_chunk_logged.add(message_id)
            t0 = self._turn_start_mono or self._ai_stream_start_mono.get(message_id)
            if t0:
                self._logger.info(
                    "[TIMING] speech_finalized_to_gemini_first_token_ms=%.1f",
                    (time.perf_counter() - t0) * 1000.0,
                )
            self._turn_first_token_logged = True
        self._active_stream_chunks[message_id].append(delta)
        self.events.ai_stream_chunk.emit(message_id, delta)

        if (
            delta
            and message_id in self._stream_tts_buffers
            and self.settings.voice_output_enabled
            and not self._shutting_down
        ):
            buf = self._stream_tts_buffers[message_id] + delta
            while True:
                m = re.match(r"^\s*(.{4,}?(?:(?<!\d)[.!?](?!\d)|\n+))(?:\s+|$)(.*)$", buf, flags=re.S)
                if not m and message_id not in self._stream_tts_started and len(buf) >= 55:
                    m = re.match(r"^\s*(.{24,}?[,;:\u2014])\s+(.*)$", buf, flags=re.S)
                if not m:
                    break
                sentence = m.group(1).strip()
                buf = m.group(2)
                if sentence:
                    if message_id not in self._stream_tts_started:
                        if self.voice_controller.begin_streaming_speech():
                            self._stream_tts_started.add(message_id)
                        else:
                            self._stream_tts_buffers.pop(message_id, None)
                            break
                    if message_id in self._stream_tts_started:
                        self.voice_controller.push_streaming_speech(sentence)
            if message_id in self._stream_tts_buffers:
                self._stream_tts_buffers[message_id] = buf

    def _on_ai_stream_finished(self, message_id: str, full_text: str, provider_id: str) -> None:
        if self._active_ai_epoch != self._conversation_epoch or message_id not in self._active_stream_chunks:
            self._active_stream_chunks.pop(message_id, None)
            self._stream_tts_buffers.pop(message_id, None)
            self._stream_tts_started.discard(message_id)
            self._ai_stream_start_mono.pop(message_id, None)
            self._ai_first_chunk_logged.discard(message_id)
            return
        self._active_stream_chunks.pop(message_id, None)
        trailing = self._stream_tts_buffers.pop(message_id, "").strip()
        stream_tts_used = message_id in self._stream_tts_started
        self._stream_tts_started.discard(message_id)
        t0 = self._turn_start_mono or self._ai_stream_start_mono.pop(message_id, None)
        self._ai_stream_start_mono.pop(message_id, None)
        self._ai_first_chunk_logged.discard(message_id)
        if t0:
            self._logger.info(
                "[TIMING] speech_finalized_to_response_complete_ms=%.1f chars=%d streamed_tts=%s",
                (time.perf_counter() - t0) * 1000.0,
                len(full_text),
                stream_tts_used,
            )
        self.db_manager.add_conversation_message(
            session_id=self._session_id,
            role="orbit",
            content=full_text,
        )
        self.events.ai_stream_finished.emit(message_id, full_text)
        self._record_activity(
            level="INFO",
            category="AI_REASONING",
            message=f"Response completed via {provider_id}.",
            state=AppState.IDLE.value,
        )
        play_ui_sound(self.settings.sound_effects_enabled, "info")
        self.set_state(AppState.IDLE, "Ready for next command.")
        if stream_tts_used and self.settings.voice_output_enabled and not self._shutting_down:
            if trailing:
                self.voice_controller.push_streaming_speech(trailing)
            self.voice_controller.end_streaming_speech()
        elif self.settings.voice_output_enabled and not self._shutting_down:
            QTimer.singleShot(0, lambda text=full_text: self._speak_if_active(text))
        else:
            self.voice_controller.ensure_standby_if_idle()

    def _on_ai_stream_cancelled(self, message_id: str, partial_text: str) -> None:
        self._active_stream_chunks.pop(message_id, None)
        self._stream_tts_buffers.pop(message_id, None)
        was_streaming_tts = message_id in self._stream_tts_started
        self._stream_tts_started.discard(message_id)
        self._ai_stream_start_mono.pop(message_id, None)
        self._ai_first_chunk_logged.discard(message_id)
        if was_streaming_tts:
            self.voice_controller.stop_speaking()
        if self._active_ai_epoch != self._conversation_epoch:
            return
        suffix = f"{partial_text}\n[Cancelled]" if partial_text else "[Response cancelled by user]"
        self.db_manager.add_conversation_message(
            session_id=self._session_id,
            role="orbit",
            content=suffix,
        )
        self.events.ai_stream_cancelled.emit(message_id, suffix)
        self._record_activity(
            level="INFO",
            category="AI_REASONING",
            message="AI response cancelled by user.",
            state=AppState.IDLE.value,
        )
        self.set_state(AppState.IDLE, "AI request cancelled.")
        self.voice_controller.ensure_standby_if_idle()

    def _on_ai_failed(self, error_msg: str) -> None:
        if self._active_ai_epoch != self._conversation_epoch:
            return
        friendly = self._friendly_ai_error(error_msg)
        self.db_manager.add_conversation_message(
            session_id=self._session_id,
            role="orbit",
            content=friendly,
        )
        self.events.conversation_updated.emit(
            {
                "session_id": self._session_id,
                "role": "orbit",
                "content": friendly,
                "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
        )
        self._record_activity(
            level="ERROR",
            category="AI_REASONING",
            message=error_msg,
            state=AppState.ERROR.value,
        )
        self.events.notification_raised.emit("ERROR", friendly)
        self.set_state(AppState.ERROR, friendly)
        self._idle_reset_timer.start(2500)
        if (
            ("internet" in friendly.lower() or "connection" in friendly.lower())
            and self.settings.voice_output_enabled
            and not self._shutting_down
        ):
            QTimer.singleShot(0, lambda text=friendly: self._speak_if_active(text))
        else:
            self.voice_controller.ensure_standby_if_idle()

    def _on_ai_tool_requested(
        self,
        request_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        needs_confirmation: bool,
    ) -> None:
        if tool_name == "send_email" and (
            not str(arguments.get("recipient", "")).strip()
            or (
                self._task_context.active_task == "email_composition"
                and (not self._task_context.recipient or not self._task_context.body or not self._task_context.draft_verified)
            )
        ):
            self.ai_engine.submit_tool_result(
                request_id,
                ToolExecutionResult(
                    False,
                    tool_name,
                    "",
                    "Refused to send email: recipient, body, and prepared verified draft are required before sending.",
                ),
            )
            return

        if needs_confirmation:
            self.set_state(AppState.WAITING_FOR_APPROVAL, f"Approval required for '{tool_name}'...")
            decision = self.tool_registry.evaluate_permission(tool_name, arguments=arguments)
            approved = self._request_tool_approval(tool_name, arguments, decision)
            if not approved:
                self._record_activity(
                    level="INFO",
                    category="TOOL",
                    message=f"User declined permission for tool '{tool_name}'.",
                    state=AppState.THINKING.value,
                )
                self.set_state(AppState.THINKING, "Continuing without tool execution...")
                self.ai_engine.submit_tool_result(
                    request_id,
                    ToolExecutionResult(False, tool_name, "", "User declined permission."),
                )
                return

        req_epoch = self._conversation_epoch
        self._pending_tool_args[request_id] = dict(arguments)
        self.set_state(AppState.EXECUTING, f"Running tool: {tool_name}...")

        def _exec_async() -> None:
            res = self.tool_registry.execute_tool(tool_name, arguments)
            self._live_tool_bridge.ai_tool_finished.emit(request_id, req_epoch, res)

        threading.Thread(target=_exec_async, name=f"orbit-ai-tool-{tool_name}", daemon=True).start()

    def _on_ai_tool_finished(self, request_id: str, req_epoch: int, result_obj: Any) -> None:
        res: ToolExecutionResult = result_obj
        tool_args = self._pending_tool_args.pop(request_id, {})
        if req_epoch == self._conversation_epoch:
            self._record_task_context_from_tool(res.tool_name, tool_args, res)
            self._record_activity(
                level="INFO" if res.success else "WARNING",
                category="TOOL",
                message=res.output if res.success else f"{res.tool_name} failed: {res.error}",
                state=AppState.THINKING.value,
            )
            if res.success and res.tool_name == "save_memory":
                self.events.memories_updated.emit(self.list_memories())
            self.set_state(AppState.THINKING, "Synthesizing response...")
        self.ai_engine.submit_tool_result(request_id, res)

    def cancel_ai_request(self) -> None:
        """Cancel an active streaming AI reasoning request and any pending desktop waits."""
        self.desktop_automation.cancel()
        self.app_launcher.cancel()
        self.file_manager.cancel()
        self.tool_registry.terminal_project.cancel()
        self.ai_engine.cancel_active_request()

    def list_memories(self) -> list[MemoryRecord]:
        return self.memory_manager.list_memories()

    def add_user_memory(self, content: str, category: str = "general") -> MemoryRecord:
        record = self.memory_manager.save_memory(content=content, category=category, source="user_manual")
        self.events.memories_updated.emit(self.list_memories())
        self._record_activity("INFO", "MEMORY", f"Added memory #{record.id}.", self._state.value)
        return record

    def update_user_memory(self, memory_id: int, content: str, category: str | None = None) -> bool:
        ok = self.memory_manager.update_memory(memory_id=memory_id, content=content, category=category)
        if ok:
            self.events.memories_updated.emit(self.list_memories())
            self._record_activity("INFO", "MEMORY", f"Updated memory #{memory_id}.", self._state.value)
        return ok

    def delete_user_memory(self, memory_id: int) -> bool:
        ok = self.memory_manager.delete_memory(memory_id)
        if ok:
            self.events.memories_updated.emit(self.list_memories())
            self._record_activity("INFO", "MEMORY", f"Deleted memory #{memory_id}.", self._state.value)
        return ok

    def clear_all_memories(self) -> int:
        removed = self.memory_manager.clear_memories()
        self.events.memories_updated.emit([])
        self._record_activity("INFO", "MEMORY", f"Cleared {removed} memory entry(ies).", self._state.value)
        return removed

    def save_ai_api_key(self, raw_key: str, provider: str = "openai") -> None:
        cleaned = "".join((raw_key or "").strip().split())
        if not cleaned:
            raise ValueError("API key cannot be empty.")
        self.ai_engine.save_api_key(cleaned, provider=provider)
        self._sync_live_wake_routing()
        label = "Gemini" if provider == "gemini" else "OpenAI"
        self._record_activity("INFO", "SECURITY", f"Saved {label} API key to Windows Credential Manager.", self._state.value)
        self.events.notification_raised.emit("INFO", f"{label} API key saved securely to Windows Credential Manager.")

    def clear_ai_api_key(self, provider: str = "openai") -> None:
        self.ai_engine.clear_api_key(provider=provider)
        self._sync_live_wake_routing()
        label = "Gemini" if provider == "gemini" else "OpenAI"
        self._record_activity("INFO", "SECURITY", f"Removed {label} API key from Windows Credential Manager.", self._state.value)
        self.events.notification_raised.emit("INFO", f"Stored {label} API key removed.")

    def get_ai_api_key_status(self, provider: str = "openai") -> str:
        return self.ai_engine.get_api_key_status(provider=provider)

    def test_ai_connection(self) -> tuple[bool, str, list[str]]:
        return self.ai_engine.test_provider_connection()

    def test_ai_connection_async(self) -> None:
        self.ai_engine.test_provider_connection_async()

    def _speak_if_active(self, text: str) -> None:
        if not self._shutting_down and self.settings.voice_output_enabled:
            started = self.voice_controller.speak_response(text)
            if not started:
                self._logger.warning("Conversation response TTS did not start (voice_output_enabled=True).")
                self.voice_controller.ensure_standby_if_idle()

    def _on_voice_activity(self, level: str, category: str, message: str) -> None:
        if self.db_manager.is_initialized:
            self._record_activity(level=level, category=category, message=message, state=self._state.value)

    def _on_voice_status_changed(self, phase: str, detail: str) -> None:
        self._idle_reset_timer.stop()
        self.events.voice_status_changed.emit(phase, detail)
        if phase in {"listening", "wake_detected"}:
            self.set_state(AppState.LISTENING, detail)
        elif phase == "processing":
            self.set_state(AppState.THINKING, detail)
        elif phase in {"speaking", "playback_finishing"}:
            if phase == "speaking" and self._turn_start_mono and not self._turn_first_audio_logged:
                self._turn_first_audio_logged = True
                self._logger.info(
                    "[TIMING] speech_finalized_to_first_audio_ms=%.1f",
                    (time.perf_counter() - self._turn_start_mono) * 1000.0,
                )
            self.set_state(AppState.EXECUTING, detail)
        elif phase == "completed":
            self.set_state(AppState.COMPLETED, detail)
            if not self.voice_controller.voice_mode_enabled and not self.gemini_live.is_active:
                self._idle_reset_timer.start(1200)
        elif phase == "error":
            self.set_state(AppState.ERROR, detail)
            self._idle_reset_timer.start(2200)
        else:
            self.set_state(AppState.IDLE, detail)

    def _sync_live_wake_routing(self) -> None:
        # Part 9 keeps Hey ORBIT wake turns on the predictable single-turn pipeline:
        # STANDBY -> WAKE DETECTED -> LISTENING -> PROCESSING -> SPEAKING -> STANDBY
        self.voice_controller._defer_wake_to_live = False

    def _build_live_system_instruction(self) -> str:
        prompt = self.context_manager.build_system_prompt()
        recent = self.db_manager.get_conversation_history(session_id=self._session_id, limit=12)
        hist_lines = []
        for item in recent:
            role = "User" if item.get("role") == "user" else "ORBIT"
            text = str(item.get("content") or "").strip()
            if text:
                hist_lines.append(f"{role}: {text}")
        hist_block = ("\n\nRecent conversation context:\n" + "\n".join(hist_lines)) if hist_lines else ""
        task_block = self._task_context.to_prompt_summary()
        task_section = f"\n\n{task_block}" if task_block else ""
        return (
            f"{prompt}{hist_block}{task_section}\n\n"
            "REAL-TIME VOICE MODE INSTRUCTIONS:\n"
            "- Speak naturally, concisely, and warmly in plain spoken English (or Hindi/Telugu if the user speaks in Hindi or Telugu; avoid markdown bullets or symbols).\n"
            "- Understand Indian English pronunciation accurately for names like 'Prasad Dommeti', 'Antigravity', 'ORBIT AI', 'QuickFixe', 'Aadhya's Kitchen', and 'Google Gemini'. "
            "If speech is unclear or ambiguous, ask briefly for clarification rather than guessing wrong names or claiming unverified biography facts.\n"
            "- Maintain multi-turn context across consecutive voice turns and resolve pronouns ('him', 'he', 'that project', 'it') cleanly from recent turns.\n"
            "- When executing a desktop action or tool, invoke the declared tool first, wait for its actual result, "
            "and check `action_status` carefully. NEVER say 'I opened it', 'I clicked it', or 'I switched tabs' unless `action_status` is `SUCCESS_VERIFIED` (or `success` is verified). If not verified or unavailable, report the exact status honestly.\n"
            "- For 'Search for <topic/person>' requests, call `web_search` and distinguish verified creator facts from unverified web results.\n"
            "- For YouTube music/video requests, call `youtube_control` (never just open search and claim it is playing). "
            "Only say a song is playing if `youtube_control` returned success.\n"
            "- For email composition: if the user asks to email someone without giving message content, ask 'What message would you like to send?' "
            "and treat their next reply as the email body, NOT conversation. Auto-generate a short subject if needed, call `prepare_email_draft`, "
            "read back the draft, and ask confirmation before ever calling `send_email`."
        )

    def start_talking(self) -> bool:
        """Start fast continuous ChatGPT-style voice chat immediately without repeated button clicks."""
        if self._shutting_down:
            return False
        if (
            self.voice_controller.is_listening
            or self.voice_controller.is_speaking
            or self.gemini_live.is_speaking
            or self.ai_engine.is_busy
            or self._state in {AppState.LISTENING, AppState.THINKING}
        ):
            self._logger.debug("Ignored duplicate Start Talking while voice/AI turn is already active.")
            return False
        if self.gemini_live.is_active:
            self.gemini_live.stop_session("Switched to fast continuous Voice Chat.")
        self.voice_controller._voice_mode = True
        self.voice_controller._auto_submit_single_turn = True
        self.events.voice_mode_changed.emit(True)
        self._idle_reset_timer.stop()
        started = self.voice_controller.start_listening()
        if not started:
            self.voice_controller._voice_mode = False
            self.events.voice_mode_changed.emit(False)
        return started

    def stop_voice_and_ai(self) -> None:
        """Immediately stop recording, stop speech playback, cancel active AI/desktop work, and return to IDLE/STANDBY."""
        self._idle_reset_timer.stop()
        self._active_ai_epoch = -1
        self._stream_tts_buffers.clear()
        self._stream_tts_started.clear()
        self.voice_controller._voice_mode = False
        self.voice_controller._auto_submit_single_turn = False
        self.events.voice_mode_changed.emit(False)
        self.events.voice_partial_text_ready.emit("")
        if self.gemini_live.is_active:
            self.gemini_live.stop_session("Stopped by user.")
        if self.voice_controller.is_listening:
            self.voice_controller.cancel_listening()
        self.voice_controller.stop_speaking()
        if self.ai_engine.is_busy:
            self.cancel_ai_request()
        if self.desktop_agent.is_active:
            self.desktop_agent.stop("Stopped by user.")
        self.desktop_automation.cancel()
        if (
            self.voice_controller.wake_word_enabled
            and self.settings.voice_input_enabled
            and self.voice_controller.wake_word_service.is_available
        ):
            self.events.voice_status_changed.emit(
                "wake_standby",
                "Stopped. Standby — Say 'Hey ORBIT' or click Start Talking",
            )
            self.set_state(AppState.IDLE, "Stopped. Standby — say 'Hey ORBIT'.")
            QTimer.singleShot(150, self.voice_controller._resume_wake_word_standby)
        else:
            self.events.voice_status_changed.emit("idle", "Stopped.")
            self.set_state(AppState.IDLE, "Stopped. Click Start Talking when ready.")

    def request_voice_input(self) -> None:
        """Start explicit user-initiated microphone recording."""
        if self.voice_controller.is_listening:
            self.voice_controller.stop_listening()
            return
        self.start_talking()

    def stop_voice_input(self) -> None:
        """Stop active microphone capture and proceed to transcription."""
        self.voice_controller.stop_listening()

    def cancel_voice_input(self) -> None:
        """Cancel active microphone recording immediately without transcribing."""
        self.voice_controller.cancel_listening()

    def stop_speaking(self) -> None:
        """Stop active speech playback immediately and cancel active speech streams safely."""
        if self.gemini_live.is_active:
            self.gemini_live.interrupt_playback()
        if self.ai_engine.is_busy:
            self.ai_engine.cancel_active_request()
        self.voice_controller.stop_speaking()

    def _on_wake_phrase_triggered(self) -> None:
        """Bring ORBIT AI to the foreground and activate the appropriate voice pipeline."""
        self.events.window_activate_requested.emit()
        if self.voice_controller._defer_wake_to_live:
            self.set_voice_mode(True)

    def set_voice_mode(self, enabled: bool) -> None:
        """Enable or disable continuous voice conversation (Gemini Live primary, Classic fallback)."""
        if self._custom_vc_without_live:
            self.voice_controller.set_voice_mode(enabled)
            return

        if not enabled:
            if self.gemini_live.is_active:
                self.gemini_live.stop_session("Voice Mode disabled.")
            self.voice_controller.set_voice_mode(False)
            self.events.voice_mode_changed.emit(False)
            return

        if not self.settings.voice_input_enabled:
            self.events.notification_raised.emit(
                "WARNING", "Enable Voice Input in Settings before activating Voice Mode."
            )
            self.events.voice_mode_changed.emit(False)
            return

        wants_live = self.settings.voice_engine_mode == "gemini_live" and not self.settings.offline_mode_only
        if wants_live and self.gemini_live.is_available:
            if not self._connectivity_checker():
                self._record_activity(
                    "WARNING",
                    "LIVE_VOICE",
                    "No internet connection detected; activated Classic Offline Voice & Local Commands.",
                    self._state.value,
                )
                self.events.notification_raised.emit(
                    "INFO",
                    "Offline mode active: local voice & desktop commands work without internet; "
                    "online Gemini Live features require an internet connection.",
                )
                self.voice_controller.set_voice_mode(True)
                return
            self.voice_controller.wake_word_service.stop(paused=True)
            self.voice_controller.cancel_listening()
            self.voice_controller.stop_speaking()
            started = self.gemini_live.start_session(
                model=self.settings.gemini_live_model,
                voice_name=self.settings.gemini_live_voice,
                system_instruction=self._build_live_system_instruction(),
                tool_schemas=self.tool_registry.to_openai_tools(),
                mic_device_id=self.settings.microphone_device_id,
                output_device_id=self.settings.audio_output_device_id,
                mic_sensitivity=self.settings.mic_sensitivity,
                volume=self.settings.speech_volume,
                enable_mic_stream=True,
                playback_tail_delay_ms=self.settings.playback_tail_delay_ms,
                voice_barge_in_enabled=self.settings.voice_barge_in_enabled,
            )
            self.events.voice_mode_changed.emit(started)
            if started:
                self._record_activity(
                    "INFO",
                    "LIVE_VOICE",
                    f"Started Gemini Live conversation ({self.settings.gemini_live_model}, voice={self.settings.gemini_live_voice}).",
                    self._state.value,
                )
            return

        if wants_live and not self.gemini_live.is_available:
            self.events.notification_raised.emit(
                "INFO",
                "Gemini API key not configured — falling back to Classic Offline Voice Mode.",
            )
        self.voice_controller.set_voice_mode(True)

    def _on_live_user_transcript(self, transcript: str) -> None:
        cleaned = (transcript or "").strip()
        if not cleaned or not self.db_manager.is_initialized:
            return
        if len(cleaned) == 1 and not cleaned.isdigit():
            return
        self._last_live_user_text = cleaned
        self._last_live_user_ts = time.monotonic()
        ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.db_manager.add_conversation_message(
            session_id=self._session_id,
            role="user",
            content=cleaned,
        )
        self.events.conversation_updated.emit(
            {
                "session_id": self._session_id,
                "role": "user",
                "content": cleaned,
                "created_at": ts,
            }
        )

    def _on_live_assistant_started(self, turn_id: str) -> None:
        epoch = self._conversation_epoch
        self._live_stream_chunks[turn_id] = (epoch, [])
        ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.events.ai_stream_started.emit(
            {
                "stream_id": turn_id,
                "session_id": self._session_id,
                "role": "orbit",
                "content": "",
                "created_at": ts,
            }
        )

    def _on_live_assistant_chunk(self, turn_id: str, delta: str) -> None:
        entry = self._live_stream_chunks.get(turn_id)
        if entry is None:
            return
        turn_epoch, bucket = entry
        if turn_epoch != self._conversation_epoch:
            return
        bucket.append(delta)
        self.events.ai_stream_chunk.emit(turn_id, delta)

    def _on_live_assistant_finished(self, turn_id: str, full_text: str) -> None:
        entry = self._live_stream_chunks.pop(turn_id, None)
        if entry is None or entry[0] != self._conversation_epoch:
            return
        chunks = entry[1]
        text = full_text or "".join(chunks).strip() or "[Spoken response]"
        if self.db_manager.is_initialized:
            self.db_manager.add_conversation_message(
                session_id=self._session_id,
                role="orbit",
                content=text,
            )
        self.events.ai_stream_finished.emit(turn_id, text)

    def _on_live_assistant_interrupted(self, turn_id: str, partial_text: str) -> None:
        entry = self._live_stream_chunks.pop(turn_id, None)
        if entry is None or entry[0] != self._conversation_epoch:
            return
        chunks = entry[1]
        partial = partial_text or "".join(chunks).strip()
        note = f"{partial} [Interrupted]" if partial else "[Interrupted by user]"
        if self.db_manager.is_initialized:
            self.db_manager.add_conversation_message(
                session_id=self._session_id,
                role="orbit",
                content=note,
            )
        self.events.ai_stream_cancelled.emit(turn_id, note)
        self._record_activity("INFO", "LIVE_VOICE", "Response interrupted by user speech (barge-in).", self._state.value)

    def _on_live_tool_requested(self, call_id: str, tool_name: str, arguments: dict[str, Any]) -> None:
        req_epoch = self._conversation_epoch
        if tool_name == "send_email" and (
            not str(arguments.get("recipient", "")).strip()
            or (
                self._task_context.active_task == "email_composition"
                and (not self._task_context.recipient or not self._task_context.body or not self._task_context.draft_verified)
            )
        ):
            self.gemini_live.submit_tool_result(
                call_id,
                {
                    "success": False,
                    "error": "Refused to send email: recipient, body, and prepared verified draft are required before sending.",
                },
            )
            return

        args_copy = dict(arguments or {})
        if tool_name == "prepare_email_draft" and not str(args_copy.get("subject", "")).strip():
            args_copy["subject"] = generate_email_subject(str(args_copy.get("body", "")))

        # Safety guard: NEVER click Continue/Submit/Send OTP/Pay on unclear speech (e.g. "Qué no")
        # or without an explicit high-confidence user instruction naming that action.
        if tool_name == "desktop_interact":
            act_low = str(args_copy.get("action", "")).strip().lower()
            ctrl_target = str(args_copy.get("control_name", "")).strip()
            from services.permission_service import is_consequential_control_name
            from services.speech_to_text import is_unclear_or_non_command_speech

            is_conseq_click = (act_low == "click" and is_consequential_control_name(ctrl_target)) or (
                act_low == "type" and bool(args_copy.get("press_enter", False))
            )
            if is_conseq_click:
                recent_u = self._last_live_user_text if (time.monotonic() - self._last_live_user_ts) <= 20.0 else ""
                if recent_u:
                    unclear_u, _ = is_unclear_or_non_command_speech(
                        recent_u, expected_language=getattr(self.settings, "stt_language", "en-IN")
                    )
                    explicit_verbs = (
                        "click", "press", "tap", "hit", "submit", "continue", "send", "pay", "confirm", "yes", "proceed", "otp"
                    )
                    has_explicit_intent = any(v in recent_u.lower() for v in explicit_verbs)
                    if unclear_u or not has_explicit_intent:
                        block_msg = (
                            f"Blocked consequential action '{ctrl_target or act_low}' because the spoken utterance "
                            f"({recent_u!r}) was unclear or did not explicitly request it. Ask the user to repeat clearly."
                        )
                        self._record_activity("WARNING", "SAFETY", block_msg, self._state.value)
                        self.gemini_live.submit_tool_result(
                            call_id,
                            {
                                "success": False,
                                "action_status": "PERMISSION_DENIED",
                                "error": block_msg,
                            },
                        )
                        return

        decision = self.tool_registry.evaluate_permission(tool_name, arguments=args_copy)
        if not decision.allowed:
            reason = decision.reason or f"Tool '{tool_name}' is blocked by permission policy."
            self._record_activity("WARNING", "PERMISSION", reason, self._state.value)
            self.gemini_live.submit_tool_result(call_id, {"success": False, "error": reason})
            return

        if decision.needs_confirmation:
            self.set_state(AppState.WAITING_FOR_APPROVAL, f"Approval required for '{tool_name}'...")
            approved = self._request_tool_approval(tool_name, args_copy, decision)
            if req_epoch != self._conversation_epoch:
                return
            if not approved:
                self._record_activity(
                    "INFO", "TOOL", f"User declined permission for Live tool '{tool_name}'.", self._state.value
                )
                self.gemini_live.submit_tool_result(
                    call_id,
                    {"success": False, "error": "User declined permission."},
                )
                return

        self._pending_tool_args[call_id] = args_copy
        self.set_state(AppState.EXECUTING, f"Running tool: {tool_name}...")

        def _exec_async() -> None:
            res = self.tool_registry.execute_tool(tool_name, args_copy)
            if req_epoch == self._conversation_epoch:
                action_status = str(
                    (res.details or {}).get("action_status")
                    or ("SUCCESS_VERIFIED" if res.success else "ACTION_FAILED")
                )
                self.gemini_live.submit_tool_result(
                    call_id,
                    {
                        "success": res.success,
                        "action_status": action_status,
                        "output": res.output,
                        "error": res.error,
                    },
                )
            self._live_tool_bridge.tool_finished.emit(call_id, req_epoch, res)

        threading.Thread(target=_exec_async, name=f"orbit-live-tool-{tool_name}", daemon=True).start()

    def _on_live_tool_finished(self, _call_id: str, req_epoch: int, result_obj: Any) -> None:
        res: ToolExecutionResult = result_obj
        tool_args = self._pending_tool_args.pop(_call_id, {})
        if req_epoch != self._conversation_epoch:
            self._logger.info("Discarded stale Live tool '%s' result from cleared epoch %s.", res.tool_name, req_epoch)
            return
        self._record_task_context_from_tool(res.tool_name, tool_args, res)
        if self.db_manager.is_initialized:
            self._record_activity(
                level="INFO" if res.success else "WARNING",
                category="TOOL",
                message=res.output if res.success else f"{res.tool_name} failed: {res.error}",
                state=self._state.value,
            )
        if res.success and res.tool_name == "save_memory":
            self.events.memories_updated.emit(self.list_memories())

    def _on_live_session_ended(self, reason: str) -> None:
        self.events.voice_mode_changed.emit(False)
        if not self._shutting_down:
            self.set_state(AppState.IDLE, reason or "Ready for next command.")
            if self.settings.wake_word_enabled and self.settings.voice_input_enabled:
                QTimer.singleShot(250, self.voice_controller._resume_wake_word_standby)

    def _on_live_session_error(self, message: str, _fatal: bool) -> None:
        self.events.voice_mode_changed.emit(False)
        self._record_activity("ERROR", "LIVE_VOICE", message, AppState.ERROR.value)
        self.events.notification_raised.emit("ERROR", message)
        self.set_state(AppState.ERROR, message)
        self._idle_reset_timer.start(2500)
        if not self._shutting_down and self.settings.wake_word_enabled and self.settings.voice_input_enabled:
            QTimer.singleShot(300, self.voice_controller._resume_wake_word_standby)

    def set_wake_word_enabled(self, enabled: bool) -> None:
        """Enable or disable offline 'Hey ORBIT' wake-word standby mode."""
        self.voice_controller.set_wake_word_enabled(enabled)
        actual = self.voice_controller.wake_word_enabled
        self.settings.wake_word_enabled = actual
        self.db_manager.set_setting("wake_word_enabled", str(actual).lower())
        self.events.settings_updated.emit(self.settings.to_public_dict())

    def pause_wake_word(self) -> None:
        """Pause active wake-word microphone listening immediately."""
        self.voice_controller.pause_wake_word()

    def revoke_trusted_permissions(self) -> dict[str, Any]:
        """Revoke Session grants, Trusted Mode, Remembered approvals, and reset confirmations to ask."""
        reset = self.permission_policy.revoke_all_trusted()
        self.settings.trusted_desktop_mode = False
        self.settings.remember_approved_permissions = False
        self.db_manager.set_setting("trusted_desktop_mode", "false")
        self.db_manager.set_setting("remember_approved_permissions", "false")
        for attr, tool_name in _TOOL_POLICY_BINDINGS:
            val = reset.get(tool_name, "ask")
            setattr(self.settings, attr, val)
            self.db_manager.set_setting(attr, val)
        for attr, cat_name in _CATEGORY_POLICY_BINDINGS:
            cval = self.permission_policy.get_category_policy(cat_name)
            setattr(self.settings, attr, cval)
            self.db_manager.set_setting(attr, cval)
        self._record_activity(
            "INFO",
            "PERMISSION",
            "Revoked all trusted desktop permissions; interactive confirmation restored.",
            self._state.value,
        )
        public = self.settings.to_public_dict()
        self.events.settings_updated.emit(public)
        self.events.notification_raised.emit("INFO", "Trusted desktop permissions revoked.")
        return public

    def _reset_conversation_state(self) -> str:
        """Invalidate pending turns/tools, stop active playback, and start a fresh session ID."""
        self._conversation_epoch += 1
        self._active_ai_epoch = -1
        self._session_id = f"session-{uuid.uuid4().hex[:10]}"
        self._last_submitted_norm = ""
        self._last_submitted_ts = 0.0
        self._active_stream_chunks.clear()
        self._live_stream_chunks.clear()
        self._pending_tool_args.clear()
        self._task_context.reset()
        self.desktop_automation.cancel()
        self.app_launcher.cancel()
        self.file_manager.cancel()
        self.tool_registry.terminal_project.cancel()
        self.ai_engine.cancel_active_request()
        self.voice_controller.stop_speaking()
        if self.gemini_live.is_active:
            self.gemini_live.reset_conversation_turn()
        return self._session_id

    def start_new_conversation(self) -> str:
        """Start a fresh visible conversation session without deleting persistent memories."""
        self._reset_conversation_state()
        self.events.conversation_cleared.emit()
        self.events.conversation_session_started.emit(self._session_id)
        if self.gemini_live.is_active or self.voice_controller.voice_mode_enabled:
            self.set_state(AppState.LISTENING, "Started new conversation — listening.")
        else:
            self.set_state(AppState.IDLE, "Started new conversation.")
        self._record_activity(
            level="INFO",
            category="CONVERSATION",
            message=f"Started new conversation session ({self._session_id}). Persistent memories preserved.",
            state=self._state.value,
        )
        self.events.notification_raised.emit("INFO", "Started new conversation (memories preserved).")
        return self._session_id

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

        if "minimize_to_tray" in updates:
            enabled = bool(updates["minimize_to_tray"])
            self.settings.minimize_to_tray = enabled
            self.db_manager.set_setting("minimize_to_tray", str(enabled).lower())

        if "start_minimized_to_tray" in updates:
            start_min = bool(updates["start_minimized_to_tray"])
            self.settings.start_minimized_to_tray = start_min
            self.db_manager.set_setting("start_minimized_to_tray", str(start_min).lower())

        if "onboarding_completed" in updates:
            completed = bool(updates["onboarding_completed"])
            self.settings.onboarding_completed = completed
            self.db_manager.set_setting("onboarding_completed", str(completed).lower())

        if "offline_mode_only" in updates:
            offline_only = bool(updates["offline_mode_only"])
            self.settings.offline_mode_only = offline_only
            self.db_manager.set_setting("offline_mode_only", str(offline_only).lower())
            if offline_only and self.gemini_live.is_active:
                self.gemini_live.stop_session("Switched to Offline Mode.")

        if "auto_check_updates" in updates:
            auto_chk = bool(updates["auto_check_updates"])
            self.settings.auto_check_updates = auto_chk
            self.db_manager.set_setting("auto_check_updates", str(auto_chk).lower())

        if "auto_download_updates" in updates:
            auto_dl = bool(updates["auto_download_updates"])
            self.settings.auto_download_updates = auto_dl
            self.db_manager.set_setting("auto_download_updates", str(auto_dl).lower())

        if "update_manifest_url" in updates:
            m_url = str(updates["update_manifest_url"] or "").strip()
            self.settings.update_manifest_url = m_url
            self.db_manager.set_setting("update_manifest_url", m_url)

        if "update_allowed_hosts" in updates:
            hosts = str(updates["update_allowed_hosts"] or "").strip()
            self.settings.update_allowed_hosts = hosts
            self.db_manager.set_setting("update_allowed_hosts", hosts)

        if "update_remind_after" in updates:
            remind_val = str(updates["update_remind_after"] or "").strip()
            self.settings.update_remind_after = remind_val
            self.db_manager.set_setting("update_remind_after", remind_val)

        if "update_skipped_version" in updates:
            skip_val = str(updates["update_skipped_version"] or "").strip()
            self.settings.update_skipped_version = skip_val
            self.db_manager.set_setting("update_skipped_version", skip_val)

        if "voice_input_enabled" in updates:
            enabled = bool(updates["voice_input_enabled"])
            self.settings.voice_input_enabled = enabled
            self.db_manager.set_setting("voice_input_enabled", str(enabled).lower())

        if "voice_output_enabled" in updates:
            enabled = bool(updates["voice_output_enabled"])
            self.settings.voice_output_enabled = enabled
            self.db_manager.set_setting("voice_output_enabled", str(enabled).lower())

        if "wake_word_enabled" in updates:
            enabled = bool(updates["wake_word_enabled"])
            self.voice_controller.set_wake_word_enabled(enabled)
            actual = self.voice_controller.wake_word_enabled
            self.settings.wake_word_enabled = actual
            self.db_manager.set_setting("wake_word_enabled", str(actual).lower())

        if "trusted_desktop_mode" in updates:
            enabled = bool(updates["trusted_desktop_mode"])
            self.settings.trusted_desktop_mode = enabled
            self.permission_policy.set_trusted_desktop_mode(enabled)
            self.db_manager.set_setting("trusted_desktop_mode", str(enabled).lower())

        if "remember_approved_permissions" in updates:
            remember = bool(updates["remember_approved_permissions"])
            self.settings.remember_approved_permissions = remember
            self.permission_policy.set_remember_approved_permissions(remember)
            self.db_manager.set_setting("remember_approved_permissions", str(remember).lower())
            if not remember:
                # Disable automatic remembered allowances while keeping session intact until restart
                for attr, cat_name in _CATEGORY_POLICY_BINDINGS:
                    if getattr(self.settings, attr) == "always_allow":
                        self.permission_policy.set_category_policy(cat_name, "ask")
                        setattr(self.settings, attr, "ask")
                        self.db_manager.set_setting(attr, "ask")

        for attr, tool_name in _TOOL_POLICY_BINDINGS:
            if attr in updates:
                resolved = self.permission_policy.set_policy(tool_name, str(updates[attr]))
                setattr(self.settings, attr, resolved)
                self.db_manager.set_setting(attr, resolved)

        for attr, cat_name in _CATEGORY_POLICY_BINDINGS:
            if attr in updates:
                resolved_cat = self.permission_policy.set_category_policy(cat_name, str(updates[attr]))
                setattr(self.settings, attr, resolved_cat)
                self.db_manager.set_setting(attr, resolved_cat)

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

        if "audio_output_device_id" in updates:
            out_id = str(updates["audio_output_device_id"]).strip()
            self.settings.audio_output_device_id = out_id
            self.db_manager.set_setting("audio_output_device_id", out_id)

        if "mic_sensitivity" in updates:
            sens = max(0.5, min(1.5, float(updates["mic_sensitivity"])))
            self.settings.mic_sensitivity = sens
            self.db_manager.set_setting("mic_sensitivity", f"{sens:.2f}")

        if "playback_tail_delay_ms" in updates:
            tail_ms = max(150, min(1500, int(updates["playback_tail_delay_ms"])))
            self.settings.playback_tail_delay_ms = tail_ms
            self.db_manager.set_setting("playback_tail_delay_ms", str(tail_ms))

        if "voice_barge_in_enabled" in updates:
            barge = bool(updates["voice_barge_in_enabled"])
            self.settings.voice_barge_in_enabled = barge
            self.db_manager.set_setting("voice_barge_in_enabled", str(barge).lower())

        if "stop_speaking_shortcut" in updates:
            sc = str(updates["stop_speaking_shortcut"]).strip() or "Ctrl+Shift+X"
            self.settings.stop_speaking_shortcut = sc
            self.db_manager.set_setting("stop_speaking_shortcut", sc)

        if "stt_provider" in updates:
            provider = str(updates["stt_provider"]).strip()
            if provider not in AVAILABLE_STT_PROVIDERS:
                raise ValueError(f"Unsupported STT provider: {provider}")
            self.settings.stt_provider = provider
            self.db_manager.set_setting("stt_provider", provider)

        if "voice_engine_mode" in updates:
            mode = str(updates["voice_engine_mode"]).strip()
            if mode not in AVAILABLE_VOICE_ENGINES:
                raise ValueError(f"Unsupported voice engine mode: {mode}")
            self.settings.voice_engine_mode = mode
            self.db_manager.set_setting("voice_engine_mode", mode)
            if mode == "classic_pipeline" and self.gemini_live.is_active:
                self.gemini_live.stop_session("Switched to Classic Voice Pipeline.")

        if "gemini_live_model" in updates:
            live_mod = str(updates["gemini_live_model"]).strip()
            if live_mod:
                self.settings.gemini_live_model = live_mod
                self.db_manager.set_setting("gemini_live_model", live_mod)

        if "gemini_live_voice" in updates:
            live_voice = str(updates["gemini_live_voice"]).strip()
            if live_voice in AVAILABLE_GEMINI_LIVE_VOICES:
                self.settings.gemini_live_voice = live_voice
                self.db_manager.set_setting("gemini_live_voice", live_voice)

        if "preferred_email_service" in updates:
            email_svc = str(updates["preferred_email_service"]).strip().lower()
            if email_svc not in AVAILABLE_EMAIL_SERVICES:
                raise ValueError(f"Unsupported email service: {email_svc}")
            self.settings.preferred_email_service = email_svc
            self.desktop_automation.preferred_email_service = email_svc
            self.db_manager.set_setting("preferred_email_service", email_svc)

        ai_cfg = self.settings.ai_provider
        if "ai_provider" in updates:
            provider = str(updates["ai_provider"]).strip()
            if provider not in AVAILABLE_AI_PROVIDERS:
                raise ValueError(f"Unsupported AI provider: {provider}")
            ai_cfg.provider_name = provider
            self.db_manager.set_setting("ai_provider", provider)

        if "ai_gemini_model" in updates:
            model = str(updates["ai_gemini_model"]).strip()
            ai_cfg.gemini_model = model
            self.db_manager.set_setting("ai_gemini_model", model)

        if "ai_model" in updates:
            model = str(updates["ai_model"]).strip()
            ai_cfg.model_name = model
            self.db_manager.set_setting("ai_model", model)

        if "ai_endpoint_url" in updates:
            url = str(updates["ai_endpoint_url"]).strip()
            ai_cfg.endpoint_url = url
            self.db_manager.set_setting("ai_endpoint_url", url)

        if "ai_ollama_endpoint_url" in updates:
            url = str(updates["ai_ollama_endpoint_url"]).strip()
            ai_cfg.ollama_endpoint_url = url
            self.db_manager.set_setting("ai_ollama_endpoint_url", url)

        if "ai_ollama_model" in updates:
            model = str(updates["ai_ollama_model"]).strip()
            ai_cfg.ollama_model = model
            self.db_manager.set_setting("ai_ollama_model", model)

        if "ai_temperature" in updates:
            temp = max(0.0, min(1.5, float(updates["ai_temperature"])))
            ai_cfg.temperature = temp
            self.db_manager.set_setting("ai_temperature", f"{temp:.2f}")

        if "ai_max_tokens" in updates:
            tokens = max(100, min(4000, int(updates["ai_max_tokens"])))
            ai_cfg.max_tokens = tokens
            self.db_manager.set_setting("ai_max_tokens", str(tokens))

        if "ai_streaming_enabled" in updates:
            enabled = bool(updates["ai_streaming_enabled"])
            ai_cfg.streaming_enabled = enabled
            self.db_manager.set_setting("ai_streaming_enabled", str(enabled).lower())

        if "ai_memory_enabled" in updates:
            enabled = bool(updates["ai_memory_enabled"])
            ai_cfg.memory_enabled = enabled
            self.db_manager.set_setting("ai_memory_enabled", str(enabled).lower())

        if "ai_ollama_fallback_enabled" in updates:
            enabled = bool(updates["ai_ollama_fallback_enabled"])
            ai_cfg.ollama_fallback_enabled = enabled
            self.db_manager.set_setting("ai_ollama_fallback_enabled", str(enabled).lower())

        self.voice_controller.apply_settings(self.settings)
        self.ai_engine.apply_settings(self.settings)
        self.gemini_live.update_audio_preferences(
            volume=self.settings.speech_volume,
            output_device_id=self.settings.audio_output_device_id,
            playback_tail_delay_ms=self.settings.playback_tail_delay_ms,
            voice_barge_in_enabled=self.settings.voice_barge_in_enabled,
        )
        self._sync_live_wake_routing()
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

    def restore_default_settings(self) -> dict[str, Any]:
        """Restore non-secret preferences to defaults while preserving credentials, chats, and memories."""
        from config.settings import AppSettings, DEFAULT_GEMINI_LIVE_MODEL, DEFAULT_GEMINI_LIVE_VOICE, DEFAULT_THEME

        defaults = {
            "theme": DEFAULT_THEME,
            "launch_on_startup": False,
            "start_minimized_to_tray": False,
            "minimize_to_tray": False,
            "offline_mode_only": False,
            "sound_effects_enabled": True,
            "animations_enabled": True,
            "voice_input_enabled": True,
            "voice_output_enabled": True,
            "wake_word_enabled": True,
            "speech_rate": 1.15,
            "speech_volume": 0.85,
            "auto_check_updates": True,
            "mic_sensitivity": 1.0,
            "playback_tail_delay_ms": 400,
            "voice_barge_in_enabled": False,
            "stop_speaking_shortcut": "Ctrl+Shift+X",
            "stt_provider": "offline_vosk",
            "voice_engine_mode": "gemini_live",
            "gemini_live_model": DEFAULT_GEMINI_LIVE_MODEL,
            "gemini_live_voice": DEFAULT_GEMINI_LIVE_VOICE,
            "preferred_email_service": "gmail",
            "trusted_desktop_mode": True,
            "remember_approved_permissions": False,
            "ai_gemini_model": AppSettings().ai_provider.gemini_model,
            "ai_temperature": 0.7,
            "ai_max_tokens": 800,
            "ai_streaming_enabled": True,
            "ai_memory_enabled": True,
            "ai_ollama_fallback_enabled": True,
            "onboarding_completed": True,
        }
        return self.update_settings(defaults)

    def clear_conversations(self) -> int:
        """Delete stored conversation history, cancel pending tasks, stop audio, and reset UI cleanly."""
        self._reset_conversation_state()
        removed = self.db_manager.clear_conversations() if self.db_manager.is_initialized else 0
        self.events.conversation_cleared.emit()
        self.events.conversation_session_started.emit(self._session_id)
        if self.gemini_live.is_active or self.voice_controller.voice_mode_enabled:
            self.set_state(AppState.LISTENING, "Conversation cleared — listening.")
        else:
            self.set_state(AppState.IDLE, "Conversation cleared — ready.")
        self._record_activity(
            level="INFO",
            category="CONVERSATION",
            message=f"Cleared {removed} conversation message(s); started session {self._session_id}.",
            state=self._state.value,
        )
        self.events.notification_raised.emit("INFO", f"Cleared {removed} conversation message(s).")
        play_ui_sound(self.settings.sound_effects_enabled, "info")
        return removed

    def execute_quick_action(self, action_id: str) -> QuickActionResult:
        """Run an allow-listed Windows quick action cleanly with state transitions."""
        self._idle_reset_timer.stop()
        action_map = {
            "open_chrome": self.quick_actions.open_chrome,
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
        if health.get("disk_low") and not self._low_disk_warned:
            self._low_disk_warned = True
            free_gb = health.get("disk_free_gb", "?")
            msg = (
                f"Low disk space detected ({free_gb} GB free). Consider freeing space for Windows; "
                "ORBIT AI will never delete files automatically."
            )
            self._logger.warning(msg)
            self.events.notification_raised.emit("WARNING", msg)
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

    # ------------------------------------------------------------------
    # Phase 1 Skydive-style desktop agent orchestration
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_desktop_goal(cleaned_text: str) -> str:
        """Detect explicit agent goals (e.g. 'agent: ...', 'goal: ...') or chained desktop tasks."""
        text = (cleaned_text or "").strip()
        if not text:
            return ""
        m = re.match(r"^(?:agent|goal|automate|task)\s*:\s*(.+)$", text, re.IGNORECASE)
        if m:
            return m.group(1).strip()
        low = text.lower()
        # Multi-step natural-language desktop goal heuristic (requires action verb + chaining + UI target)
        has_action = any(
            v in low for v in ("open ", "go to ", "navigate ", "launch ", "switch to ", "find ")
        )
        has_chain = any(c in low for c in (" and then ", " then ", " after that ", " and click ", " and type "))
        has_ui_target = any(
            t in low
            for t in ("chrome", "browser", "notepad", "explorer", "vscode", "vs code", "tab", "window", "button", "search", "draft", "settings", "youtube")
        )
        if has_action and has_chain and has_ui_target:
            return text
        return ""

    def _get_active_agent_provider(self) -> tuple[Any, str]:
        cfg = self.settings.ai_provider
        if cfg.provider_name == "ollama":
            return self.ai_engine.ollama_provider, cfg.ollama_model or "llama3.2"
        if cfg.provider_name == "openai":
            return self.ai_engine.openai_provider, cfg.model_name or "gpt-4o-mini"
        if cfg.provider_name == "gemini":
            return self.ai_engine.gemini_provider, cfg.gemini_model or "gemini-3.5-flash-lite"
        if self.ai_engine.gemini_provider.is_configured():
            return self.ai_engine.gemini_provider, cfg.gemini_model or "gemini-3.5-flash-lite"
        if self.ai_engine.openai_provider.is_configured():
            return self.ai_engine.openai_provider, cfg.model_name or "gpt-4o-mini"
        if cfg.ollama_fallback_enabled and self.ai_engine.ollama_provider.is_configured():
            return self.ai_engine.ollama_provider, cfg.ollama_model or "llama3.2"
        return None, ""

    def _request_agent_tool_approval(self, tool_name: str, args: dict[str, Any]) -> bool:
        app = QCoreApplication.instance()
        if app is None or QThread.currentThread() is app.thread():
            return bool(self._request_tool_approval(tool_name, args))
        req_id = f"agent-appr-{uuid.uuid4().hex[:8]}"
        ev = threading.Event()
        box: list[bool] = [False]
        with self._agent_approval_lock:
            self._agent_approval_waiters[req_id] = (ev, box)
        self._live_tool_bridge.agent_approval_requested.emit(req_id, tool_name, dict(args or {}))
        ev.wait()
        return bool(box[0])

    def _on_agent_approval_requested(self, req_id: str, tool_name: str, args: dict[str, Any]) -> None:
        approved = False
        try:
            approved = bool(self._request_tool_approval(tool_name, args))
        finally:
            with self._agent_approval_lock:
                waiter = self._agent_approval_waiters.pop(req_id, None)
            if waiter is not None:
                ev, box = waiter
                box[0] = approved
                ev.set()

    def _on_agent_state_updated(self, snapshot: dict[str, Any]) -> None:
        self.events.agent_status_changed.emit(snapshot)
        phase = str(snapshot.get("phase", "")).lower()
        detail = str(snapshot.get("status_detail", "") or "")
        if phase in {"observing", "detecting", "grounding", "thinking"}:
            self.set_state(AppState.THINKING, detail or "Analyzing desktop...")
        elif phase in {"executing", "verifying"}:
            self.set_state(AppState.EXECUTING, detail or "Executing desktop step...")
        elif phase == "waiting_approval":
            self.set_state(AppState.WAITING_FOR_APPROVAL, detail or "Approval required.")
        elif phase == "completed":
            self.set_state(AppState.COMPLETED, detail or "Desktop task completed.")
        elif phase in {"cancelled", "paused_user_input"}:
            self.set_state(AppState.IDLE, detail or "Manual control active.")
        elif phase == "failed":
            self.set_state(AppState.ERROR, detail or "Desktop task failed.")

    def _on_agent_task_finished(self, _task_id: str, phase: str, summary: str) -> None:
        level = "INFO" if phase in {"completed", "cancelled"} else "WARNING"
        self._record_activity(level, "DESKTOP_AGENT", summary, self._state.value)
        if summary and phase in {"completed", "failed"}:
            self._speak_if_active(summary)
        if phase == "completed":
            self._idle_reset_timer.start(2200)

    def run_desktop_goal(self, goal: str) -> bool:
        """Launch the Phase 1 real-time desktop agent for a natural-language goal."""
        cleaned = (goal or "").strip()
        if not cleaned or self._shutting_down:
            return False
        self._record_activity("INFO", "DESKTOP_AGENT", f"Goal started: {cleaned}", AppState.THINKING.value)
        return self.desktop_agent.start_goal(cleaned)

    def stop_agent(self, reason: str = "Stopped by user.") -> None:
        """Stop the active desktop agent immediately."""
        self.desktop_agent.stop(reason)

    def pause_agent_for_user(self, reason: str = "Manual control active — ORBIT paused.") -> None:
        """Pause automation and yield control back to the user immediately."""
        self.desktop_agent.pause_for_user(reason)

    def resume_agent(self) -> bool:
        """Resume a paused desktop agent task from the current desktop state."""
        return self.desktop_agent.resume()

    def redirect_agent(self, new_goal: str) -> bool:
        """Redirect the active desktop agent task to a new natural-language goal."""
        cleaned = (new_goal or "").strip()
        if not cleaned:
            return False
        self._record_activity("INFO", "DESKTOP_AGENT", f"Goal redirected: {cleaned}", AppState.THINKING.value)
        return self.desktop_agent.redirect(cleaned)

    def shutdown(self) -> None:
        """Perform clean, idempotent controller shutdown."""
        if self._shutting_down:
            return
        self._shutting_down = True
        self._idle_reset_timer.stop()
        with self._agent_approval_lock:
            for ev, box in self._agent_approval_waiters.values():
                box[0] = False
                ev.set()
            self._agent_approval_waiters.clear()
        self.desktop_agent.shutdown()
        self.desktop_automation.cancel()
        self.gemini_live.stop_session("Shutting down.")
        self.ai_engine.shutdown()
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
