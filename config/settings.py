"""Central configuration management for ORBIT AI."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

APP_NAME = "ORBIT AI"
APP_TAGLINE = "Your AI. Your Desktop. Your Universe."
APP_VERSION = "0.4.0"
APP_IDENTIFIER = "OrbitAI.DesktopAssistant"
DEFAULT_THEME = "dark_orbital"
AVAILABLE_THEMES = ("dark_orbital", "midnight_cyan", "deep_cobalt")
AVAILABLE_STT_PROVIDERS = ("offline_vosk", "online_google")
AVAILABLE_AI_PROVIDERS = ("unconfigured", "gemini", "openai", "ollama")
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
    sound_effects_enabled: bool = True
    animations_enabled: bool = True
    voice_input_enabled: bool = True
    voice_output_enabled: bool = True
    voice_name: str = ""
    speech_rate: float = 1.0
    speech_volume: float = 0.85
    microphone_device_id: str = ""
    stt_provider: str = "offline_vosk"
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
        if self.stt_provider not in AVAILABLE_STT_PROVIDERS:
            self.stt_provider = "offline_vosk"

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
            "sound_effects_enabled": self.sound_effects_enabled,
            "animations_enabled": self.animations_enabled,
            "voice_input_enabled": self.voice_input_enabled,
            "voice_output_enabled": self.voice_output_enabled,
            "voice_name": self.voice_name,
            "speech_rate": self.speech_rate,
            "speech_volume": self.speech_volume,
            "microphone_device_id": self.microphone_device_id,
            "stt_provider": self.stt_provider,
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
