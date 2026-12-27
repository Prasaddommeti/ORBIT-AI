"""Safe Windows manual-control priority detector for real-time desktop agent takeover.

Uses lightweight polling of GetCursorPos + GetAsyncKeyState paired with a programmatic-input
suppression window notified by ORBIT's own Win32UIADriver — avoiding fragile global low-level
hooks (WH_MOUSE_LL / WH_KEYBOARD_LL) that could stall the OS cursor while guaranteeing immediate
yield whenever the user moves the mouse or presses a key.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import math
import sys
import threading
import time
from typing import Callable

from services.logging_service import get_logger

# Virtual keys monitored for genuine user takeover (Escape, mouse clicks, Enter, Space, Tab, arrows, alphanumerics)
_MONITORED_VKS: tuple[int, ...] = (
    0x01,  # VK_LBUTTON
    0x02,  # VK_RBUTTON
    0x04,  # VK_MBUTTON
    0x08,  # VK_BACK
    0x09,  # VK_TAB
    0x0D,  # VK_RETURN
    0x1B,  # VK_ESCAPE
    0x20,  # VK_SPACE
    0x25, 0x26, 0x27, 0x28,  # Arrow keys
    *range(0x30, 0x3A),  # 0-9
    *range(0x41, 0x5B),  # A-Z
)


def _default_cursor_getter() -> tuple[int, int]:
    if sys.platform != "win32":
        return (0, 0)
    try:
        pt = ctypes.wintypes.POINT()
        if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
            return (int(pt.x), int(pt.y))
    except Exception:
        pass
    return (0, 0)


def _default_key_down_getter() -> int:
    """Return the first currently pressed monitored virtual key code, or 0 if none."""
    if sys.platform != "win32":
        return 0
    try:
        user32 = ctypes.windll.user32
        for vk in _MONITORED_VKS:
            if user32.GetAsyncKeyState(vk) & 0x8000:
                return vk
    except Exception:
        pass
    return 0


class UserInputMonitor:
    """Monitors hardware mouse/keyboard activity so user input immediately preempts automation."""

    def __init__(
        self,
        *,
        on_takeover: Callable[[str], None] | None = None,
        mouse_threshold_px: int = 20,
        poll_interval_ms: int = 50,
        cursor_getter: Callable[[], tuple[int, int]] | None = None,
        key_down_getter: Callable[[], int] | None = None,
    ) -> None:
        self._on_takeover = on_takeover
        self._mouse_threshold_px = max(6, int(mouse_threshold_px))
        self._poll_interval_s = max(0.02, int(poll_interval_ms) / 1000.0)
        self._cursor_getter = cursor_getter or _default_cursor_getter
        self._key_down_getter = key_down_getter or _default_key_down_getter
        self._logger = get_logger("user_input_monitor")

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._armed = False
        self._suppress_until_mono = 0.0
        self._baseline_cursor: tuple[int, int] = (0, 0)
        self._takeover_count = 0

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def is_armed(self) -> bool:
        with self._lock:
            return self._armed

    @property
    def takeover_count(self) -> int:
        with self._lock:
            return self._takeover_count

    def set_callback(self, callback: Callable[[str], None] | None) -> None:
        with self._lock:
            self._on_takeover = callback

    def mark_programmatic_input(self, duration_ms: float = 320.0) -> None:
        """Suppress takeover detection briefly while ORBIT injects its own Win32 mouse/keyboard input."""
        now = time.monotonic()
        with self._lock:
            self._suppress_until_mono = max(self._suppress_until_mono, now + max(0.05, duration_ms / 1000.0))
            self._baseline_cursor = self._cursor_getter()

    def arm(self) -> None:
        """Begin watching for real user mouse/keyboard takeover."""
        with self._lock:
            self._baseline_cursor = self._cursor_getter()
            self._armed = True
        if not self.is_running:
            self.start()

    def disarm(self) -> None:
        """Stop triggering takeover callbacks while keeping monitor ready."""
        with self._lock:
            self._armed = False

    def start(self) -> None:
        if self.is_running:
            return
        self._stop_event.clear()
        thr = threading.Thread(target=self._poll_loop, name="orbit-user-input-monitor", daemon=True)
        self._thread = thr
        thr.start()

    def stop(self, timeout_sec: float = 1.0) -> None:
        self.disarm()
        self._stop_event.set()
        thr = self._thread
        if thr is not None and thr.is_alive() and thr is not threading.current_thread():
            thr.join(timeout=timeout_sec)
        self._thread = None

    def check_once(self) -> str | None:
        """Evaluate a single polling snapshot; returns takeover reason string if user intervened."""
        now = time.monotonic()
        with self._lock:
            if not self._armed:
                return None
            cur = self._cursor_getter()
            if now < self._suppress_until_mono:
                self._baseline_cursor = cur
                return None
            bx, by = self._baseline_cursor
            cx, cy = cur

        pressed_vk = self._key_down_getter()
        if pressed_vk:
            reason = "User pressed Escape key." if pressed_vk == 0x1B else (
                "User clicked mouse button." if pressed_vk in (0x01, 0x02, 0x04) else "User keyboard input detected."
            )
            self._trigger_takeover(reason, cur)
            return reason

        dist = math.hypot(cx - bx, cy - by)
        if dist >= self._mouse_threshold_px:
            reason = f"User moved mouse ({int(dist)} px)."
            self._trigger_takeover(reason, cur)
            return reason

        return None

    def _trigger_takeover(self, reason: str, cursor: tuple[int, int]) -> None:
        with self._lock:
            if not self._armed:
                return
            self._armed = False
            self._baseline_cursor = cursor
            self._takeover_count += 1
            cb = self._on_takeover
        self._logger.info("Manual control priority triggered: %s", reason)
        if cb is not None:
            try:
                cb(reason)
            except Exception as exc:
                self._logger.warning("User takeover callback failed: %s", exc)

    def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            self.check_once()
            self._stop_event.wait(timeout=self._poll_interval_s)
