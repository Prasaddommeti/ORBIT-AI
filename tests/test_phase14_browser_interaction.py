"""Phase 14 automated regression tests: Chrome UIA webpage interaction, ChatGPT typing, readback, and cancellation."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace

from services.desktop_automation_service import (
    DesktopAutomationService,
    Win32UIADriver,
    WindowSummary,
    _detect_login_required,
    _text_matches_readback,
)
from services.intent_detector import IntentDetector, IntentType
from services.quick_actions_service import QuickActionResult, QuickActionsService


class _StubQuickActions(QuickActionsService):
    def __init__(self, tmp_path: Path) -> None:
        super().__init__(screenshots_dir=tmp_path / "shots")
        self.opened_urls: list[str] = []

    def open_chrome(self, url: str = "") -> QuickActionResult:
        self.opened_urls.append(url)
        return QuickActionResult(True, "open_chrome", f"Launched Chrome -> {url}")


class _StageAwareDriver:
    """Driver stub supporting fine-grained UIA stages, loading delays, login gates, and readback checks."""

    def __init__(self, load_after_polls: int = 0, login_wall: bool = False, missing_editor: bool = False, readback_fails: bool = False) -> None:
        self.load_after_polls = load_after_polls
        self.login_wall = login_wall
        self.missing_editor = missing_editor
        self.readback_fails = readback_fails
        self.poll_count = 0
        self.type_attempts = 0
        self.press_enter_calls: list[bool] = []
        self.typed_payloads: list[str] = []

    def list_windows(self) -> list[WindowSummary]:
        self.poll_count += 1
        if self.poll_count <= self.load_after_polls:
            return [WindowSummary(1, "Untitled - Google Chrome", "Chrome_WidgetWin_1")]
        if self.login_wall:
            return [WindowSummary(1, "ChatGPT Login - Google Chrome", "Chrome_WidgetWin_1")]
        return [WindowSummary(1, "ChatGPT - Google Chrome", "Chrome_WidgetWin_1")]

    def focus_window(self, title_query: str) -> WindowSummary | None:
        for w in self.list_windows():
            if title_query.lower() in w.title.lower() or "chrome" in w.title.lower():
                return w
        return None

    def get_active_window_title(self) -> str:
        return "ChatGPT Login - Google Chrome" if self.login_wall else "ChatGPT - Google Chrome"

    def send_unicode_text(self, text: str) -> None:
        self.typed_payloads.append(text)

    def send_shortcut(self, _shortcut: str) -> None:
        return None

    def find_and_click(self, _window_query: str, control_name: str, _control_type: str = "") -> tuple[bool, str]:
        return True, f"Clicked {control_name}"

    def inspect_window_texts(self, _window_query: str) -> list[str]:
        if self.login_wall:
            return ["Welcome back", "Log in or sign up", "Continue with Google"]
        return ["ChatGPT", "What can I help with?"]

    def find_and_type(
        self,
        window_query: str,
        text: str,
        control_name: str = "",
        control_type: str = "",
        replace_existing: bool = False,
        press_enter: bool = False,
    ) -> tuple[bool, str]:
        d = self.find_and_type_detailed(window_query, text, control_name, control_type, replace_existing, press_enter)
        return bool(d["success"]), str(d["message"])

    def find_and_type_detailed(
        self,
        window_query: str,
        text: str,
        control_name: str = "",
        control_type: str = "",
        replace_existing: bool = False,
        press_enter: bool = False,
    ) -> dict:
        self.type_attempts += 1
        if self.type_attempts <= self.load_after_polls:
            return {
                "success": False,
                "browser_opened": True,
                "website_loaded": False,
                "login_required": False,
                "input_located": False,
                "text_entered": False,
                "text_verified": False,
                "sent": False,
                "window_title": "Untitled - Google Chrome",
                "message": "Page still loading.",
            }
        if self.login_wall:
            return {
                "success": False,
                "browser_opened": True,
                "website_loaded": True,
                "login_required": True,
                "input_located": False,
                "text_entered": False,
                "text_verified": False,
                "sent": False,
                "window_title": "ChatGPT Login - Google Chrome",
                "message": "Website loaded, but login/authentication is required before typing. No text was entered.",
            }
        if self.missing_editor:
            return {
                "success": False,
                "browser_opened": True,
                "website_loaded": True,
                "login_required": False,
                "input_located": False,
                "text_entered": False,
                "text_verified": False,
                "sent": False,
                "window_title": "Canvas App - Google Chrome",
                "message": "Could not find an accessible editable field. No text was entered.",
            }

        self.typed_payloads.append(text)
        self.press_enter_calls.append(press_enter)
        if self.readback_fails:
            return {
                "success": False,
                "browser_opened": True,
                "website_loaded": True,
                "login_required": False,
                "input_located": True,
                "text_entered": True,
                "text_verified": False,
                "sent": False,
                "window_title": "ChatGPT - Google Chrome",
                "message": "UI Automation readback could not confirm entered text.",
            }
        return {
            "success": True,
            "browser_opened": True,
            "website_loaded": True,
            "login_required": False,
            "input_located": True,
            "text_entered": True,
            "text_verified": True,
            "sent": bool(press_enter),
            "control": "Message ChatGPT",
            "window_title": "ChatGPT - Google Chrome",
            "readback_preview": text,
            "message": f"Opened 'ChatGPT - Google Chrome', located 'Message ChatGPT', entered text, and verified readback. {'Message sent.' if press_enter else 'Message left unsent.'}",
        }


def test_win32_composer_selection_excludes_address_bar_and_scores_chatgpt_box() -> None:
    """Verify _find_best_editable_control skips Chrome Address bar and matches prompt-textarea."""

    class _FakeControl:
        def __init__(self, ctype: str, name: str, aid: str, width: int = 500, height: int = 80, value: str = "") -> None:
            self.ControlTypeName = ctype
            self.Name = name
            self.AutomationId = aid
            self.IsEnabled = True
            self.IsOffscreen = False
            self.IsKeyboardFocusable = True
            self.BoundingRectangle = SimpleNamespace(width=lambda: width, height=lambda: height)
            self._vp = SimpleNamespace(IsReadOnly=False, Value=value)

        def GetFirstChildControl(self):
            return None

        def GetNextSiblingControl(self):
            return None

        def GetValuePattern(self):
            return self._vp

    addr_bar = _FakeControl("EditControl", "Address and search bar", "view_1012", width=600, height=34, value="https://chatgpt.com")
    search_box = _FakeControl("EditControl", "Search history", "sidebar-search", width=180, height=28)
    chatgpt_box = _FakeControl("EditControl", "Message ChatGPT", "prompt-textarea", width=520, height=90, value="\n")

    driver = Win32UIADriver()
    driver._iter_controls = lambda *_args, **_kwargs: [addr_bar, search_box, chatgpt_box]  # type: ignore[method-assign]

    # Empty control_name must pick ChatGPT composer, never Address and search bar
    picked_auto = driver._find_best_editable_control(object(), control_name="", exclude_browser_chrome=True)
    assert picked_auto is chatgpt_box

    # Alias control_name="Ask anything" should still locate prompt-textarea cleanly
    picked_alias = driver._find_best_editable_control(object(), control_name="Ask anything", exclude_browser_chrome=True)
    assert picked_alias is chatgpt_box


def test_readback_matching_and_login_detection_ignore_chrome_toolbar() -> None:
    assert _text_matches_readback("Hello, I am Prasad.", "  Hello,   I am Prasad. ") is True
    assert _text_matches_readback("Hello, I am Prasad.", "\n") is False
    assert _detect_login_required(["Welcome back", "Log in or sign up"], "ChatGPT") is True
    assert _detect_login_required(["What can I help with?", "Message ChatGPT"], "ChatGPT") is False


def test_browser_loading_delay_then_verified_typing_never_sends(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("services.desktop_automation_service.time.sleep", lambda _s: None)
    driver = _StageAwareDriver(load_after_polls=2)
    svc = DesktopAutomationService(_StubQuickActions(tmp_path), driver=driver)

    nav = svc.navigate_browser("https://chatgpt.com", use_chrome=True, timeout_sec=5.0)
    assert nav.success is True
    assert nav.details["browser_opened"] is True
    assert nav.details["website_loaded"] is True

    # Reset poll threshold to simulate post-navigation SPA mount delay
    driver.type_attempts = 0
    driver.load_after_polls = 2
    msg = "Hello, I am Prasad. I am testing my ORBIT AI assistant."
    res = svc.interact(window_title="ChatGPT", action="type", text=msg, timeout_sec=5.0)
    assert res.success is True
    assert driver.type_attempts == 3
    assert res.details["input_located"] is True
    assert res.details["text_entered"] is True
    assert res.details["text_verified"] is True
    assert res.details["sent"] is False
    assert driver.press_enter_calls == [False]


def test_login_wall_inaccessible_editor_and_failed_readback(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("services.desktop_automation_service.time.sleep", lambda _s: None)

    login_svc = DesktopAutomationService(_StubQuickActions(tmp_path), driver=_StageAwareDriver(login_wall=True))
    res_login = login_svc.interact(window_title="ChatGPT", action="type", text="Hello", timeout_sec=2.0)
    assert res_login.success is False
    assert res_login.details["login_required"] is True
    assert res_login.details["text_entered"] is False

    inacc_svc = DesktopAutomationService(_StubQuickActions(tmp_path), driver=_StageAwareDriver(missing_editor=True))
    res_inacc = inacc_svc.interact(window_title="Canvas App", action="type", text="Hello", timeout_sec=1.0)
    assert res_inacc.success is False
    assert res_inacc.details["input_located"] is False
    assert res_inacc.details["text_entered"] is False

    bad_rb_svc = DesktopAutomationService(_StubQuickActions(tmp_path), driver=_StageAwareDriver(readback_fails=True))
    res_rb = bad_rb_svc.interact(window_title="ChatGPT", action="type", text="Hello", timeout_sec=2.0)
    assert res_rb.success is False
    assert res_rb.details["text_entered"] is True
    assert res_rb.details["text_verified"] is False
    assert res_rb.details["sent"] is False


def test_cancellation_during_navigation_and_typing(tmp_path: Path) -> None:
    # Always stuck in "Untitled - Google Chrome" until cancelled
    stuck_driver = _StageAwareDriver(load_after_polls=999)
    svc = DesktopAutomationService(_StubQuickActions(tmp_path), driver=stuck_driver)

    t_cancel_nav = threading.Timer(0.15, svc.cancel)
    t_cancel_nav.start()
    nav_res = svc.navigate_browser("https://chatgpt.com", use_chrome=True, timeout_sec=5.0)
    t_cancel_nav.join(timeout=1.0)
    assert nav_res.success is False
    assert nav_res.details.get("cancelled") is True

    t_cancel_type = threading.Timer(0.15, svc.cancel)
    t_cancel_type.start()
    type_res = svc.interact(window_title="ChatGPT", action="type", text="Hello", timeout_sec=5.0)
    t_cancel_type.join(timeout=1.0)
    assert type_res.success is False
    assert type_res.details.get("cancelled") is True


def test_intent_detector_routes_browser_typing_to_desktop_interact() -> None:
    detector = IntentDetector()
    analysis = detector.analyze(
        "Hey ORBIT, open Chrome, open chatgpt.com and type Hello, I am Prasad. I am testing my ORBIT AI assistant."
    )
    assert analysis.intent == IntentType.DESKTOP_ACTION
    assert analysis.requires_tool is True
    assert "desktop_interact" in analysis.suggested_tools
