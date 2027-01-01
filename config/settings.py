"""Central configuration management for ORBIT AI."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

APP_NAME = "ORBIT AI"
APP_TAGLINE = "Your AI. Your Desktop. Your Universe."
APP_VERSION = "0.5.3"
APP_IDENTIFIER = "OrbitAI.DesktopAssistant"
DEFAULT_THEME = "orbit_obsidian"
AVAILABLE_THEMES = ("orbit_obsidian", "orbit_burgundy", "dark_orbital", "midnight_cyan", "deep_cobalt")
AVAILABLE_STT_PROVIDERS = ("offline_vosk", "online_google")
AVAILABLE_STT_LANGUAGES = ("en-IN", "en-US", "hi-IN", "te-IN")
AVAILABLE_AI_PROVIDERS = ("unconfigured", "gemini", "openai", "ollama")
AVAILABLE_EMAIL_SERVICES = ("gmail", "outlook")
AVAILABLE_VOICE_ENGINES = ("gemini_live", "classic_pipeline")
AVAILABLE_GEMINI_LIVE_MODELS = (
    "gemini-3.8-live",
    "gemini-4-live",
    "gemini-3.1-flash-live-preview",
    "gemini-2.5-flash-native-audio-latest",
)
AVAILABLE_GEMINI_LIVE_VOICES = ("Aoede", "Kore", "Puck", "Charon", "Fenrir", "Leda", "Orus", "Zephyr")
DEFAULT_GEMINI_LIVE_MODEL = "gemini-3.8-live"
DEFAULT_GEMINI_LIVE_VOICE = "Aoede"
VALID_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}


def get_default_data_dir() -> Path:
    """Return the per-user Windows local application data directory for ORBIT AI."""
    override = os.environ.get("ORBIT_AI_DATA_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()

    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        base_dir = Path(local_app_data)
    else:
        base_dir = Path.home() / "AppData" / "Local"

    return (base_dir / "ORBIT-AI").resolve()


@dataclass(slots=True)
class AIProviderConfig:
    """Non-secret configuration for ORBIT AI's hybrid reasoning engine (Part 4)."""

    provider_name: str = "unconfigured"
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_credential_reference: str = "gemini_api_key"  # Windows Credential Manager key; never raw secret.
    model_name: str = "gpt-4o-mini"
    endpoint_url: str = "https://api.openai.com/v1"
    credential_reference: str = "openai_api_key"  # Windows Credential Manager key; never a raw secret.
    ollama_endpoint_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "llama3.2"
    temperature: float = 0.7
    max_tokens: int = 800
    streaming_enabled: bool = True
    memory_enabled: bool = True
    ollama_fallback_enabled: bool = True


