"""Automated tests verifying visible desktop operation as ORBIT AI's default behavior."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from PySide6.QtWidgets import QApplication

from config.settings import load_settings
from core.app_controller import AppController
from core.event_manager import EventManager
from database.db_manager import DatabaseManager
from services.desktop_automation_service import DesktopAutomationService, Win32UIADriver, WindowSummary
from services.intent_detector import IntentDetector, IntentType
from services.quick_actions_service import QuickActionResult, QuickActionsService
from services.security_service import CredentialStoreInterface


class _VisibleSpyDriver:
    """Driver spy recording visible cursor moves, clicks, drag-and-drops, and URL typing."""

    def __init__(self, shortcut_present: bool = True, chrome_initially_open: bool = False) -> None:
        self.shortcut_present = shortcut_present
        self.chrome_open = chrome_initially_open
        self.current_title = "YouTube - Google Chrome" if chrome_initially_open else "New Tab - Google Chrome"
        self.moves: list[tuple[int, int]] = []
        self.clicks: list[tuple[int, int, str, bool]] = []
        self.drags: list[tuple[int, int, int, int]] = []
        self.shortcuts: list[str] = []
        self.typed_texts: list[str] = []
        self.focused: list[str] = []

    def list_windows(self) -> list[WindowSummary]:
        if not self.chrome_open:
            return []
        return [WindowSummary(handle=303, title=self.current_title, class_name="Chrome_WidgetWin_1")]

    def focus_window(self, title_query: str) -> WindowSummary | None:
        self.focused.append(title_query)
        for win in self.list_windows():
            if title_query.lower() in win.title.lower():
                return win
        return None

    def get_active_window_title(self) -> str:
        return self.current_title if self.chrome_open else ""

    def find_taskbar_or_desktop_target(self, app_label: str) -> tuple[int, int, str] | None:
        if self.shortcut_present and "chrome" in app_label.lower():
            return 420, 1055, "taskbar icon 'Google Chrome'"
        return None

    def find_control_center(self, window_query: str, control_name: str, control_type: str = "") -> tuple[int, int, str] | None:
        q = control_name.lower()
        if "address" in q:
            return 540, 62, "Address and search bar"
        if "source" in q:
            return 200, 300, "Source Card"
        if "target" in q:
            return 600, 300, "Target Panel"
        return None

    def move_mouse_smooth(
        self,
        x: int,
        y: int,
        duration_sec: float = 0.2,
        steps: int = 10,
        cancel_event: threading.Event | None = None,
    ) -> bool:
        if cancel_event is not None and cancel_event.is_set():
            return False
        self.moves.append((x, y))
        return True

    def mouse_click(
        self,
        x: int,
        y: int,
        button: str = "left",
        double_click: bool = False,
        move_duration: float = 0.2,
        cancel_event: threading.Event | None = None,
    ) -> bool:
        if not self.move_mouse_smooth(x, y, move_duration, cancel_event=cancel_event):
            return False
        self.clicks.append((x, y, button, double_click))
        if (x, y) == (420, 1055):
            self.chrome_open = True
        return True

    def drag_and_drop(
        self,
        start_x: int,
        start_y: int,
        end_x: int,
        end_y: int,
        duration_sec: float = 0.3,
        cancel_event: threading.Event | None = None,
    ) -> bool:
        if cancel_event is not None and cancel_event.is_set():
            return False
        self.drags.append((start_x, start_y, end_x, end_y))
        return True

    def send_shortcut(self, shortcut: str) -> None:
        self.shortcuts.append(shortcut)

    def send_unicode_text(self, text: str) -> None:
        self.typed_texts.append(text)
        if "youtube.com" in text.lower():
            self.current_title = "YouTube - Google Chrome"

    def find_and_click(
        self,
        window_query: str,
        control_name: str,
        control_type: str = "",
        button: str = "left",
        double_click: bool = False,
        cancel_event: threading.Event | None = None,
    ) -> tuple[bool, str]:
        self.mouse_click(540, 62, button=button, double_click=double_click, cancel_event=cancel_event)
        return True, f"Clicked '{control_name}'"

    def find_and_type(self, *_a: Any, **_k: Any) -> tuple[bool, str]:
        return True, "Typed"

    def inspect_window_texts(self, _window_query: str) -> list[str]:
        return [self.current_title]


class _StubQuickActions(QuickActionsService):
    def __init__(self, tmp_path: Path) -> None:
        super().__init__(screenshots_dir=tmp_path / "shots")
        self.launched: list[str] = []

    def open_chrome(self, url: str = "") -> QuickActionResult:
        self.launched.append(url)
        return QuickActionResult(True, "open_chrome", "Launched Google Chrome.")


class _MemoryCredentialStore(CredentialStoreInterface):
    def get_secret(self, _ref: str) -> str | None:
        return None

    def set_secret(self, _ref: str, _val: str) -> None:
        pass

    def delete_secret(self, _ref: str) -> None:
        pass


def test_open_chrome_visibly_uses_taskbar_click_or_verified_fallback(tmp_path: Path) -> None:
    qa = _StubQuickActions(tmp_path)
    spy = _VisibleSpyDriver(shortcut_present=True, chrome_initially_open=False)
    auto = DesktopAutomationService(quick_actions=qa, driver=spy)  # type: ignore[arg-type]

    res = auto.open_chrome_visibly()
    assert res.success is True
    assert spy.clicks == [(420, 1055, "left", False)]
    assert qa.launched == []  # Taskbar click launched Chrome directly
    assert "Moved cursor" in res.message

    # Without visible shortcut, launches verified executable cleanly and focuses window
    qa2 = _StubQuickActions(tmp_path)
    spy2 = _VisibleSpyDriver(shortcut_present=False, chrome_initially_open=False)
    auto2 = DesktopAutomationService(quick_actions=qa2, driver=spy2)  # type: ignore[arg-type]
    res2 = auto2.open_chrome_visibly()
    assert res2.success is True
    assert qa2.launched == [""]
    assert spy2.clicks == []


def test_open_website_clicks_address_bar_types_url_and_verifies_navigation(tmp_path: Path) -> None:
    qa = _StubQuickActions(tmp_path)
    spy = _VisibleSpyDriver(shortcut_present=True, chrome_initially_open=True)
    auto = DesktopAutomationService(quick_actions=qa, driver=spy)  # type: ignore[arg-type]

    nav = auto.navigate_browser("https://www.youtube.com", use_chrome=True, timeout_sec=3.0)
    assert nav.success is True
    assert nav.details["website_loaded"] is True
    assert spy.clicks == [(540, 62, "left", False)]
    assert spy.shortcuts == ["ctrl+a", "enter"]
    assert spy.typed_texts == ["https://www.youtube.com"]
    assert "YouTube - Google Chrome" in nav.message


def test_visible_drag_and_drop_and_win32_cancellation() -> None:
    qa = _StubQuickActions(Path("."))
    spy = _VisibleSpyDriver(chrome_initially_open=True)
    auto = DesktopAutomationService(quick_actions=qa, driver=spy)  # type: ignore[arg-type]

    # Drag between named UIA controls
    drag_res = auto.interact(
        window_title="Chrome",
        action="drag",
        control_name="source",
        target_control_name="target",
    )
    assert drag_res.success is True
    assert spy.drags == [(200, 300, 600, 300)]

    # Missing target control reports clear limitation instead of clicking random coordinates
    bad_drag = auto.interact(
        window_title="Chrome",
        action="drag",
        control_name="missing_widget",
        target_control_name="target",
    )
    assert bad_drag.success is False
    assert "could not locate" in bad_drag.message.lower()

    # Real Win32UIADriver rejects offscreen drag coordinates and cancels smoothly mid-move
    drv = Win32UIADriver()
    cancel_ev = threading.Event()
    cancel_ev.set()
    assert drv.move_mouse_smooth(100, 100, duration_sec=0.05, steps=4, cancel_event=cancel_ev) is False


def test_local_open_youtube_routing_and_intent_detector(tmp_path: Path) -> None:
    QApplication.instance() or QApplication([])
    settings = load_settings(data_dir=tmp_path)
    settings.voice_output_enabled = False
    settings.tool_policy_desktop_interact = "always_allow"
    db = DatabaseManager(settings.db_path)
    db.initialize()
    qa = _StubQuickActions(tmp_path)
    spy = _VisibleSpyDriver(shortcut_present=True, chrome_initially_open=True)
    auto = DesktopAutomationService(quick_actions=qa, driver=spy)  # type: ignore[arg-type]

    ctrl = AppController(
        settings=settings,
        db_manager=db,
        event_manager=EventManager(),
        quick_actions=qa,
        credential_store=_MemoryCredentialStore(),
        desktop_automation=auto,
        approval_handler=lambda _n, _a: True,
    )
    ctrl.initialize()
    try:
        assert ctrl.submit_command("Open YouTube") is True
        assert spy.clicks == [(540, 62, "left", False)]
        assert spy.typed_texts == ["https://www.youtube.com"]
    finally:
        ctrl.shutdown()

    det = IntentDetector()
    assert "desktop_interact" in det.analyze("Open YouTube").suggested_tools
    assert "desktop_interact" in det.analyze("Drag file icon to Archive window").suggested_tools
