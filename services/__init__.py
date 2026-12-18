"""Service layer for ORBIT AI."""

from services.ai_engine import AIEngine
from services.ai_provider import (
    AIAuthenticationError,
    AIMessage,
    AIModelUnavailableError,
    AINetworkError,
    AIProviderError,
    AIProviderInterface,
    AIRateLimitError,
    AIRequestCancelledError,
    AIResponseChunk,
    AIToolCall,
)
from services.audio_manager import AudioDeviceError, AudioDeviceInfo, AudioManager, MicrophoneTestResult
from services.context_manager import ContextManager
from services.gemini_provider import DEFAULT_GEMINI_MODEL, RECOMMENDED_GEMINI_MODELS, GeminiProvider
from services.intent_detector import IntentAnalysis, IntentDetector, IntentType
from services.logging_service import get_logger, initialize_logging, install_exception_hook, shutdown_logging
from services.memory_manager import MemoryManager, MemoryRecord
from services.ollama_provider import OllamaProvider
from services.openai_provider import OpenAIProvider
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
    WindowsCredentialStore,
    contains_sensitive_content,
    is_sensitive_key,
    sanitize_log_message,
    validate_user_input,
)
from services.speech_to_text import SpeechRecognitionResult, SpeechToTextService
from services.text_to_speech import TextToSpeechService, VoiceInfo
from services.tool_registry import ToolDefinition, ToolExecutionResult, ToolRegistry
from services.voice_controller import VoiceController

__all__ = [
    "AIAuthenticationError",
    "AIEngine",
    "AIMessage",
    "AIModelUnavailableError",
    "AINetworkError",
    "AIProviderError",
    "AIProviderInterface",
    "AIRateLimitError",
    "AIRequestCancelledError",
    "AIResponseChunk",
    "AIToolCall",
    "AudioDeviceError",
    "AudioDeviceInfo",
    "AudioManager",
    "ContextManager",
    "CredentialStoreInterface",
    "DEFAULT_GEMINI_MODEL",
    "GeminiProvider",
    "IntentAnalysis",
    "IntentDetector",
    "IntentType",
    "MemoryManager",
    "MemoryRecord",
    "MicrophoneTestResult",
    "NoOpCredentialStore",
    "OllamaProvider",
    "OpenAIProvider",
    "QuickActionResult",
    "QuickActionsService",
    "RECOMMENDED_GEMINI_MODELS",
    "SingleInstanceGuard",
    "SpeechRecognitionResult",
    "SpeechToTextService",
    "StartupPreferenceService",
    "TextToSpeechService",
    "ToolDefinition",
    "ToolExecutionResult",
    "ToolRegistry",
    "VoiceController",
    "VoiceInfo",
    "WindowsCredentialStore",
    "contains_sensitive_content",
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
