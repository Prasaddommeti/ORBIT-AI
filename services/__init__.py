"""Service layer for ORBIT AI."""

from services.audio_manager import AudioDeviceError, AudioDeviceInfo, AudioManager, MicrophoneTestResult
from services.logging_service import get_logger, initialize_logging, install_exception_hook, shutdown_logging
from services.quick_actions_service import (
    QuickActionResult,
    QuickActionsService,
    StartupPreferenceService,
    get_system_health,
    play_ui_sound,
)
from services.security_service import (
    CredentialStoreInterface,
    NoOpCredentialStore,
    SingleInstanceGuard,
    is_sensitive_key,
    sanitize_log_message,
    validate_user_input,
)
from services.speech_to_text import SpeechRecognitionResult, SpeechToTextService
from services.text_to_speech import TextToSpeechService, VoiceInfo
from services.voice_controller import VoiceController

__all__ = [
    "AudioDeviceError",
    "AudioDeviceInfo",
    "AudioManager",
    "CredentialStoreInterface",
    "MicrophoneTestResult",
    "NoOpCredentialStore",
    "QuickActionResult",
    "QuickActionsService",
    "SingleInstanceGuard",
    "SpeechRecognitionResult",
    "SpeechToTextService",
    "StartupPreferenceService",
    "TextToSpeechService",
    "VoiceController",
    "VoiceInfo",
    "get_logger",
    "get_system_health",
    "initialize_logging",
    "install_exception_hook",
    "is_sensitive_key",
    "play_ui_sound",
    "sanitize_log_message",
    "shutdown_logging",
    "validate_user_input",
]
