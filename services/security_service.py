"""Security boundary utilities for ORBIT AI (separate from UI code)."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import logging
import os
import re
import sys
from abc import ABC, abstractmethod

_SENSITIVE_KEY_RE = re.compile(
    r"(?:^|_)(api_?key|password|secret|token|auth_token|access_token|refresh_token|credential|private_key)(?:$|_)"
)

_SECRET_PATTERNS = [
    re.compile(r"(?i)(api[_-]?key|password|secret|token)\s*[:=]\s*([^\s,;'\"]+)"),
    re.compile(r"(?i)(Bearer)\s+([A-Za-z0-9\-._~+/]+=*)"),
    re.compile(r"\b(sk-[A-Za-z0-9_-]{16,})\b"),
    re.compile(r"\b(AIza[0-9A-Za-z_-]{20,})\b"),
    re.compile(r"\b(AQ\.[A-Za-z0-9_-]{20,})\b"),
]

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def is_sensitive_key(key: str) -> bool:
    """Return True if a setting key name indicates sensitive credential material."""
    normalized = key.strip().lower()
    return bool(_SENSITIVE_KEY_RE.search(normalized))


def sanitize_log_message(message: str) -> str:
    """Mask common credential patterns in log strings before writing to disk or console."""
    sanitized = message
    for pattern in _SECRET_PATTERNS:
        if pattern.groups == 2:
            sanitized = pattern.sub(r"\1=[REDACTED]", sanitized)
        else:
            sanitized = pattern.sub("[REDACTED]", sanitized)
    return sanitized


def contains_sensitive_content(text: str) -> bool:
    """Return True if text appears to contain API keys, tokens, or passwords."""
    lowered = text.lower()
    if any(pattern.search(text) for pattern in _SECRET_PATTERNS):
        return True
    sensitive_phrases = ("my password is", "password is", "api key is", "secret key is", "access token")
    return any(phrase in lowered for phrase in sensitive_phrases)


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


class _WinCredential(ctypes.Structure):
    _fields_ = [
        ("Flags", ctypes.wintypes.DWORD),
        ("Type", ctypes.wintypes.DWORD),
        ("TargetName", ctypes.wintypes.LPWSTR),
        ("Comment", ctypes.wintypes.LPWSTR),
        ("LastWritten", ctypes.wintypes.FILETIME),
        ("CredentialBlobSize", ctypes.wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", ctypes.wintypes.DWORD),
        ("AttributeCount", ctypes.wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", ctypes.wintypes.LPWSTR),
        ("UserName", ctypes.wintypes.LPWSTR),
    ]


class WindowsCredentialStore(CredentialStoreInterface):
    """Stores API keys securely in Windows Credential Manager (Generic Credentials)."""

    _CRED_TYPE_GENERIC = 1
    _CRED_PERSIST_LOCAL_MACHINE = 2

    def __init__(self, namespace: str | None = None) -> None:
        self.namespace = namespace or os.environ.get("ORBIT_AI_CREDENTIAL_NAMESPACE", "ORBIT-AI")

    def _target_name(self, reference: str) -> str:
        clean = reference.strip()
        if not clean:
            raise ValueError("Credential reference cannot be empty.")
        return f"{self.namespace}/{clean}"

    def get_secret(self, reference: str) -> str | None:
        if sys.platform != "win32":
            return None
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        advapi32.CredReadW.argtypes = [
            ctypes.wintypes.LPCWSTR,
            ctypes.wintypes.DWORD,
            ctypes.wintypes.DWORD,
            ctypes.POINTER(ctypes.POINTER(_WinCredential)),
        ]
        advapi32.CredReadW.restype = ctypes.wintypes.BOOL
        advapi32.CredFree.argtypes = [ctypes.c_void_p]

        cred_ptr = ctypes.POINTER(_WinCredential)()
        target = self._target_name(reference)
        ok = advapi32.CredReadW(target, self._CRED_TYPE_GENERIC, 0, ctypes.byref(cred_ptr))
        if not ok:
            err_code = ctypes.get_last_error()
            # 1168 == ERROR_NOT_FOUND (normal when key has not been configured yet)
            if err_code not in (0, 1168):
                logging.getLogger("orbit_ai.security").warning(
                    "Windows Credential Manager read failed for '%s' (WinError %d).",
                    reference,
                    err_code,
                )
            return None
        try:
            cred = cred_ptr.contents
            size = int(cred.CredentialBlobSize)
            if size <= 0 or not cred.CredentialBlob:
                return None
            raw = bytes(cred.CredentialBlob[i] for i in range(size))
            return raw.decode("utf-16-le").strip()
        except Exception as exc:
            logging.getLogger("orbit_ai.security").warning(
                "Could not decode credential '%s' from Windows Credential Manager: %s",
                reference,
                exc,
            )
            return None
        finally:
            advapi32.CredFree(cred_ptr)

    def set_secret(self, reference: str, value: str) -> None:
        if sys.platform != "win32":
            raise NotImplementedError("Windows Credential Manager is only available on Windows.")
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Secret value cannot be empty.")

        encoded = cleaned.encode("utf-16-le")
        blob = (ctypes.c_ubyte * len(encoded)).from_buffer_copy(encoded)
        cred = _WinCredential(
            Flags=0,
            Type=self._CRED_TYPE_GENERIC,
            TargetName=self._target_name(reference),
            Comment="ORBIT AI Secure Credential",
            CredentialBlobSize=len(encoded),
            CredentialBlob=blob,
            Persist=self._CRED_PERSIST_LOCAL_MACHINE,
            AttributeCount=0,
            Attributes=None,
            TargetAlias=None,
            UserName="orbit_ai",
        )
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        advapi32.CredWriteW.argtypes = [ctypes.POINTER(_WinCredential), ctypes.wintypes.DWORD]
        advapi32.CredWriteW.restype = ctypes.wintypes.BOOL
        if not advapi32.CredWriteW(ctypes.byref(cred), 0):
            err_code = ctypes.get_last_error()
            raise OSError(
                f"Failed to write credential to Windows Credential Manager (WinError {err_code})."
            )

    def delete_secret(self, reference: str) -> None:
        if sys.platform != "win32":
            return
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        advapi32.CredDeleteW.argtypes = [
            ctypes.wintypes.LPCWSTR,
            ctypes.wintypes.DWORD,
            ctypes.wintypes.DWORD,
        ]
        advapi32.CredDeleteW.restype = ctypes.wintypes.BOOL
        if not advapi32.CredDeleteW(self._target_name(reference), self._CRED_TYPE_GENERIC, 0):
            err_code = ctypes.get_last_error()
            if err_code not in (0, 1168):
                logging.getLogger("orbit_ai.security").warning(
                    "Windows Credential Manager delete failed for '%s' (WinError %d).",
                    reference,
                    err_code,
                )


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


def activate_window_hwnd(hwnd: int) -> bool:
    """Restore (if minimized/hidden) and raise a Windows HWND to the foreground."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        user32 = ctypes.windll.user32
        SW_SHOW = 5
        SW_RESTORE = 9
        user32.ShowWindowAsync(hwnd, SW_RESTORE if user32.IsIconic(hwnd) else SW_SHOW)
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def find_and_activate_orbit_window(title_fragment: str = "ORBIT AI") -> bool:
    """Locate a running ORBIT AI top-level window on Windows and bring it to front."""
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
        found_hwnd = 0
        EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.wintypes.BOOL, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)

        def _enum_cb(hwnd: int, _lparam: int) -> bool:
            nonlocal found_hwnd
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                if title_fragment in buf.value and user32.GetWindow(hwnd, 4) == 0:  # GW_OWNER == 4
                    found_hwnd = int(hwnd)
                    return False
            return True

        user32.EnumWindows(EnumWindowsProc(_enum_cb), 0)
        return activate_window_hwnd(found_hwnd) if found_hwnd else False
    except Exception:
        return False