@dataclass(slots=True)
class AppSettings:
    """Application settings loaded at startup without exposing credentials."""

    app_name: str = APP_NAME
    tagline: str = APP_TAGLINE
    version: str = APP_VERSION
    app_identifier: str = APP_IDENTIFIER
    theme: str = DEFAULT_THEME
    launch_on_startup: bool = False
    start_minimized_to_tray: bool = False
    minimize_to_tray: bool = False
    onboarding_completed: bool = False
    offline_mode_only: bool = False
    auto_check_updates: bool = True
    auto_download_updates: bool = True
    update_manifest_url: str = ""
    update_allowed_hosts: str = ""
    update_remind_after: str = ""
    update_skipped_version: str = ""
    sound_effects_enabled: bool = True
    animations_enabled: bool = True
    voice_input_enabled: bool = True
    voice_output_enabled: bool = True
    wake_word_enabled: bool = True
    voice_name: str = ""
    speech_rate: float = 1.15
    speech_volume: float = 0.85
    microphone_device_id: str = ""
    audio_output_device_id: str = ""
    mic_sensitivity: float = 1.0
    playback_tail_delay_ms: int = 400
    voice_barge_in_enabled: bool = False
    stop_speaking_shortcut: str = "Ctrl+Shift+X"
    stt_provider: str = "offline_vosk"
    stt_language: str = "en-IN"
    voice_engine_mode: str = "gemini_live"
    gemini_live_model: str = DEFAULT_GEMINI_LIVE_MODEL
    gemini_live_voice: str = DEFAULT_GEMINI_LIVE_VOICE
    preferred_email_service: str = "gmail"
    trusted_desktop_mode: bool = True
    remember_approved_permissions: bool = False
    perm_cat_desktop_observation: str = "ask"
    perm_cat_app_launch_activation: str = "ask"
    perm_cat_keyboard_mouse_control: str = "ask"
    perm_cat_text_typing_editing: str = "ask"
    perm_cat_clipboard_operations: str = "ask"
    perm_cat_browser_navigation_tabs: str = "ask"
    perm_cat_scrolling_ui_inspection: str = "ask"
    perm_cat_file_reading: str = "ask"
    tool_policy_open_chrome: str = "ask"
    tool_policy_open_browser: str = "ask"
    tool_policy_open_file_explorer: str = "ask"
    tool_policy_open_vscode: str = "ask"
    tool_policy_get_system_info: str = "always_allow"
    tool_policy_take_screenshot: str = "ask"
    tool_policy_save_memory: str = "ask"
    tool_policy_desktop_interact: str = "ask"
    tool_policy_prepare_email_draft: str = "ask"
    tool_policy_send_email: str = "ask"
    tool_policy_app_control: str = "ask"
    tool_policy_clipboard_action: str = "ask"
    tool_policy_keyboard_action: str = "ask"
    tool_policy_browser_tabs: str = "ask"
    tool_policy_web_search: str = "ask"
    tool_policy_manage_window: str = "ask"
    tool_policy_launch_app: str = "ask"
    tool_policy_ui_inspect: str = "always_allow"
    single_instance_enabled: bool = True
    data_dir: Path = field(default_factory=get_default_data_dir)
    db_path: Path = field(init=False)
    log_dir: Path = field(init=False)
    log_file: Path = field(init=False)
    models_dir: Path = field(init=False)
    log_level: str = "INFO"
    ai_provider: AIProviderConfig = field(default_factory=AIProviderConfig)

    def __post_init__(self) -> None:
        self.data_dir = Path(self.data_dir).resolve()
        self.db_path = self.data_dir / "data" / "orbit_ai.db"
        self.log_dir = self.data_dir / "logs"
        self.log_file = self.log_dir / "orbit_ai.log"
        self.models_dir = self.data_dir / "models"

        self.speech_rate = max(0.5, min(2.0, float(self.speech_rate)))
        self.speech_volume = max(0.0, min(1.0, float(self.speech_volume)))
        self.mic_sensitivity = max(0.5, min(1.5, float(self.mic_sensitivity)))
        self.playback_tail_delay_ms = max(150, min(1500, int(self.playback_tail_delay_ms)))
        self.voice_barge_in_enabled = bool(self.voice_barge_in_enabled)
        self.stop_speaking_shortcut = (self.stop_speaking_shortcut or "Ctrl+Shift+X").strip() or "Ctrl+Shift+X"
        if self.stt_provider not in AVAILABLE_STT_PROVIDERS:
            self.stt_provider = "offline_vosk"
        if self.voice_engine_mode not in AVAILABLE_VOICE_ENGINES:
            self.voice_engine_mode = "gemini_live"
        if not self.gemini_live_model.strip():
            self.gemini_live_model = DEFAULT_GEMINI_LIVE_MODEL
        if self.gemini_live_voice not in AVAILABLE_GEMINI_LIVE_VOICES:
            self.gemini_live_voice = DEFAULT_GEMINI_LIVE_VOICE

        normalized_level = self.log_level.upper().strip()
        if normalized_level not in VALID_LOG_LEVELS:
            normalized_level = "INFO"
        self.log_level = normalized_level

    def ensure_directories(self) -> None:
        """Create required application data subdirectories safely."""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.models_dir.mkdir(parents=True, exist_ok=True)

    def to_public_dict(self) -> dict[str, str | bool | float]:
        """Return non-sensitive settings suitable for display or diagnostics."""
        return {
            "app_name": self.app_name,
            "version": self.version,
            "theme": self.theme,
            "launch_on_startup": self.launch_on_startup,
            "start_minimized_to_tray": self.start_minimized_to_tray,
            "minimize_to_tray": self.minimize_to_tray,
            "onboarding_completed": self.onboarding_completed,
            "offline_mode_only": self.offline_mode_only,
            "auto_check_updates": self.auto_check_updates,
            "auto_download_updates": self.auto_download_updates,
            "update_manifest_url": self.update_manifest_url,
            "update_allowed_hosts": self.update_allowed_hosts,
            "update_remind_after": self.update_remind_after,
            "update_skipped_version": self.update_skipped_version,
            "sound_effects_enabled": self.sound_effects_enabled,
            "animations_enabled": self.animations_enabled,
            "voice_input_enabled": self.voice_input_enabled,
            "voice_output_enabled": self.voice_output_enabled,
            "wake_word_enabled": self.wake_word_enabled,
            "voice_name": self.voice_name,
            "speech_rate": self.speech_rate,
            "speech_volume": self.speech_volume,
            "microphone_device_id": self.microphone_device_id,
            "audio_output_device_id": self.audio_output_device_id,
            "mic_sensitivity": self.mic_sensitivity,
            "playback_tail_delay_ms": self.playback_tail_delay_ms,
            "voice_barge_in_enabled": self.voice_barge_in_enabled,
            "stop_speaking_shortcut": self.stop_speaking_shortcut,
            "stt_provider": self.stt_provider,
            "stt_language": self.stt_language,
            "voice_engine_mode": self.voice_engine_mode,
            "gemini_live_model": self.gemini_live_model,
            "gemini_live_voice": self.gemini_live_voice,
            "preferred_email_service": self.preferred_email_service,
            "trusted_desktop_mode": self.trusted_desktop_mode,
            "remember_approved_permissions": self.remember_approved_permissions,
            "perm_cat_desktop_observation": self.perm_cat_desktop_observation,
            "perm_cat_app_launch_activation": self.perm_cat_app_launch_activation,
            "perm_cat_keyboard_mouse_control": self.perm_cat_keyboard_mouse_control,
            "perm_cat_text_typing_editing": self.perm_cat_text_typing_editing,
            "perm_cat_clipboard_operations": self.perm_cat_clipboard_operations,
            "perm_cat_browser_navigation_tabs": self.perm_cat_browser_navigation_tabs,
            "perm_cat_scrolling_ui_inspection": self.perm_cat_scrolling_ui_inspection,
            "perm_cat_file_reading": self.perm_cat_file_reading,
            "tool_policy_open_chrome": self.tool_policy_open_chrome,
            "tool_policy_open_browser": self.tool_policy_open_browser,
            "tool_policy_open_file_explorer": self.tool_policy_open_file_explorer,
            "tool_policy_open_vscode": self.tool_policy_open_vscode,
            "tool_policy_get_system_info": self.tool_policy_get_system_info,
            "tool_policy_take_screenshot": self.tool_policy_take_screenshot,
            "tool_policy_save_memory": self.tool_policy_save_memory,
            "tool_policy_desktop_interact": self.tool_policy_desktop_interact,
            "tool_policy_prepare_email_draft": self.tool_policy_prepare_email_draft,
            "tool_policy_send_email": self.tool_policy_send_email,
            "tool_policy_app_control": self.tool_policy_app_control,
            "tool_policy_clipboard_action": self.tool_policy_clipboard_action,
            "tool_policy_keyboard_action": self.tool_policy_keyboard_action,
            "tool_policy_browser_tabs": self.tool_policy_browser_tabs,
            "tool_policy_web_search": self.tool_policy_web_search,
            "tool_policy_manage_window": self.tool_policy_manage_window,
            "tool_policy_launch_app": self.tool_policy_launch_app,
            "tool_policy_ui_inspect": self.tool_policy_ui_inspect,
            "single_instance_enabled": self.single_instance_enabled,
            "data_dir": str(self.data_dir),
            "db_path": str(self.db_path),
            "log_dir": str(self.log_dir),
            "models_dir": str(self.models_dir),
            "log_level": self.log_level,
            "ai_provider": self.ai_provider.provider_name,
            "ai_gemini_model": self.ai_provider.gemini_model,
            "ai_model": self.ai_provider.model_name,
            "ai_endpoint_url": self.ai_provider.endpoint_url,
            "ai_ollama_endpoint_url": self.ai_provider.ollama_endpoint_url,
            "ai_ollama_model": self.ai_provider.ollama_model,
            "ai_temperature": self.ai_provider.temperature,
            "ai_max_tokens": self.ai_provider.max_tokens,
            "ai_streaming_enabled": self.ai_provider.streaming_enabled,
            "ai_memory_enabled": self.ai_provider.memory_enabled,
            "ai_ollama_fallback_enabled": self.ai_provider.ollama_fallback_enabled,
        }


def load_settings(data_dir: Path | str | None = None, create_dirs: bool = True) -> AppSettings:
    """Load application configuration from environment defaults and ensure storage paths exist."""
    resolved_dir = Path(data_dir).resolve() if data_dir is not None else get_default_data_dir()
    env_log_level = os.environ.get("ORBIT_AI_LOG_LEVEL", "INFO")
    theme = os.environ.get("ORBIT_AI_THEME", DEFAULT_THEME).strip() or DEFAULT_THEME

    settings = AppSettings(
        data_dir=resolved_dir,
        log_level=env_log_level,
        theme=theme,
    )
    if create_dirs:
        settings.ensure_directories()
    return settings
