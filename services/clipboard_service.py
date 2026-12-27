"""Thread-safe Windows clipboard service for ORBIT AI."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import logging
import sys
import threading
import time
from typing import Any, Callable, Optional, Protocol

logger = logging.getLogger("orbit_ai.clipboard")

_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002
_GMEM_ZEROINIT = 0x0040


class ClipboardBackendProtocol(Protocol):
    """Protocol for pluggable clipboard read/write backends (Win32, Qt, or test doubles)."""

    def get_text(self) -> tuple[bool, str, str]:
        """Return ``(ok, text, error_message)``."""

    def set_text(self, text: str) -> tuple[bool, str]:
        """Return ``(ok, error_message)``."""


@dataclass(slots=True)
class ClipboardSnapshot:
    """Saved clipboard state that can be restored after temporary clipboard operations."""

    text: Optional[str] = None
    had_text: bool = False
    captured_at: float = field(default_factory=time.monotonic)
    available: bool = False


@dataclass(slots=True)
class ClipboardResult:
    """Structured result distinguishing shortcut execution, clipboard update, and verification."""

    success: bool
    shortcut_executed: bool = False
    clipboard_updated: bool = False
    verified: bool = False
    text: str = ""
    previous_text: str = ""
    stage: str = "completed"
    message: str = ""
    details: dict[str, Any] = field(default_factory=dict)


class Win32ClipboardBackend:
    """Win32 OpenClipboard / CF_UNICODETEXT backend with retry backoff for busy clipboard locks."""

    def __init__(self, retries: int = 8, retry_delay_s: float = 0.02) -> None:
        self._retries = max(1, int(retries))
        self._retry_delay_s = max(0.005, float(retry_delay_s))

    def _open_clipboard(self, user32: Any) -> bool:
        for attempt in range(self._retries):
            if user32.OpenClipboard(None):
                return True
            time.sleep(self._retry_delay_s * (1.0 + 0.5 * attempt))
        return False

    def get_text(self) -> tuple[bool, str, str]:
        if sys.platform != "win32":
            return False, "", "Win32 clipboard backend is only supported on Windows."

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = wintypes.BOOL
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = wintypes.BOOL
        user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
        user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
        user32.GetClipboardData.argtypes = [wintypes.UINT]
        user32.GetClipboardData.restype = wintypes.HANDLE

        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalUnlock.restype = wintypes.BOOL

        if not self._open_clipboard(user32):
            return False, "", "Could not open Windows clipboard (locked by another process)."

        try:
            if not user32.IsClipboardFormatAvailable(_CF_UNICODETEXT):
                return True, "", ""
            handle = user32.GetClipboardData(_CF_UNICODETEXT)
            if not handle:
                return True, "", ""
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                return False, "", "Failed to lock Windows clipboard memory."
            try:
                text = ctypes.wstring_at(ptr)
                return True, text, ""
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()

    def set_text(self, text: str) -> tuple[bool, str]:
        if sys.platform != "win32":
            return False, "Win32 clipboard backend is only supported on Windows."

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = wintypes.BOOL
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = wintypes.BOOL
        user32.EmptyClipboard.argtypes = []
        user32.EmptyClipboard.restype = wintypes.BOOL
        user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        user32.SetClipboardData.restype = wintypes.HANDLE

        kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalUnlock.restype = wintypes.BOOL
        kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalFree.restype = wintypes.HGLOBAL

        value = "" if text is None else str(text)
        encoded = (value + "\0").encode("utf-16-le")

        if not self._open_clipboard(user32):
            return False, "Could not open Windows clipboard for writing (locked by another process)."

        h_mem = None
        try:
            if not user32.EmptyClipboard():
                return False, "Failed to empty Windows clipboard before writing."
            h_mem = kernel32.GlobalAlloc(_GMEM_MOVEABLE | _GMEM_ZEROINIT, len(encoded))
            if not h_mem:
                return False, "GlobalAlloc failed while writing to Windows clipboard."
            ptr = kernel32.GlobalLock(h_mem)
            if not ptr:
                kernel32.GlobalFree(h_mem)
                h_mem = None
                return False, "GlobalLock failed while writing to Windows clipboard."
            try:
                ctypes.memmove(ptr, encoded, len(encoded))
            finally:
                kernel32.GlobalUnlock(h_mem)

            result = user32.SetClipboardData(_CF_UNICODETEXT, h_mem)
            if not result:
                kernel32.GlobalFree(h_mem)
                h_mem = None
                return False, "SetClipboardData failed while writing Unicode text."
            # Windows owns h_mem after SetClipboardData succeeds.
            h_mem = None
            return True, ""
        finally:
            user32.CloseClipboard()


class QtClipboardBackend:
    """Fallback clipboard backend using PySide6 QClipboard when running inside a Qt thread."""

    def get_text(self) -> tuple[bool, str, str]:
        try:
            from PySide6.QtCore import QThread
            from PySide6.QtWidgets import QApplication

            app = QApplication.instance()
            if app is None:
                return False, "", "No active QApplication instance for Qt clipboard fallback."
            if threading.current_thread() is not threading.main_thread() and QThread.currentThread() != app.thread():
                return False, "", "Qt clipboard fallback can only run on the Qt main thread."
            cb = app.clipboard()
            if cb is None:
                return False, "", "QApplication.clipboard() returned None."
            return True, cb.text() or "", ""
        except Exception as exc:
            return False, "", str(exc)

    def set_text(self, text: str) -> tuple[bool, str]:
        try:
            from PySide6.QtCore import QThread
            from PySide6.QtWidgets import QApplication

            app = QApplication.instance()
            if app is None:
                return False, "No active QApplication instance for Qt clipboard fallback."
            if threading.current_thread() is not threading.main_thread() and QThread.currentThread() != app.thread():
                return False, "Qt clipboard fallback can only run on the Qt main thread."
            cb = app.clipboard()
            if cb is None:
                return False, "QApplication.clipboard() returned None."
            cb.setText("" if text is None else str(text))
            return True, ""
        except Exception as exc:
            return False, str(exc)


class WindowsClipboardService:
    """Dependable, thread-safe Windows clipboard service with snapshot preservation and verification."""

    def __init__(
        self,
        backend: Optional[ClipboardBackendProtocol] = None,
        fallback_backend: Optional[ClipboardBackendProtocol] = None,
    ) -> None:
        self._lock = threading.RLock()
        self._backend: ClipboardBackendProtocol = backend or Win32ClipboardBackend()
        self._fallback_backend: Optional[ClipboardBackendProtocol] = (
            fallback_backend if backend is None else None
        )
        if fallback_backend is not None:
            self._fallback_backend = fallback_backend
        elif backend is None:
            self._fallback_backend = QtClipboardBackend()

    def get_clipboard_text(self) -> ClipboardResult:
        """Read Unicode text currently on the Windows clipboard without logging raw content."""
        with self._lock:
            ok, text, err = self._backend.get_text()
            if not ok and self._fallback_backend is not None:
                fb_ok, fb_text, fb_err = self._fallback_backend.get_text()
                if fb_ok:
                    ok, text, err = True, fb_text, ""
                elif fb_err:
                    err = f"{err} | fallback: {fb_err}"

            if not ok:
                logger.warning("Clipboard read failed at stage clipboard_access: %s", err)
                return ClipboardResult(
                    success=False,
                    stage="clipboard_access",
                    message=err or "Failed to read Windows clipboard.",
                )

            logger.info("Clipboard read succeeded (length=%d chars).", len(text))
            return ClipboardResult(
                success=True,
                clipboard_updated=False,
                verified=True,
                text=text,
                stage="completed",
                message=f"Read {len(text)} character(s) from the clipboard.",
            )

    def set_clipboard_text(self, text: str, verify: bool = True) -> ClipboardResult:
        """Write Unicode text to the clipboard and optionally read back to confirm."""
        target = "" if text is None else str(text)
        with self._lock:
            ok, err = self._backend.set_text(target)
            if not ok and self._fallback_backend is not None:
                fb_ok, fb_err = self._fallback_backend.set_text(target)
                if fb_ok:
                    ok, err = True, ""
                elif fb_err:
                    err = f"{err} | fallback: {fb_err}"

            if not ok:
                logger.warning("Clipboard write failed at stage clipboard_access: %s", err)
                return ClipboardResult(
                    success=False,
                    stage="clipboard_access",
                    message=err or "Failed to write text to the Windows clipboard.",
                )

            verified = True
            if verify:
                read_ok, read_back, read_err = self._read_raw()
                verified = bool(read_ok and read_back == target)
                if not verified:
                    logger.warning(
                        "Clipboard write verification mismatch (expected_len=%d, actual_ok=%s, err=%s).",
                        len(target),
                        read_ok,
                        read_err,
                    )
                    return ClipboardResult(
                        success=False,
                        clipboard_updated=False,
                        verified=False,
                        text=read_back if read_ok else "",
                        stage="result_verification",
                        message="Clipboard write did not match expected text on readback.",
                    )

            logger.info("Clipboard write succeeded (length=%d chars, verified=%s).", len(target), verified)
            return ClipboardResult(
                success=True,
                clipboard_updated=True,
                verified=verified,
                text=target,
                stage="completed",
                message=f"Set clipboard text ({len(target)} character(s)).",
            )

    def _read_raw(self) -> tuple[bool, str, str]:
        ok, text, err = self._backend.get_text()
        if not ok and self._fallback_backend is not None:
            fb_ok, fb_text, fb_err = self._fallback_backend.get_text()
            if fb_ok:
                return True, fb_text, ""
            return False, "", f"{err} | fallback: {fb_err}"
        return ok, text, err

    def save_clipboard_snapshot(self) -> ClipboardSnapshot:
        """Capture current clipboard text so temporary operations can restore it safely."""
        with self._lock:
            ok, text, _ = self._read_raw()
            if not ok:
                return ClipboardSnapshot(text=None, had_text=False, available=False)
            return ClipboardSnapshot(text=text, had_text=bool(text), available=True)

    def restore_clipboard_snapshot(self, snapshot: Optional[ClipboardSnapshot]) -> bool:
        """Restore a previously captured clipboard snapshot."""
        if snapshot is None or not snapshot.available or snapshot.text is None:
            return False
        res = self.set_clipboard_text(snapshot.text, verify=False)
        return res.success

    def verify_clipboard_content(
        self,
        expected_text: Optional[str] = None,
        *,
        contains: Optional[str] = None,
    ) -> ClipboardResult:
        """Check whether clipboard currently contains expected text or substring."""
        read_res = self.get_clipboard_text()
        if not read_res.success:
            return ClipboardResult(
                success=False,
                verified=False,
                stage="clipboard_access",
                message=read_res.message,
            )

        actual = read_res.text
        if expected_text is not None:
            matched = actual == expected_text
        elif contains is not None:
            matched = contains in actual
        else:
            matched = bool(actual)

        return ClipboardResult(
            success=matched,
            clipboard_updated=bool(actual),
            verified=matched,
            text=actual,
            stage="completed" if matched else "result_verification",
            message=(
                f"Clipboard content verified ({len(actual)} character(s))."
                if matched
                else "Clipboard content did not match the expected value."
            ),
        )

    def copy_selected_text(
        self,
        send_copy_shortcut: Callable[[], bool],
        *,
        timeout_s: float = 0.8,
        poll_interval_s: float = 0.04,
        preserve_on_failure: bool = True,
        sentinel_prefix: str = "",
    ) -> ClipboardResult:
        """Execute Ctrl+C via ``send_copy_shortcut`` and verify whether clipboard text updated.

        Distinguishes shortcut dispatch from actual clipboard update, and restores the prior
        clipboard content if copy fails when ``preserve_on_failure`` is True.
        """
        with self._lock:
            snapshot = self.save_clipboard_snapshot()
            previous_text = snapshot.text or ""

            # Seed an unmistakable temporary sentinel if possible so copying identical text
            # still registers as an explicit clipboard update from the target application.
            marker = f"__ORBIT_COPY_PROBE_{int(time.monotonic() * 1000)}__" if not sentinel_prefix else sentinel_prefix
            marker_set = self.set_clipboard_text(marker, verify=False).success

            shortcut_ok = False
            try:
                shortcut_ok = bool(send_copy_shortcut())
            except Exception as exc:
                logger.warning("Copy shortcut execution raised error: %s", exc)
                if preserve_on_failure:
                    self.restore_clipboard_snapshot(snapshot)
                return ClipboardResult(
                    success=False,
                    shortcut_executed=False,
                    clipboard_updated=False,
                    verified=False,
                    previous_text=previous_text,
                    stage="copy_shortcut",
                    message=f"Ctrl+C failed: {exc}",
                )

            if not shortcut_ok:
                if preserve_on_failure:
                    self.restore_clipboard_snapshot(snapshot)
                return ClipboardResult(
                    success=False,
                    shortcut_executed=False,
                    clipboard_updated=False,
                    verified=False,
                    previous_text=previous_text,
                    stage="copy_shortcut",
                    message="Ctrl+C shortcut did not execute against an active window.",
                )

            deadline = time.monotonic() + max(0.1, float(timeout_s))
            copied_text = ""
            updated = False
            while time.monotonic() <= deadline:
                ok, current, _ = self._read_raw()
                if ok:
                    if marker_set and current != marker:
                        copied_text = current
                        updated = True
                        break
                    if not marker_set and current != previous_text and current:
                        copied_text = current
                        updated = True
                        break
                time.sleep(max(0.015, float(poll_interval_s)))

            if not updated:
                if preserve_on_failure:
                    self.restore_clipboard_snapshot(snapshot)
                return ClipboardResult(
                    success=False,
                    shortcut_executed=True,
                    clipboard_updated=False,
                    verified=False,
                    previous_text=previous_text,
                    stage="clipboard_access",
                    message=(
                        "Ctrl+C was sent, but the clipboard did not receive any new text "
                        "(nothing may be selected or the target window rejected copy)."
                    ),
                )

            if not copied_text:
                if preserve_on_failure:
                    self.restore_clipboard_snapshot(snapshot)
                return ClipboardResult(
                    success=False,
                    shortcut_executed=True,
                    clipboard_updated=True,
                    verified=False,
                    previous_text=previous_text,
                    stage="result_verification",
                    message="Ctrl+C updated the clipboard, but the copied text is empty.",
                )

            logger.info("Copied %d character(s) via Ctrl+C.", len(copied_text))
            return ClipboardResult(
                success=True,
                shortcut_executed=True,
                clipboard_updated=True,
                verified=True,
                text=copied_text,
                previous_text=previous_text,
                stage="completed",
                message=f"Copied {len(copied_text)} character(s) to the clipboard.",
            )

    def copy_element_text(
        self,
        focus_element_fn: Callable[[], bool],
        select_all_fn: Callable[[], bool],
        send_copy_shortcut: Callable[[], bool],
        *,
        readback_fn: Optional[Callable[[], str]] = None,
    ) -> ClipboardResult:
        """Focus a specific UI element, select its content, and copy it safely."""
        if not focus_element_fn():
            return ClipboardResult(
                success=False,
                stage="element_discovery",
                message="Could not locate or focus the target UI element for copying.",
            )
        if not select_all_fn():
            # Even if Ctrl+A returned false, try reading directly or attempting copy
            if readback_fn is not None:
                direct = (readback_fn() or "").strip()
                if direct:
                    set_res = self.set_clipboard_text(direct, verify=True)
                    return ClipboardResult(
                        success=set_res.success,
                        shortcut_executed=False,
                        clipboard_updated=set_res.success,
                        verified=set_res.verified,
                        text=direct if set_res.success else "",
                        stage="completed" if set_res.success else "clipboard_access",
                        message="Copied element text directly via UI Automation."
                        if set_res.success
                        else set_res.message,
                    )
            return ClipboardResult(
                success=False,
                stage="focus_detection",
                message="Focused the target element, but could not select its text.",
            )

        copy_res = self.copy_selected_text(send_copy_shortcut)
        if copy_res.success:
            return copy_res

        if readback_fn is not None:
            direct = readback_fn() or ""
            if direct:
                set_res = self.set_clipboard_text(direct, verify=True)
                if set_res.success:
                    return ClipboardResult(
                        success=True,
                        shortcut_executed=copy_res.shortcut_executed,
                        clipboard_updated=True,
                        verified=True,
                        text=direct,
                        previous_text=copy_res.previous_text,
                        stage="completed",
                        message=f"Copied {len(direct)} character(s) from UI element via UIA readback.",
                    )
        return copy_res

    def paste_clipboard_text(
        self,
        send_paste_shortcut: Callable[[], bool],
        *,
        text: Optional[str] = None,
        restore_clipboard: bool = True,
        readback_fn: Optional[Callable[[], str]] = None,
        post_paste_delay_s: float = 0.14,
    ) -> ClipboardResult:
        """Set optional ``text`` on clipboard, execute Ctrl+V, verify readback, and optionally restore snapshot."""
        with self._lock:
            snapshot = self.save_clipboard_snapshot()
            expected = text
            if text is not None:
                set_res = self.set_clipboard_text(text, verify=True)
                if not set_res.success:
                    if restore_clipboard:
                        self.restore_clipboard_snapshot(snapshot)
                    return ClipboardResult(
                        success=False,
                        stage="clipboard_access",
                        message=set_res.message,
                    )
            else:
                cur_res = self.get_clipboard_text()
                if not cur_res.success:
                    return ClipboardResult(
                        success=False,
                        stage="clipboard_access",
                        message=cur_res.message,
                    )
                expected = cur_res.text
                if not expected:
                    return ClipboardResult(
                        success=False,
                        stage="clipboard_access",
                        message="Clipboard is empty; nothing to paste.",
                    )

            before_target = ""
            if readback_fn is not None:
                try:
                    before_target = readback_fn() or ""
                except Exception:
                    before_target = ""

            shortcut_ok = False
            try:
                shortcut_ok = bool(send_paste_shortcut())
            except Exception as exc:
                logger.warning("Paste shortcut execution raised error: %s", exc)
                if restore_clipboard and text is not None:
                    self.restore_clipboard_snapshot(snapshot)
                return ClipboardResult(
                    success=False,
                    shortcut_executed=False,
                    clipboard_updated=(text is not None),
                    verified=False,
                    text=expected or "",
                    stage="paste_operation",
                    message=f"Ctrl+V failed: {exc}",
                )

            if not shortcut_ok:
                if restore_clipboard and text is not None:
                    self.restore_clipboard_snapshot(snapshot)
                return ClipboardResult(
                    success=False,
                    shortcut_executed=False,
                    clipboard_updated=(text is not None),
                    verified=False,
                    text=expected or "",
                    stage="paste_operation",
                    message="Ctrl+V did not execute against the focused target window.",
                )

            time.sleep(max(0.05, float(post_paste_delay_s)))

            verified = False
            after_target = ""
            verification_note = "Paste shortcut executed."
            if readback_fn is not None and expected:
                try:
                    after_target = readback_fn() or ""
                except Exception:
                    after_target = ""
                snippet = expected[:40].strip()
                if after_target and (
                    expected in after_target
                    or (snippet and snippet in after_target)
                    or after_target != before_target
                ):
                    verified = True
                    verification_note = "Paste executed and verified via target control readback."
                else:
                    verification_note = (
                        "Ctrl+V was executed, but target readback could not confirm the pasted text."
                    )

            if restore_clipboard and text is not None:
                self.restore_clipboard_snapshot(snapshot)

            return ClipboardResult(
                success=shortcut_ok and (verified or readback_fn is None),
                shortcut_executed=shortcut_ok,
                clipboard_updated=(text is not None),
                verified=verified,
                text=expected or "",
                previous_text=snapshot.text or "",
                stage="completed" if (verified or readback_fn is None) else "result_verification",
                message=verification_note,
                details={
                    "readback_available": readback_fn is not None,
                    "readback_matched": verified,
                    "readback_length": len(after_target),
                },
            )
