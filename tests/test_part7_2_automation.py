"""Automated verification tests for ORBIT AI Part 7.2: Keyboard, Clipboard, App Control & UI Automation."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from core.app_controller import AppController
from core.event_manager import EventManager
from database.db_manager import DatabaseManager
from services.clipboard_service import WindowsClipboardService
from services.desktop_automation_service import (
    ALLOWED_SHORTCUTS,
    ActiveWindowInfo,
    DesktopAutomationService,
    UIElementInfo,
    Win32UIADriver,
    WindowSummary,
    normalize_shortcut,
)
from services.permission_service import ToolPermissionPolicy
from services.quick_actions_service import QuickActionsService
from services.tool_registry import ToolRegistry
from services.windows_control_service import AppEntry, expand_app_process_hints


class _MemoryClipboardBackend:
    """Thread-safe in-memory clipboard double simulating Windows CF_UNICODETEXT."""

    def __init__(self, initial: str = "", fail_read: bool = False, fail_write: bool = False) -> None:
        self.text = initial
        self.fail_read = fail_read
        self.fail_write = fail_write

    def get_text(self) -> tuple[bool, str, str]:
        if self.fail_read:
            return False, "", "Simulated locked clipboard read error."
        return True, self.text, ""

    def set_text(self, text: str) -> tuple[bool, str]:
        if self.fail_write:
            return False, "Simulated locked clipboard write error."
        self.text = text
        return True, ""


class _FakeRichDesktopDriver:
    """Rich testable desktop driver modeling Antigravity, Chrome, focus, UIA elements, and scroll state."""

    def __init__(self, clipboard_backend: _MemoryClipboardBackend) -> None:
        self._cb = clipboard_backend
        self.windows: list[WindowSummary] = [
            WindowSummary(
                handle=101,
                title="ORBIT-AI - Antigravity",
                class_name="Chrome_WidgetWin_1",
                pid=23252,
                process_name="Antigravity.exe",
            ),
            WindowSummary(
                handle=202,
                title="Part 7.2 Test Page - Google Chrome",
                class_name="Chrome_WidgetWin_1",
                pid=21096,
                process_name="chrome.exe",
            ),
        ]
        self.active_handle: int = 202
        self.focused_el: UIElementInfo = UIElementInfo(
            name="Prompt Input",
            automation_id="prompt-box",
            control_type="EditControl",
            bounding_rect=(120, 200, 620, 260),
            enabled=True,
            visible=True,
            focused=True,
            patterns=("ValuePattern", "TextPattern"),
            parent_name="Main Composer",
            child_count=0,
            is_editable=True,
        )
        self.field_values: dict[tuple[int, str], str] = {
            (101, "Prompt Input"): "",
            (101, ""): "",
            (202, "Search Box"): "initial query",
            (202, ""): "initial query",
        }
        self.selected_texts: dict[int, str] = {
            101: "def hello_orbit():\n    return 'verified'",
            202: "Selected webpage paragraph text",
        }
        self.scroll_percents: dict[tuple[int, str], float] = {
            (202, ""): 0.0,
            (202, "Chat History"): 20.0,
        }
        self.shortcuts_sent: list[str] = []
        self.typed_texts: list[str] = []
        self.clicks: list[tuple[str, str]] = []
        self.clipboard_behavior: str = "normal"  # 'normal', 'reject_copy', 'empty_copy'

    def list_windows(self) -> list[WindowSummary]:
        return list(self.windows)

    def _find_win(self, query: str) -> WindowSummary | None:
        q = query.strip().lower()
        if not q:
            return next((w for w in self.windows if w.handle == self.active_handle), None)
        hints = expand_app_process_hints(q)
        for win in self.windows:
            if q in win.title.lower() or win.process_name.lower() in hints:
                return win
        return None

    def focus_window(self, title_query: str) -> WindowSummary | None:
        win = self._find_win(title_query)
        if win is not None:
            self.active_handle = win.handle
        return win

    def verify_foreground(self, query_or_handle: str | int) -> bool:
        if isinstance(query_or_handle, int):
            return self.active_handle == query_or_handle
        win = self._find_win(query_or_handle)
        return bool(win and win.handle == self.active_handle)

    def get_active_window_title(self) -> str:
        win = next((w for w in self.windows if w.handle == self.active_handle), None)
        return win.title if win else ""

    def inspect_active_window(self) -> ActiveWindowInfo:
        win = next((w for w in self.windows if w.handle == self.active_handle), None)
        if win is None:
            return ActiveWindowInfo(is_foreground=False)
        return ActiveWindowInfo(
            title=win.title,
            process_name=win.process_name,
            pid=win.pid,
            handle=win.handle,
            class_name=win.class_name,
            is_foreground=True,
            is_visible=True,
            is_minimized=win.is_minimized,
            is_maximized=win.is_maximized,
            focused_element=self.focused_el,
        )

    def get_focused_element(self) -> UIElementInfo | None:
        return self.focused_el

    def enumerate_ui_elements(
        self,
        window_query: str = "",
        *,
        control_type: str = "",
        name_filter: str = "",
        include_offscreen: bool = False,
        offset: int = 0,
        limit: int = 60,
    ) -> dict[str, Any]:
        win = self._find_win(window_query)
        if win is None:
            return {"success": False, "elements": [], "total": 0, "message": "Window not found."}
        base = [
            UIElementInfo(name="Search Box", automation_id="search", control_type="EditControl", is_editable=True, patterns=("ValuePattern",)),
            UIElementInfo(name="Submit Button", automation_id="submit-btn", control_type="ButtonControl", is_editable=False, patterns=("InvokePattern",)),
            UIElementInfo(name="Prompt Input", automation_id="prompt-box", control_type="EditControl", is_editable=True, patterns=("ValuePattern", "TextPattern")),
            UIElementInfo(name="Chat History", automation_id="history-pane", control_type="PaneControl", is_editable=False, patterns=("ScrollPattern",)),
        ]
        filtered = [
            el
            for el in base
            if (not control_type or control_type.lower() in el.control_type.lower())
            and (not name_filter or name_filter.lower() in f"{el.name} {el.automation_id}".lower())
        ]
        sliced = filtered[offset : offset + limit]
        return {
            "success": True,
            "window_title": win.title,
            "process_name": win.process_name,
            "total": len(filtered),
            "offset": offset,
            "limit": len(sliced),
            "has_more": offset + limit < len(filtered),
            "elements": [el.to_dict() for el in sliced],
            "message": f"Inspected {len(sliced)} of {len(filtered)} UI elements in '{win.title}'.",
        }

    def find_element(self, window_query: str = "", *, name: str = "", automation_id: str = "", control_type: str = "") -> UIElementInfo | None:
        res = self.enumerate_ui_elements(window_query, control_type=control_type, name_filter=name or automation_id)
        items = res.get("elements", [])
        if not items:
            return None
        d = items[0]
        return UIElementInfo(
            name=d["name"],
            automation_id=d["automation_id"],
            control_type=d["control_type"],
            patterns=tuple(d["patterns"]),
            is_editable=d["is_editable"],
        )

    def send_unicode_text(self, text: str) -> None:
        self.typed_texts.append(text)
        self.field_values[(self.active_handle, "")] = self.field_values.get((self.active_handle, ""), "") + text

    def send_shortcut(self, shortcut: str, **_kwargs: Any) -> None:
        norm = normalize_shortcut(shortcut)
        self.shortcuts_sent.append(norm)
        if norm == "ctrl+c":
            if self.clipboard_behavior == "reject_copy":
                return
            if self.clipboard_behavior == "empty_copy":
                self._cb.text = ""
                return
            self._cb.text = self.selected_texts.get(self.active_handle, "")
        elif norm == "ctrl+v":
            cur = self.field_values.get((self.active_handle, ""), "")
            self.field_values[(self.active_handle, "")] = (cur + self._cb.text) if cur else self._cb.text
        elif norm == "ctrl+a":
            self.selected_texts[self.active_handle] = self.field_values.get((self.active_handle, ""), "")

    def find_and_click(self, window_query: str, control_name: str, control_type: str = "", **_kwargs: Any) -> tuple[bool, str]:
        win = self._find_win(window_query)
        if win is None:
            return False, "Window not found."
        self.clicks.append((win.title, control_name))
        return True, f"Clicked '{control_name}' in '{win.title}'."

    def find_and_type_detailed(
        self,
        window_query: str,
        text: str,
        control_name: str = "",
        control_type: str = "",
        replace_existing: bool = False,
        press_enter: bool = False,
    ) -> dict[str, Any]:
        win = self.focus_window(window_query)
        if win is None:
            return {"success": False, "failure_stage": "focus_detection", "message": f"Window '{window_query}' not found."}
        key = (win.handle, control_name)
        if replace_existing:
            self.field_values[key] = text
            self.field_values[(win.handle, "")] = text
        else:
            prev = self.field_values.get(key, "")
            self.field_values[key] = prev + text
            self.field_values[(win.handle, "")] = prev + text
        return {
            "success": True,
            "strategy": "clipboard_paste" if ("\n" in text or len(text) > 120 or win.process_name == "Antigravity.exe") else "keyboard_unicode",
            "browser_opened": True,
            "website_loaded": True,
            "login_required": False,
            "input_located": True,
            "text_entered": True,
            "text_verified": True,
            "sent": press_enter,
            "control": control_name or "Prompt Input",
            "window_title": win.title,
            "readback_preview": self.field_values[key][:160],
            "message": f"Entered and verified text in '{win.title}'.",
        }

    def find_and_type(self, window_query: str, text: str, control_name: str = "", control_type: str = "", replace_existing: bool = False, press_enter: bool = False) -> tuple[bool, str]:
        d = self.find_and_type_detailed(window_query, text, control_name, control_type, replace_existing, press_enter)
        return bool(d["success"]), str(d["message"])

    def read_control_value(self, window_query: str, control_name: str = "") -> str | None:
        win = self._find_win(window_query)
        if win is None:
            return None
        return self.field_values.get((win.handle, control_name), self.field_values.get((win.handle, ""), ""))

    def inspect_window_texts(self, window_query: str) -> list[str]:
        val = self.read_control_value(window_query)
        return [val] if val else ["ORBIT Desktop"]

    def scroll_element(self, window_query: str = "", direction: str = "down", amount: int = 3, container_name: str = "") -> tuple[bool, str, dict[str, Any]]:
        win = self._find_win(window_query)
        if win is None:
            return False, "Window not found.", {"verified": False}
        key = (win.handle, container_name)
        before = self.scroll_percents.get(key, 0.0)
        if direction == "top":
            after = 0.0
        elif direction == "bottom":
            after = 100.0
        elif direction in {"down", "page_down"}:
            after = min(100.0, before + 25.0 * amount)
        else:
            after = max(0.0, before - 25.0 * amount)
        self.scroll_percents[key] = after
        return (
            True,
            f"Scrolled {direction} in '{win.title}'.",
            {"window_title": win.title, "container": container_name, "before_percent": before, "after_percent": after, "verified": after != before},
        )


class _StubAppLauncher:
    """Testable launcher avoiding spawning real OS GUI binaries during unit tests."""

    def __init__(self, installed: dict[str, AppEntry] | None = None) -> None:
        self.installed = installed or {
            "antigravity": AppEntry("Antigravity", r"C:\Users\demo\Start Menu\Antigravity.lnk", "lnk", "start_menu"),
            "notepad": AppEntry("Notepad", r"C:\Windows\System32\notepad.exe", "exe", "system"),
        }
        self.launch_calls: list[str] = []

    def resolve_app(self, app_name: str) -> AppEntry | None:
        return self.installed.get(app_name.strip().lower())

    def launch(self, app_name: str):
        from services.windows_control_service import ControlActionResult

        self.launch_calls.append(app_name)
        entry = self.resolve_app(app_name)
        if entry is None:
            return ControlActionResult(False, "launch_app", f"Could not find '{app_name}'.")
        return ControlActionResult(True, "launch_app", f"Launched {entry.name}.", {"target": entry.target_path})


# ---------------------------------------------------------------------------
# A. Keyboard Tests
# ---------------------------------------------------------------------------

def test_a_keyboard_shortcuts_modifier_release_and_focus_guard(tmp_path: Path) -> None:
    assert normalize_shortcut("Ctrl Shift P") == "ctrl+shift+p"
    assert normalize_shortcut("ESC") == "escape"
    assert normalize_shortcut("PgDn") == "pagedown"
    for required in (
        "ctrl+c", "ctrl+v", "ctrl+a", "ctrl+x", "ctrl+z", "ctrl+y", "ctrl+s",
        "ctrl+f", "ctrl+l", "ctrl+t", "ctrl+w", "ctrl+shift+t", "ctrl+shift+p",
        "alt+tab", "alt+f4", "enter", "escape", "tab", "shift+tab",
        "backspace", "delete", "home", "end", "pageup", "pagedown",
        "up", "down", "left", "right", "win+d",
    ):
        assert required in ALLOWED_SHORTCUTS

    # Verify modifier key-up cleanup even if the main key fails mid-shortcut
    driver = Win32UIADriver()
    events: list[tuple[int, bool]] = []

    def _mock_send_vk(vk: int, *, is_up: bool = False) -> None:
        events.append((vk, is_up))
        if vk == 0x50 and not is_up:  # Fail when pressing 'P' down in ctrl+shift+p
            raise OSError("Simulated SendInput interruption")

    with patch.object(driver, "_send_vk_event", side_effect=_mock_send_vk):
        with pytest.raises(OSError):
            driver.send_shortcut("ctrl+shift+p", hold_delay_s=0.005, settle_delay_s=0.01)

    # Ctrl (0x11) and Shift (0x10) must BOTH have received is_up=True in reverse order!
    assert (0x10, True) in events
    assert (0x11, True) in events
    assert events.index((0x10, True)) < events.index((0x11, True))

    # Verify foreground check prevents sending shortcut to missing target window
    cb = _MemoryClipboardBackend()
    fake = _FakeRichDesktopDriver(cb)
    svc = DesktopAutomationService(QuickActionsService(tmp_path / "shots"), driver=fake, clipboard_service=WindowsClipboardService(backend=cb))
    bad = svc.press_shortcut("ctrl+s", window_title="NonExistentApp")
    assert not bad.success
    assert bad.details["failure_stage"] == "focus_detection"
    assert fake.shortcuts_sent == []


# ---------------------------------------------------------------------------
# B. Clipboard Tests
# ---------------------------------------------------------------------------

def test_b_clipboard_copy_paste_snapshot_restore_and_verification(tmp_path: Path) -> None:
    backend = _MemoryClipboardBackend(initial="User Original Clipboard")
    cb = WindowsClipboardService(backend=backend)
    fake = _FakeRichDesktopDriver(backend)
    svc = DesktopAutomationService(QuickActionsService(tmp_path / "shots"), driver=fake, clipboard_service=cb)

    # Normal copy updates clipboard and verifies
    copy_res = svc.copy_selected_text(window_title="Antigravity")
    assert copy_res.success
    assert copy_res.details["shortcut_executed"] is True
    assert copy_res.details["clipboard_updated"] is True
    assert copy_res.details["verified"] is True
    assert "def hello_orbit" in copy_res.details["text"]

    # Failed copy preserves existing clipboard instead of leaving sentinel debris
    svc.set_clipboard_text("Keep This Safe")
    fake.clipboard_behavior = "reject_copy"
    fail_copy = svc.copy_selected_text(window_title="Chrome")
    assert not fail_copy.success
    assert fail_copy.details["shortcut_executed"] is True
    assert fail_copy.details["clipboard_updated"] is False
    assert svc.get_clipboard_text().details["text"] == "Keep This Safe"

    # Paste temporary prompt into Antigravity restores prior clipboard and NEVER auto-submits
    fake.clipboard_behavior = "normal"
    paste_res = svc.paste_clipboard_text(
        window_title="Antigravity",
        text="Review this prompt safely — Δ",
        restore_clipboard=True,
    )
    assert paste_res.success
    assert paste_res.details["submitted"] is False
    assert "enter" not in fake.shortcuts_sent
    assert svc.get_clipboard_text().details["text"] == "Keep This Safe"
    assert "Review this prompt safely" in (fake.read_control_value("Antigravity") or "")

    # Auto-submit guard refuses unless explicitly suppressed/confirmed
    blocked_submit = svc.paste_clipboard_text(window_title="Antigravity", text="Run", auto_submit=True)
    assert not blocked_submit.success
    assert blocked_submit.details["failure_stage"] == "validation"


# ---------------------------------------------------------------------------
# C. Application Control Tests (Antigravity & Window Switching)
# ---------------------------------------------------------------------------

def test_c_antigravity_activation_duplicate_prevention_and_dynamic_launch(tmp_path: Path) -> None:
    backend = _MemoryClipboardBackend()
    fake = _FakeRichDesktopDriver(backend)
    launcher = _StubAppLauncher()
    svc = DesktopAutomationService(
        QuickActionsService(tmp_path / "shots"),
        driver=fake,
        clipboard_service=WindowsClipboardService(backend=backend),
        app_launcher=launcher,  # type: ignore[arg-type]
    )

    # 1. Existing running Antigravity window -> brings to front, zero duplicate launch
    res = svc.launch_application("Antigravity")
    assert res.success
    assert res.details["already_running"] is True
    assert res.details["launched_new"] is False
    assert res.details["foreground_verified"] is True
    assert launcher.launch_calls == []
    assert fake.active_handle == 101

    # 2. Switch between Chrome and Antigravity cleanly
    sw_chrome = svc.activate_application("Chrome")
    assert sw_chrome.success and fake.active_handle == 202
    sw_anti = svc.activate_application("Antigravity")
    assert sw_anti.success and fake.active_handle == 101

    # 3. Running process with no accessible window in session still blocks duplicate launch
    fake.windows = [w for w in fake.windows if w.process_name != "Antigravity.exe"]
    with patch("services.desktop_automation_service.find_running_processes", return_value=[{"process_name": "Antigravity.exe", "pid": 23252}]):
        blocked_dup = svc.launch_application("Antigravity")
        assert not blocked_dup.success
        assert blocked_dup.details["duplicate_launch_prevented"] is True
        assert launcher.launch_calls == []

    # 4. Closed app launches dynamically and verifies startup
    with patch("services.desktop_automation_service.find_running_processes", side_effect=[[], [{"process_name": "notepad.exe", "pid": 9999}]]):
        open_res = svc.launch_application("Notepad", timeout_sec=1.5)
        assert open_res.success
        assert launcher.launch_calls == ["Notepad"]


# ---------------------------------------------------------------------------
# D. Focus, UI Inspection & Multi-Strategy Text Interaction Tests
# ---------------------------------------------------------------------------

def test_d_focus_ui_inspection_and_text_interaction_strategies(tmp_path: Path) -> None:
    backend = _MemoryClipboardBackend(initial="Existing Clipboard")
    fake = _FakeRichDesktopDriver(backend)
    svc = DesktopAutomationService(QuickActionsService(tmp_path / "shots"), driver=fake, clipboard_service=WindowsClipboardService(backend=backend))

    # Active window + focused element
    active = svc.inspect_active_window()
    assert active.success
    assert active.details["process_name"] == "chrome.exe"
    assert active.details["focused_element"]["is_editable"] is True

    # Paginated UI element enumeration + filtering
    page1 = svc.enumerate_ui_elements("Chrome", offset=0, limit=2)
    assert page1.success
    assert page1.details["total"] == 4
    assert page1.details["has_more"] is True
    assert len(page1.details["elements"]) == 2
    btn = svc.find_element("Chrome", name="Submit Button", control_type="ButtonControl")
    assert btn.success and btn.details["element"]["name"] == "Submit Button"

    # Replace existing text, multiline + Unicode, verify readback & clipboard snapshot intact
    multiline = "Line 1: Hello ORBIT\nLine 2: Unicode αβγ — done!"
    rep = svc.replace_element_text("Chrome", multiline, control_name="Search Box")
    assert rep.success
    assert rep.details["strategy"] == "clipboard_paste"
    assert svc.read_element_text("Chrome", control_name="Search Box").details["text"] == multiline
    assert svc.get_clipboard_text().details["text"] == "Existing Clipboard"

    # Long text append
    long_text = " " + ("X" * 140)
    app_res = svc.type_into_element("Chrome", long_text, control_name="Search Box", append=True)
    assert app_res.success
    readback = svc.read_element_text("Chrome", control_name="Search Box").details["text"]
    assert readback.startswith("Line 1:") and readback.endswith("X" * 20)


# ---------------------------------------------------------------------------
# E. Scrolling Tests
# ---------------------------------------------------------------------------

def test_e_scrolling_directions_containers_and_verification(tmp_path: Path) -> None:
    backend = _MemoryClipboardBackend()
    fake = _FakeRichDesktopDriver(backend)
    svc = DesktopAutomationService(QuickActionsService(tmp_path / "shots"), driver=fake, clipboard_service=WindowsClipboardService(backend=backend))

    res_down = svc.scroll_page("down", amount=1, window_title="Chrome")
    assert res_down.success
    assert res_down.details["verified"] is True
    assert res_down.details["after_percent"] == 25.0

    res_bottom = svc.scroll_element("Chrome", direction="bottom", container_name="Chat History")
    assert res_bottom.success
    assert res_bottom.details["after_percent"] == 100.0

    res_top = svc.scroll_element("Chrome", direction="top", container_name="Chat History")
    assert res_top.success
    assert res_top.details["after_percent"] == 0.0

    bad = svc.scroll_element("Chrome", direction="sideways")
    assert not bad.success


# ---------------------------------------------------------------------------
# F. Integrated Real Qt / HTML Test Page & AppController Routing Verification
# ---------------------------------------------------------------------------

def test_f_integrated_qt_widget_clipboard_and_controller_part7_2_commands(tmp_path: Path, monkeypatch) -> None:
    from PySide6.QtWidgets import QApplication, QLineEdit, QTextEdit

    from config.settings import load_settings
    from services.security_service import CredentialStoreInterface

    class _NoopCredStore(CredentialStoreInterface):
        def get_secret(self, reference: str) -> str | None:
            return None

        def set_secret(self, reference: str, secret: str) -> bool:
            return True

        def delete_secret(self, reference: str) -> bool:
            return True

    monkeypatch.setenv("ORBIT_AI_DATA_DIR", str(tmp_path / "orbit_data"))
    monkeypatch.setenv("ORBIT_AI_CREDENTIAL_NAMESPACE", f"ORBIT-TEST-{tmp_path.name}")
    app = QApplication.instance() or QApplication([])
    prior_cb = app.clipboard().text()

    # Real Qt input widgets + real QClipboard interaction check (headless/offscreen safe)
    editor = QTextEdit()
    line = QLineEdit("Initial Field")
    try:
        line.selectAll()
        line.copy()
        cb_text = app.clipboard().text()
        assert cb_text == "Initial Field"
        editor.paste()
        assert editor.toPlainText() == "Initial Field"
    finally:
        editor.close()
        line.close()
        app.clipboard().setText(prior_cb)

    # Full AppController end-to-end deterministic command routing + permission policy gate
    backend = _MemoryClipboardBackend()
    fake = _FakeRichDesktopDriver(backend)
    desktop_svc = DesktopAutomationService(
        QuickActionsService(tmp_path / "shots"),
        driver=fake,
        clipboard_service=WindowsClipboardService(backend=backend),
        app_launcher=_StubAppLauncher(),  # type: ignore[arg-type]
    )
    settings = load_settings()
    db = DatabaseManager(settings.db_path)
    ctrl = AppController(
        settings=settings,
        db_manager=db,
        event_manager=EventManager(),
        credential_store=_NoopCredStore(),
        desktop_automation=desktop_svc,
        approval_handler=lambda _name, _args: True,
        connectivity_checker=lambda: False,
    )
    ctrl.initialize()
    events_seen: list[dict[str, Any]] = []
    ctrl.events.conversation_updated.connect(events_seen.append)
    try:
        assert ctrl.submit_command("Tell me which application is currently active")
        assert any("Google Chrome" in str(m.get("content", "")) for m in events_seen)

        assert ctrl.submit_command("Switch to Antigravity")
        assert fake.active_handle == 101

        assert ctrl.submit_command("Paste this prompt into Antigravity: Refactor the sidebar component safely")
        assert "Refactor the sidebar component safely" in (fake.read_control_value("Antigravity") or "")
        assert "enter" not in fake.shortcuts_sent  # Never auto-submit

        assert ctrl.submit_command("Copy the selected code")
        assert "def hello_orbit" in backend.text

        assert ctrl.submit_command("Select all text")
        assert ctrl.submit_command("Save the current file")
        assert ctrl.submit_command("Press Ctrl Shift P")
        assert "ctrl+a" in fake.shortcuts_sent
        assert "ctrl+s" in fake.shortcuts_sent
        assert "ctrl+shift+p" in fake.shortcuts_sent
    finally:
        ctrl.shutdown()
