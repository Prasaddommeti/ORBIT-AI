"""Automated verification tests for ORBIT AI Part 7.3: Scoped Permissions, Antigravity, Browser Tabs, Keyboard, Scrolling & Voice."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from config.settings import load_settings
from core.app_controller import AppController
from core.event_manager import EventManager
from database.db_manager import DatabaseManager
from services.audio_manager import AudioManager
from services.audio_state import AudioPhase
from services.clipboard_service import WindowsClipboardService
from services.desktop_automation_service import (
    ALLOWED_SHORTCUTS,
    ActionStatus,
    DesktopAutomationService,
    WindowSummary,
    normalize_shortcut,
)
from services.gemini_live_service import GeminiLiveService, is_meaningful_voice_transcript
from services.quick_actions_service import QuickActionsService
from services.security_service import CredentialStoreInterface
from services.speech_to_text import SpeechRecognitionResult, SpeechToTextService
from services.text_to_speech import TextToSpeechService
from services.voice_controller import VoiceController
from services.windows_control_service import AppEntry, ControlActionResult


class _NoopCredStore(CredentialStoreInterface):
    def get_secret(self, reference: str) -> str | None:
        return "test-key"

    def set_secret(self, reference: str, secret: str) -> bool:
        return True

    def delete_secret(self, reference: str) -> bool:
        return True


class _MemClipboardBackend:
    def __init__(self, initial: str = "") -> None:
        self.text = initial

    def get_text(self) -> tuple[bool, str, str]:
        return True, self.text, ""

    def set_text(self, text: str) -> tuple[bool, str]:
        self.text = text
        return True, ""


class _TabAwareDesktopDriver:
    """Rich stateful desktop simulation covering Antigravity, Chrome tabs/windows, ChatGPT sidebar/Recents, and scrolling."""

    def __init__(self, cb: _MemClipboardBackend) -> None:
        self.cb = cb
        self.windows: list[WindowSummary] = [
            WindowSummary(
                handle=101,
                title="ORBIT-AI - Antigravity",
                class_name="Chrome_WidgetWin_1",
                is_minimized=True,
                pid=23252,
                process_name="Antigravity.exe",
                width=1440,
                height=900,
            ),
            WindowSummary(
                handle=202,
                title="New Tab - Google Chrome",
                class_name="Chrome_WidgetWin_1",
                is_minimized=False,
                pid=21096,
                process_name="chrome.exe",
                width=1400,
                height=860,
            ),
            WindowSummary(
                handle=999,
                title="ORBIT AI — Your AI. Your Desktop. Your Universe.",
                class_name="Qt6Window",
                is_minimized=False,
                pid=8888,
                process_name="python.exe",
                width=1200,
                height=780,
            ),
        ]
        # Map chrome window handle -> list of tabs
        self.chrome_tabs_by_win: dict[int, list[dict[str, Any]]] = {
            202: [{"title": "New Tab", "url": "chrome://newtab/", "active": True}],
        }
        self.active_handle: int = 999  # Start on ORBIT AI itself to prove ORBIT never clicks itself silently!
        self.shortcuts: list[str] = []
        self.clicks: list[tuple[str, str]] = []
        self.typed: dict[int, str] = {101: "", 202: ""}
        self.sidebar_expanded: bool = False
        self.scroll_pcts: dict[tuple[int, str], float] = {(202, ""): 0.0, (202, "sidebar"): 0.0, (101, ""): 0.0}
        self.winv_opens_history: bool = True
        self.fail_new_tab: bool = False
        self.allow_fg_activation: bool = True
        self.scroll_moves: bool = True
        self._address_bar_pending_nav: bool = False
        self._next_win_handle = 300

    def list_windows(self) -> list[WindowSummary]:
        return list(self.windows)

    def _find_win(self, query: str) -> WindowSummary | None:
        q = query.strip().lower()
        if not q:
            return next((w for w in self.windows if w.handle == self.active_handle), None)
        if "orbit" not in q:
            non_orbit = [w for w in self.windows if "orbit ai" not in w.title.lower()]
        else:
            non_orbit = list(self.windows)
        for win in non_orbit:
            if q in win.title.lower() or q in win.process_name.lower():
                return win
            if q in {"chatgpt", "google"} and win.process_name.lower() == "chrome.exe":
                return win
        return None

    def focus_window(self, title_query: str) -> WindowSummary | None:
        win = self._find_win(title_query)
        if win is None:
            return None
        # Restore if minimized
        if win.is_minimized:
            restored = WindowSummary(
                handle=win.handle,
                title=win.title,
                class_name=win.class_name,
                is_minimized=False,
                pid=win.pid,
                process_name=win.process_name,
                width=win.width,
                height=win.height,
            )
            self.windows = [restored if w.handle == win.handle else w for w in self.windows]
            win = restored
        if self.allow_fg_activation:
            self.active_handle = win.handle
        return win

    def verify_foreground(self, query_or_handle: str | int) -> bool:
        if isinstance(query_or_handle, int):
            return self.active_handle == query_or_handle
        w = self._find_win(query_or_handle)
        return bool(w and self.active_handle == w.handle)

    def get_active_window_title(self) -> str:
        win = next((w for w in self.windows if w.handle == self.active_handle), None)
        return win.title if win else ""

    def _sync_chrome_win_title(self, hwnd: int) -> None:
        tabs = self.chrome_tabs_by_win.get(hwnd) or []
        act = next((t for t in tabs if t.get("active")), None)
        new_title = f"{act['title']} - Google Chrome" if act else "Google Chrome"
        self.windows = [
            WindowSummary(
                handle=w.handle,
                title=new_title if w.handle == hwnd else w.title,
                class_name=w.class_name,
                is_minimized=w.is_minimized,
                pid=w.pid,
                process_name=w.process_name,
                width=w.width,
                height=w.height,
            )
            for w in self.windows
        ]

    def inspect_chrome_tabs(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        w_num = 0
        for win in self.windows:
            if win.process_name.lower() != "chrome.exe":
                continue
            w_num += 1
            for idx, tab in enumerate(self.chrome_tabs_by_win.get(win.handle, []), start=1):
                out.append(
                    {
                        "window_index": w_num,
                        "window_handle": win.handle,
                        "window_title": win.title,
                        "tab_index": idx,
                        "title": tab["title"],
                        "url": tab["url"],
                        "active": bool(tab["active"]),
                        "source": "uia",
                    }
                )
        return out

    def send_unicode_text(self, text: str) -> None:
        if self._address_bar_pending_nav and self.active_handle in self.chrome_tabs_by_win:
            tabs = self.chrome_tabs_by_win[self.active_handle]
            act = next((t for t in tabs if t["active"]), tabs[-1])
            low = text.lower()
            title = "ChatGPT" if "chatgpt" in low else ("Google" if "google" in low else text)
            act["url"] = text
            act["title"] = title
            self._sync_chrome_win_title(self.active_handle)
            self._address_bar_pending_nav = False
        else:
            self.typed[self.active_handle] = self.typed.get(self.active_handle, "") + text

    def send_shortcut(self, shortcut: str, **_kwargs: Any) -> None:
        norm = normalize_shortcut(shortcut)
        self.shortcuts.append(norm)
        if norm == "win+v" and self.winv_opens_history:
            self.windows.append(WindowSummary(handle=777, title="Clipboard", process_name="TextInputHost.exe", width=360, height=440))
            return
        if norm == "ctrl+v":
            self.typed[self.active_handle] = self.typed.get(self.active_handle, "") + self.cb.text
            return
        if self.active_handle not in self.chrome_tabs_by_win:
            return
        tabs = self.chrome_tabs_by_win[self.active_handle]
        if norm == "ctrl+t" and not self.fail_new_tab:
            for t in tabs:
                t["active"] = False
            tabs.append({"title": "New Tab", "url": "chrome://newtab/", "active": True})
            self._sync_chrome_win_title(self.active_handle)
        elif norm == "ctrl+n":
            self._next_win_handle += 1
            nh = self._next_win_handle
            self.windows.append(WindowSummary(handle=nh, title="New Tab - Google Chrome", pid=21096, process_name="chrome.exe", width=1300, height=820))
            self.chrome_tabs_by_win[nh] = [{"title": "New Tab", "url": "chrome://newtab/", "active": True}]
            self.active_handle = nh
        elif norm == "ctrl+l":
            self._address_bar_pending_nav = True
        elif norm == "ctrl+w" and len(tabs) > 1:
            idx = next((i for i, t in enumerate(tabs) if t["active"]), len(tabs) - 1)
            tabs.pop(idx)
            tabs[min(idx, len(tabs) - 1)]["active"] = True
            self._sync_chrome_win_title(self.active_handle)
        elif norm == "ctrl+tab" and tabs:
            idx = next((i for i, t in enumerate(tabs) if t["active"]), 0)
            tabs[idx]["active"] = False
            tabs[(idx + 1) % len(tabs)]["active"] = True
            self._sync_chrome_win_title(self.active_handle)
        elif norm == "ctrl+shift+tab" and tabs:
            idx = next((i for i, t in enumerate(tabs) if t["active"]), 0)
            tabs[idx]["active"] = False
            tabs[(idx - 1) % len(tabs)]["active"] = True
            self._sync_chrome_win_title(self.active_handle)
        elif norm.startswith("ctrl+") and norm[5:].isdigit() and tabs:
            n = int(norm[5:])
            target_idx = (len(tabs) - 1) if n == 9 else min(len(tabs) - 1, n - 1)
            for t in tabs:
                t["active"] = False
            tabs[target_idx]["active"] = True
            self._sync_chrome_win_title(self.active_handle)

    def find_and_click(self, window_query: str, control_name: str, control_type: str = "", **_kwargs: Any) -> tuple[bool, str]:
        win = self._find_win(window_query)
        if win is None:
            return False, f"Window '{window_query}' not found."
        cname = control_name.strip().lower()
        if "recent" in cname and not self.sidebar_expanded:
            return False, f"Control '{control_name}' not found inside '{win.title}'."
        if "open sidebar" in cname:
            self.sidebar_expanded = True
            self.clicks.append((win.title, control_name))
            return True, f"Clicked '{control_name}' in '{win.title}'."
        if "missing" in cname:
            return False, f"Control '{control_name}' not found inside '{win.title}'."
        self.clicks.append((win.title, control_name))
        return True, f"Clicked '{control_name}' in '{win.title}'."

    def find_and_type_detailed(self, window_query: str, text: str, control_name: str = "", control_type: str = "", replace_existing: bool = False, press_enter: bool = False) -> dict[str, Any]:
        win = self.focus_window(window_query)
        if win is None:
            return {"success": False, "message": f"Window '{window_query}' not found."}
        if replace_existing:
            self.typed[win.handle] = text
        else:
            self.typed[win.handle] = self.typed.get(win.handle, "") + text
        return {
            "success": True,
            "input_located": True,
            "text_entered": True,
            "text_verified": True,
            "sent": press_enter,
            "window_title": win.title,
            "message": f"Typed into '{win.title}' and verified readback.",
        }

    def find_and_type(self, window_query: str, text: str, control_name: str = "", control_type: str = "", replace_existing: bool = False, press_enter: bool = False) -> tuple[bool, str]:
        d = self.find_and_type_detailed(window_query, text, control_name, control_type, replace_existing, press_enter)
        return bool(d["success"]), str(d["message"])

    def read_control_value(self, window_query: str, control_name: str = "") -> str | None:
        win = self._find_win(window_query)
        return self.typed.get(win.handle, "") if win else None

    def inspect_window_texts(self, window_query: str) -> list[str]:
        win = self._find_win(window_query)
        if win is None:
            return []
        texts = [win.title]
        if self.sidebar_expanded:
            texts.extend(["Recents", "Your chats", "ORBIT Test Chat"])
        val = self.typed.get(win.handle, "")
        if val:
            texts.append(val)
        return texts

    def scroll_element(self, window_query: str = "", direction: str = "down", amount: int = 3, container_name: str = "") -> tuple[bool, str, dict[str, Any]]:
        win = self.focus_window(window_query)
        if win is None:
            return False, f"Window '{window_query}' not found.", {"verified": False, "action_status": ActionStatus.WINDOW_NOT_ACCESSIBLE.value}
        key = (win.handle, container_name)
        before = self.scroll_pcts.get(key, 0.0)
        if not self.scroll_moves:
            return (
                True,
                f"I attempted to scroll '{win.title}', but I couldn't verify whether the position moved.",
                {"window_title": win.title, "container": container_name, "before_percent": before, "after_percent": before, "verified": False, "action_status": ActionStatus.ACTION_SENT_NOT_VERIFIED.value},
            )
        if direction == "top":
            after = 0.0
        elif direction == "bottom":
            after = 100.0
        elif direction in {"down", "page_down"}:
            after = min(100.0, before + 25.0 * amount)
        else:
            after = max(0.0, before - 25.0 * amount)
        self.scroll_pcts[key] = after
        changed = after != before
        return (
            True,
            f"Scrolled {direction} in '{win.title}'." if changed else f"I attempted to scroll {direction} in '{win.title}', but I couldn't verify movement.",
            {"window_title": win.title, "container": container_name, "before_percent": before, "after_percent": after, "verified": changed, "action_status": ActionStatus.SUCCESS_VERIFIED.value if changed else ActionStatus.ACTION_SENT_NOT_VERIFIED.value},
        )


def _build_controller(tmp_path: Path, monkeypatch, *, driver=None, cb=None, approval_fn=None):
    monkeypatch.setenv("ORBIT_AI_DATA_DIR", str(tmp_path / "orbit_data"))
    monkeypatch.setenv("ORBIT_AI_CREDENTIAL_NAMESPACE", f"ORBIT-P73-{tmp_path.name}")
    cb_backend = cb or _MemClipboardBackend()
    drv = driver or _TabAwareDesktopDriver(cb_backend)
    settings = load_settings()
    db = DatabaseManager(settings.db_path)
    desktop_svc = DesktopAutomationService(
        QuickActionsService(settings.data_dir / "shots"),
        driver=drv,
        clipboard_service=WindowsClipboardService(backend=cb_backend),
    )
    ctrl = AppController(
        settings=settings,
        db_manager=db,
        event_manager=EventManager(),
        credential_store=_NoopCredStore(),
        desktop_automation=desktop_svc,
        approval_handler=approval_fn,
        connectivity_checker=lambda: False,
    )
    ctrl.initialize()
    return ctrl, drv, cb_backend


# ---------------------------------------------------------------------------
# A. Session, Remembered & Restricted Permission Scope Tests
# ---------------------------------------------------------------------------

def test_a_session_and_remembered_permissions_and_revocation(tmp_path: Path, monkeypatch) -> None:
    QApplication.instance() or QApplication([])
    prompts: list[str] = []

    def _ask(tool_name: str, _args: dict[str, Any]):
        prompts.append(tool_name)
        return "allow_session_desktop"

    ctrl, drv, _ = _build_controller(tmp_path, monkeypatch, approval_fn=_ask)
    try:
        # 1. Approve once via session phrase -> subsequent low-risk desktop commands ask ZERO times
        assert ctrl.submit_command("Allow ORBIT to control my desktop")
        assert ctrl.submit_command("Switch to Antigravity")
        assert ctrl.submit_command("Open ChatGPT in a new tab")
        assert ctrl.submit_command("Scroll down")
        assert ctrl.submit_command("Press Ctrl+Shift+S")
        assert prompts == []

        # 2. Restricted action (send_email) STILL demands explicit confirmation!
        assert ctrl.tool_registry.evaluate_permission("send_email", {"recipient": "a@b.com"}).needs_confirmation is True
        assert ctrl.tool_registry.evaluate_permission("manage_window", {"action": "close", "window_title": "Chrome"}).needs_confirmation is True
        assert ctrl.tool_registry.evaluate_permission("desktop_interact", {"window_title": "Chrome", "action": "type", "text": "hi", "press_enter": True}).needs_confirmation is True

        # 3. Revoke blocks repeat auto-allow and restores prompts
        ctrl.revoke_trusted_permissions()
        assert ctrl.tool_registry.evaluate_permission("app_control", {"action": "activate", "app_name": "Chrome"}).needs_confirmation is True

        # 4. Grant via dialog choice -> prompts once, reuses session thereafter
        assert ctrl.submit_command("Switch to Chrome")
        assert prompts == ["app_control"]
        assert ctrl.submit_command("Scroll up")
        assert prompts == ["app_control"]  # No second prompt!

        # 5. Disable a specific category -> blocks operations cleanly with explanation
        ctrl.update_settings({"perm_cat_scrolling_ui_inspection": "deny"})
        events_seen: list[dict[str, Any]] = []
        ctrl.events.conversation_updated.connect(events_seen.append)
        ctrl.submit_command("Scroll down")
        assert any("disabled" in str(m.get("content", "")).lower() for m in events_seen)

        # 6. Enable remembered permissions & persist across simulated restart
        ctrl.update_settings({"remember_approved_permissions": True})
        ctrl.grant_session_desktop_control(remember=True)
    finally:
        ctrl.shutdown()

    # Restart controller pointing to same SQLite DB -> remembered permissions persist!
    ctrl2, _, _ = _build_controller(tmp_path, monkeypatch, approval_fn=lambda _t, _a: False)
    try:
        assert ctrl2.settings.remember_approved_permissions is True
        assert ctrl2.tool_registry.evaluate_permission("browser_tabs", {"action": "list_tabs"}).needs_confirmation is False
        assert ctrl2.tool_registry.evaluate_permission("send_email", {"recipient": "a@b.com"}).needs_confirmation is True
    finally:
        ctrl2.shutdown()


# ---------------------------------------------------------------------------
# B. Antigravity Restore, Foreground Verification & Paste
# ---------------------------------------------------------------------------

def test_b_antigravity_restore_activate_focus_and_paste_verification(tmp_path: Path, monkeypatch) -> None:
    QApplication.instance() or QApplication([])
    ctrl, drv, _ = _build_controller(tmp_path, monkeypatch, approval_fn=lambda _t, _a: True)
    try:
        ctrl.grant_session_desktop_control()
        assert ctrl.submit_command("Open Antigravity")
        anti_win = next(w for w in drv.windows if w.handle == 101)
        assert anti_win.is_minimized is False
        assert drv.active_handle == 101
        assert ctrl.desktop_automation.get_target_context().process_name == "Antigravity.exe"

        assert ctrl.submit_command("Paste this prompt into Antigravity: Harmless verification prompt")
        assert "Harmless verification prompt" in (drv.read_control_value("Antigravity") or "")
        assert "enter" not in drv.shortcuts
    finally:
        ctrl.shutdown()


# ---------------------------------------------------------------------------
# C. Chrome Tab & Separate Window Management
# ---------------------------------------------------------------------------

def test_c_chrome_tabs_and_separate_window_distinction(tmp_path: Path, monkeypatch) -> None:
    QApplication.instance() or QApplication([])
    ctrl, drv, _ = _build_controller(tmp_path, monkeypatch, approval_fn=lambda _t, _a: True)
    msgs: list[str] = []
    ctrl.events.conversation_updated.connect(lambda e: msgs.append(str(e.get("content", ""))) if e.get("role") == "orbit" else None)
    try:
        ctrl.grant_session_desktop_control()
        assert ctrl.submit_command("Open ChatGPT in a new tab")
        assert "https://chatgpt.com" in [t["url"] for t in drv.inspect_chrome_tabs()]
        assert ctrl.submit_command("Open Google in another new tab")
        assert len(drv.inspect_chrome_tabs()) == 3

        assert ctrl.submit_command("Switch to the second Chrome tab")
        assert "ChatGPT" in drv.get_active_window_title()

        assert ctrl.submit_command("Switch to the next tab")
        assert "Google" in drv.get_active_window_title()

        assert ctrl.submit_command("Switch to the previous tab")
        assert "ChatGPT" in drv.get_active_window_title()

        assert ctrl.submit_command("Go back to the ChatGPT tab")
        assert "ChatGPT" in drv.get_active_window_title()

        assert ctrl.submit_command("Open ChatGPT in a separate Chrome window")
        chrome_wins = [w for w in drv.list_windows() if w.process_name.lower() == "chrome.exe"]
        assert len(chrome_wins) == 2

        assert ctrl.submit_command("Tell me all currently open Chrome tabs")
        assert "ChatGPT" in msgs[-1] and "Google" in msgs[-1]

        assert ctrl.submit_command("Close only the active tab")
        assert len(drv.list_windows()) >= 3  # Other windows preserved
    finally:
        ctrl.shutdown()


# ---------------------------------------------------------------------------
# D & E. Keyboard Shortcuts (Win+V, Ctrl+Shift+S) & Scrolling
# ---------------------------------------------------------------------------

def test_d_e_shortcuts_win_v_ctrl_shift_s_and_verified_scrolling(tmp_path: Path, monkeypatch) -> None:
    QApplication.instance() or QApplication([])
    for sc in ("Win+V", "Ctrl+Shift+S", "Ctrl+Tab", "Ctrl+Shift+Tab", "Ctrl+1", "Ctrl+9"):
        assert normalize_shortcut(sc) in ALLOWED_SHORTCUTS

    ctrl, drv, _ = _build_controller(tmp_path, monkeypatch, approval_fn=lambda _t, _a: True)
    msgs: list[str] = []
    ctrl.events.conversation_updated.connect(lambda e: msgs.append(str(e.get("content", ""))) if e.get("role") == "orbit" else None)
    try:
        ctrl.grant_session_desktop_control()

        # Win+V verified opening vs unconfirmed opening
        res_winv_ok = ctrl.desktop_automation.press_shortcut("Win+V")
        assert res_winv_ok.resolved_status == ActionStatus.SUCCESS_VERIFIED
        assert res_winv_ok.details["clipboard_history_opened"] is True

        drv.winv_opens_history = False
        drv.windows = [w for w in drv.windows if w.title != "Clipboard"]
        res_winv_unverified = ctrl.desktop_automation.press_shortcut("Win+V")
        assert res_winv_unverified.resolved_status == ActionStatus.ACTION_SENT_NOT_VERIFIED
        assert "couldn't verify" in res_winv_unverified.message.lower()

        # Switch to Antigravity and press Ctrl+Shift+S
        ctrl.submit_command("Switch to Antigravity")
        ctrl.submit_command("Press Ctrl+Shift+S")
        assert "ctrl+shift+s" in drv.shortcuts

        # Switch to Chrome, open ChatGPT tab, and scroll page + sidebar cleanly
        ctrl.submit_command("Open ChatGPT in a new tab")
        assert ctrl.submit_command("Scroll down")
        assert drv.scroll_pcts[(202, "")] > 0.0
        assert ctrl.submit_command("Scroll up")
        assert ctrl.submit_command("Scroll sidebar down")
        assert drv.scroll_pcts[(202, "sidebar")] > 0.0
    finally:
        ctrl.shutdown()


# ---------------------------------------------------------------------------
# F & G. Context-Aware Targeting, Recents Click & False-Success Prevention
# ---------------------------------------------------------------------------

def test_f_g_target_isolation_chatgpt_recents_and_honest_failure_statuses(tmp_path: Path, monkeypatch) -> None:
    QApplication.instance() or QApplication([])
    ctrl, drv, _ = _build_controller(tmp_path, monkeypatch, approval_fn=lambda _t, _a: True)
    try:
        ctrl.grant_session_desktop_control()

        # Start with active_handle == ORBIT AI (999) and clear target context -> MUST NOT click ORBIT AI itself!
        no_target = ctrl.desktop_automation.click_element("", "Send Button")
        assert not no_target.success
        assert no_target.resolved_status == ActionStatus.TARGET_NOT_FOUND

        # Explicit target click in Antigravity
        assert ctrl.submit_command("Click the prompt input field in Antigravity")
        assert ("ORBIT-AI - Antigravity", "prompt input field") in drv.clicks

        # ChatGPT Recents click automatically expands collapsed sidebar toggle and verifies!
        assert ctrl.submit_command("Open ChatGPT in a new tab")
        rec_res = ctrl.desktop_automation.interact_chatgpt_ui("Recents", window_title="Chrome")
        assert rec_res.success
        assert rec_res.resolved_status == ActionStatus.SUCCESS_VERIFIED
        assert drv.sidebar_expanded is True

        # Missing element -> ELEMENT_NOT_FOUND
        miss = ctrl.desktop_automation.click_element("Chrome", "Nonexistent Missing Control")
        assert not miss.success
        assert miss.resolved_status == ActionStatus.ELEMENT_NOT_FOUND

        # Unavailable window -> WINDOW_NOT_ACCESSIBLE / APPLICATION_NOT_AVAILABLE
        no_win = ctrl.desktop_automation.activate_application("NoSuchProgramXYZ")
        assert not no_win.success
        assert no_win.resolved_status == ActionStatus.APPLICATION_NOT_AVAILABLE

        # Foreground block simulation -> ACTION_SENT_NOT_VERIFIED (never false success!)
        drv.allow_fg_activation = False
        drv.active_handle = 999
        blocked_fg = ctrl.desktop_automation.activate_application("Antigravity")
        assert not blocked_fg.success
        assert blocked_fg.resolved_status == ActionStatus.ACTION_SENT_NOT_VERIFIED
        assert "couldn't verify" in blocked_fg.message.lower()

        # Scroll unable to verify position delta -> ACTION_SENT_NOT_VERIFIED
        drv.allow_fg_activation = True
        drv.scroll_moves = False
        unverified_scroll = ctrl.desktop_automation.scroll_element("Chrome", direction="down")
        assert unverified_scroll.resolved_status == ActionStatus.ACTION_SENT_NOT_VERIFIED

        # Tab open simulation failure -> never claims new tab opened!
        drv.fail_new_tab = True
        tab_fail = ctrl.desktop_automation.manage_browser_tabs("open_new_tab", url="https://example.com")
        assert not tab_fail.success
        assert tab_fail.resolved_status == ActionStatus.ACTION_SENT_NOT_VERIFIED
    finally:
        ctrl.shutdown()


# ---------------------------------------------------------------------------
# Voice Interruption Protection During Responses (Section 9)
# ---------------------------------------------------------------------------

def test_voice_no_self_interruption_and_partial_fragment_filtering(tmp_path: Path, monkeypatch) -> None:
    QApplication.instance() or QApplication([])
    monkeypatch.setenv("ORBIT_AI_DATA_DIR", str(tmp_path / "voice_data"))
    monkeypatch.setenv("ORBIT_AI_CREDENTIAL_NAMESPACE", f"ORBIT-P73-V-{tmp_path.name}")

    # 1. Partial filler noise filtering
    assert is_meaningful_voice_transcript("um") is False
    assert is_meaningful_voice_transcript("uh") is False
    assert is_meaningful_voice_transcript("a") is False
    assert is_meaningful_voice_transcript("Scroll down") is True
    assert is_meaningful_voice_transcript("Stop") is True

    # 2. GeminiLiveConfig uses NO_INTERRUPTION when barge-in disabled (speakers), START_OF_ACTIVITY_INTERRUPTS when enabled
    live = GeminiLiveService(credential_store=_NoopCredStore(), audio_manager=AudioManager())
    from google.genai import types as genai_types

    cfg_speaker = live._build_config("Aoede", "test", [], voice_barge_in_enabled=False)
    assert cfg_speaker.realtime_input_config.activity_handling == genai_types.ActivityHandling.NO_INTERRUPTION

    cfg_headphone = live._build_config("Aoede", "test", [], voice_barge_in_enabled=True)
    assert cfg_headphone.realtime_input_config.activity_handling == genai_types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS

    # 3. VoiceController drops late capture results arriving while TTS is actively speaking
    settings = load_settings()
    vc = VoiceController(settings=settings, audio_manager=AudioManager(), stt_service=SpeechToTextService(settings.models_dir))
    vc._voice_mode = True
    vc.audio_state.enter_speaking()
    emitted: list[str] = []
    vc.continuous_utterance_ready.connect(emitted.append)
    vc._on_capture_finished(SpeechRecognitionResult(True, "echo of orbit speaking", provider="vosk"), False, False)
    assert emitted == []
    vc.shutdown()
