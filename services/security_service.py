"""Security boundary utilities for ORBIT AI (separate from UI code)."""

from __future__ import annotations

import ctypes
import re
import sys
from abc import ABC, abstractmethod

_SENSITIVE_KEY_TOKENS = ("api_key", "apikey", "password", "secret", "token", "credential", "private_key")

_SECRET_PATTERNS = [
    re.compile(r"(?i)(api[_-]?key|password|secret|token)\s*[:=]\s*([^\s,;'\"]+)"),
    re.compile(r"(?i)(Bearer)\s+([A-Za-z0-9\-._~+/]+=*)"),
    re.compile(r"\b(sk-[A-Za-z0-9]{16,})\b"),
]

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def is_sensitive_key(key: str) -> bool:
    """Return True if a setting key name indicates sensitive credential material."""
    normalized = key.strip().lower()
    return any(token in normalized for token in _SENSITIVE_KEY_TOKENS)


def sanitize_log_message(message: str) -> str:
    """Mask common credential patterns in log strings before writing to disk or console."""
    sanitized = message
    for pattern in _SECRET_PATTERNS:
        if pattern.groups == 2:
            sanitized = pattern.sub(r"\1=[REDACTED]", sanitized)
        else:
            sanitized = pattern.sub("[REDACTED]", sanitized)
    return sanitized


def validate_user_input(text: str, max_length: int = 4000) -> tuple[bool, str, str]:
    """Validate and normalize user command text without executing anything.

    Returns:
        (is_valid, sanitized_text, error_message)
    """
    if not isinstance(text, str):
        return False, "", "Command input must be text."

    cleaned = _CONTROL_CHARS_RE.sub("", text).strip()
    if not cleaned:
        return False, "", "Please enter a message or command."

    if len(cleaned) > max_length:
        return False, "", f"Input exceeds maximum length of {max_length} characters."

    return True, cleaned, ""


class CredentialStoreInterface(ABC):
    """Abstract boundary for future secure credential storage (Windows Credential Manager)."""

    @abstractmethod
    def get_secret(self, reference: str) -> str | None:
        """Retrieve a secret by reference key from secure OS storage."""

    @abstractmethod
    def set_secret(self, reference: str, value: str) -> None:
        """Store a secret by reference key in secure OS storage."""

    @abstractmethod
    def delete_secret(self, reference: str) -> None:
        """Remove a secret by reference key from secure OS storage."""


class NoOpCredentialStore(CredentialStoreInterface):
    """Part 1 placeholder store that explicitly prevents plaintext credential storage."""

    def get_secret(self, reference: str) -> str | None:
        return None

    def set_secret(self, reference: str, value: str) -> None:
        raise NotImplementedError(
            "Credential storage requires Windows Credential Manager integration (planned for Part 4/7)."
        )

    def delete_secret(self, reference: str) -> None:
        return None


class SingleInstanceGuard:
    """Prevents accidental duplicate ORBIT AI desktop instances on Windows."""

    def __init__(self, mutex_name: str = "Local\\ORBIT_AI_SINGLE_INSTANCE_MUTEX") -> None:
        self.mutex_name = mutex_name
        self._handle: int | None = None
        self._already_running = False

    def acquire(self) -> bool:
        """Attempt to acquire the single-instance lock. Returns False if another instance holds it."""
        if sys.platform != "win32":
            return True

        kernel32 = ctypes.windll.kernel32
        kernel32.SetLastError(0)
        handle = kernel32.CreateMutexW(None, False, self.mutex_name)
        if not handle:
            return True

        error_already_exists = 183
        last_error = kernel32.GetLastError()
        if last_error == error_already_exists:
            kernel32.CloseHandle(handle)
            self._already_running = True
            return False

        self._handle = handle
        self._already_running = False
        return True

    @property
    def already_running(self) -> bool:
        """Whether another instance was detected during acquire()."""
        return self._already_running

    def release(self) -> None:
        """Release the Windows mutex handle cleanly on shutdown."""
        if sys.platform == "win32" and self._handle is not None:
            ctypes.windll.kernel32.CloseHandle(self._handle)
            self._handle = None
