"""Provider-independent AI interfaces, data models, and error hierarchy for ORBIT AI."""

from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Iterator


class AIProviderError(RuntimeError):
    """Base error raised by AI reasoning providers."""


class AIAuthenticationError(AIProviderError):
    """Raised when provider API authentication fails or credentials are missing."""


class AIRateLimitError(AIProviderError):
    """Raised when a provider rejects a request due to rate or quota limits."""


class AINetworkError(AIProviderError):
    """Raised on network timeouts, DNS failures, or unreachable endpoints."""


class AIModelUnavailableError(AIProviderError):
    """Raised when the requested model does not exist or is not installed locally."""


class AIRequestCancelledError(AIProviderError):
    """Raised when an active AI generation request is cancelled by the user."""


@dataclass(frozen=True, slots=True)
class AIToolCall:
    """Normalized tool/function invocation requested by an AI model."""

    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AIMessage:
    """Provider-neutral chat message."""

    role: str  # "system", "user", "assistant", "tool"
    content: str
    tool_calls: tuple[AIToolCall, ...] = ()
    tool_call_id: str = ""
    name: str = ""
    provider_payload: Any = None
    images: tuple[tuple[bytes, str], ...] = ()  # optional (raw_bytes, mime_type) attachments


@dataclass(frozen=True, slots=True)
class AIResponseChunk:
    """Single streaming or final chunk yielded by an AIProviderInterface."""

    delta_text: str = ""
    done: bool = False
    tool_calls: tuple[AIToolCall, ...] = ()
    finish_reason: str = ""
    provider_payload: Any = None


class AIProviderInterface(ABC):
    """Abstract contract implemented by cloud and local AI providers."""

    @property
    @abstractmethod
    def provider_id(self) -> str:
        """Short identifier such as 'openai' or 'ollama'."""

    @abstractmethod
    def is_configured(self) -> bool:
        """Return True if minimum local/credential requirements appear present."""

    @abstractmethod
    def test_connection(self, model: str) -> tuple[bool, str]:
        """Verify connectivity, authentication, and model availability."""

    @abstractmethod
    def list_models(self) -> list[str]:
        """Return available model identifiers when discoverable."""

    @abstractmethod
    def stream_chat(
        self,
        messages: list[AIMessage],
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 800,
        tools: list[dict[str, Any]] | None = None,
        stream: bool = True,
        cancel_event: threading.Event | None = None,
    ) -> Iterator[AIResponseChunk]:
        """Yield progressive response chunks and optional validated tool calls."""
