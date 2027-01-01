"""Automated regression tests for ORBIT AI Part 7.5: Real Desktop Execution Reliability & Voice Command Accuracy."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from config.settings import load_settings
from core.app_controller import AppController
from core.event_manager import EventManager
from database.db_manager import DatabaseManager
from services.desktop_automation_service import (
    ActionStatus,
    DesktopAutomationService,
    WindowSummary,
)
from services.intent_detector import IntentDetector, IntentType
from services.memory_manager import MemoryManager
from services.permission_service import ToolPermissionPolicy, is_restricted_operation
from services.quick_actions_service import QuickActionsService
from services.speech_to_text import (
    correct_domain_entities,
    extract_dictated_mobile_number,
    is_unclear_or_non_command_speech,
)
from services.terminal_project_service import TerminalProjectService
from services.tool_registry import ToolRegistry


class _Part75ChromeDriver:
    """Stateful desktop simulation covering Chrome, YouTube Home, localhost errors, and Antigravity."""

    def __init__(self) -> None:
        self.windows: list[WindowSummary] = [
            WindowSummary(handle=301, title="QuickFixe - Google Chrome", process_name="chrome.exe"),
            WindowSummary(handle=302, title="ORBIT-AI - Antigravity", process_name="Antigravity.exe", is_minimized=True),
        ]
        self.active_title = "QuickFixe - Google Chrome"
        self.tabs: list[dict[str, object]] = [
            {"window_handle": 301, "window_index": 1, "tab_index": 1, "title": "QuickFixe", "active": True, "url": "http://localhost:5173"},
        ]
        self.shortcuts: list[str] = []
        self.clicked: list[str] = []
        self.typed: list[str] = []
        self.window_texts: list[str] = ["Welcome to QuickFixe"]
        self.focus_calls: list[str] = []
        self.foreground_ok = True

    def list_windows(self) -> list[WindowSummary]:
        return list(self.windows)

    def focus_window(self, query: str) -> WindowSummary | None:
        self.focus_calls.append(query)
        ql = query.lower()
        for idx, win in enumerate(self.windows):
            if ql in win.title.lower() or ql in win.process_name.lower() or (
                ql == "chrome" and win.process_name.lower() == "chrome.exe"
            ):
                updated = WindowSummary(
                    handle=win.handle,
                    title=win.title,
                    class_name=win.class_name,
                    pid=win.pid,
                    process_name=win.process_name,
                    is_minimized=False,
                    width=win.width,
                    height=win.height,
                )
                self.windows[idx] = updated
                self.active_title = updated.title
                return updated
        return None

    def verify_foreground(self, _query: str) -> bool:
        return self.foreground_ok

    def get_active_window_title(self) -> str:
        return self.active_title

    def inspect_chrome_tabs(self) -> list[dict[str, object]]:
        return list(self.tabs)

    def inspect_cdp_tabs(self, port: int = 9222) -> list[dict[str, object]]:
        return []

    def inspect_window_texts(self, _query: str) -> list[str]:
        return list(self.window_texts)

    def send_shortcut(self, shortcut: str) -> tuple[bool, str]:
        self.shortcuts.append(shortcut)
        if shortcut == "ctrl+t":
            for t in self.tabs:
                t["active"] = False
            self.tabs.append(
                {"window_handle": 301, "window_index": 1, "tab_index": len(self.tabs) + 1, "title": "New Tab", "active": True, "url": ""}
            )
            self.active_title = "New Tab - Google Chrome"
        return True, shortcut

    def send_unicode_text(self, text: str, press_enter: bool = False) -> tuple[bool, str]:
        self.typed.append(text)
        if text.startswith("http"):
            if "youtube.com" in text:
                self.active_title = "YouTube - Google Chrome"
            elif "localhost" in text:
                self.active_title = "localhost:5173 - Google Chrome"
            if self.tabs:
                self.tabs[-1]["url"] = text
                self.tabs[-1]["title"] = self.active_title.replace(" - Google Chrome", "")
        return True, text

    def find_control_center(self, *_args: object) -> tuple[int, int, str] | None:
        return None

    def find_and_click(self, window_query: str, control_name: str, control_type: str = "") -> tuple[bool, str]:
        self.clicked.append(f"{window_query}:{control_name}")
        return True, f"Clicked '{control_name}' in '{window_query}'."

    def find_and_type_detailed(
        self,
        window_query: str,
        text: str,
        control_name: str = "",
        control_type: str = "",
        replace_existing: bool = False,
        press_enter: bool = False,
    ) -> dict[str, object]:
        self.typed.append(text)
        return {
            "success": True,
            "action_status": ActionStatus.SUCCESS_VERIFIED.value,
            "browser_opened": True,
            "website_loaded": True,
            "login_required": False,
            "input_located": True,
            "text_entered": True,
            "text_verified": True,
            "sent": False,
            "control": control_name or "Selected Field",
            "window_title": window_query,
            "readback_preview": text,
            "message": f"Entered '{text}' into '{control_name or 'Selected Field'}' in '{window_query}' and verified readback.",
        }


def test_1_to_7_chrome_tabs_refresh_search_and_youtube_home_distinction(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    driver = _Part75ChromeDriver()
    qa = QuickActionsService(tmp_path)
    auto = DesktopAutomationService(qa, driver=driver)
    db = DatabaseManager(tmp_path / "chrome.sqlite")
    db.initialize()
    reg = ToolRegistry(qa, MemoryManager(db), desktop_automation=auto)
    ctrl = AppController(settings=load_settings(tmp_path), db_manager=db, event_manager=EventManager())

    # 1. Existing Chrome window activation
    act_chrome = auto.activate_application("Chrome")
    assert act_chrome.success is True
    assert act_chrome.resolved_status == ActionStatus.SUCCESS_VERIFIED

    # 2. Open a new tab WITHOUT URL ("open a new tab") -> uses Ctrl+T, preserves current tab, waits
    assert ctrl._try_match_local_command("open a new tab") == ("browser_tabs", {"action": "open_new_tab", "url": ""})
    new_tab = reg.execute_tool("browser_tabs", {"action": "open_new_tab", "url": ""})
    assert new_tab.success is True
    assert new_tab.details["action_status"] == ActionStatus.SUCCESS_VERIFIED.value
    assert new_tab.details["waiting_for_instruction"] is True
    assert "ctrl+t" in driver.shortcuts
    assert len(driver.tabs) == 2

    # 3. Navigate URL
    nav = reg.execute_tool("desktop_interact", {"window_title": "Chrome", "action": "navigate", "url": "https://example.com"})
    assert nav.success is True

    # 4. Google search routing
    assert ctrl._try_match_local_command("Search Google for QuickFixe onboarding") == (
        "web_search",
        {"query": "QuickFixe onboarding"},
    )

    # 5 & 6. "Open YouTube" vs "Click YouTube Home" must map to distinct actions!
    open_yt = ctrl._try_match_local_command("open YouTube")
    click_yt_home = ctrl._try_match_local_command("click the YouTube Home button")
    assert open_yt == ("desktop_interact", {"window_title": "Chrome", "action": "navigate", "url": "https://www.youtube.com"})
    assert click_yt_home == ("desktop_interact", {"window_title": "Chrome", "action": "click", "control_name": "YouTube Home"})

    click_res = reg.execute_tool("desktop_interact", click_yt_home[1])
    assert click_res.success is True
    assert click_res.details["action_status"] == ActionStatus.SUCCESS_VERIFIED.value
    assert any("YouTube Home" in c for c in driver.clicked)

    # 7. Current-page refresh preserves active tab and sends ctrl+r
    assert ctrl._try_match_local_command("refresh the page") == ("browser_tabs", {"action": "refresh"})
    tabs_before = len(driver.tabs)
    ref_res = reg.execute_tool("browser_tabs", {"action": "refresh"})
    assert ref_res.success is True
    assert ref_res.details["action_status"] == ActionStatus.SUCCESS_VERIFIED.value
    assert "ctrl+r" in driver.shortcuts
    assert len(driver.tabs) == tabs_before

    app.processEvents()
    ctrl.shutdown()


def test_8_9_18_antigravity_activation_selected_field_typing_and_no_duplicate(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    driver = _Part75ChromeDriver()
    qa = QuickActionsService(tmp_path)
    auto = DesktopAutomationService(qa, driver=driver)
    db = DatabaseManager(tmp_path / "anti.sqlite")
    db.initialize()
    ctrl = AppController(settings=load_settings(tmp_path), db_manager=db, event_manager=EventManager())

    # 8 & 18. Activate existing Antigravity window without launching duplicate instance
    fake_proc = [{"pid": 888, "process_name": "Antigravity.exe"}]
    with patch("services.desktop_automation_service.find_running_processes", return_value=fake_proc):
        res_ag = auto.launch_application("Antigravity")
        assert res_ag.success is True
        assert res_ag.details["already_running"] is True
        assert res_ag.details["launched_new"] is False
        assert res_ag.resolved_status == ActionStatus.SUCCESS_VERIFIED

        # Honest failure if Windows blocks foreground activation
        driver.foreground_ok = False
        res_blocked = auto.activate_application("Antigravity")
        assert res_blocked.success is False
        assert res_blocked.resolved_status == ActionStatus.ACTION_SENT_NOT_VERIFIED

    # 9. Selected-field typing command routes cleanly to selected field / Antigravity
    driver.foreground_ok = True
    cmd = ctrl._try_match_local_command("type Hello Prasad into the selected field")
    assert cmd == (
        "desktop_interact",
        {"window_title": "", "action": "type", "control_name": "selected field", "text": "Hello Prasad", "press_enter": False},
    )
    auto._update_target_context(driver.windows[1], app_name="Antigravity")
    type_res = auto.interact(**cmd[1])  # type: ignore[arg-type]
    assert type_res.success is True
    assert type_res.resolved_status == ActionStatus.SUCCESS_VERIFIED
    assert "Hello Prasad" in driver.typed

    app.processEvents()
    ctrl.shutdown()


def test_10_to_12_quickfixe_port_detection_reuse_and_localhost_honesty(tmp_path: Path) -> None:
    # 10 & 11. QuickFixe port detection from scripts/dev-app.mjs + reuse already-running local HTTP server
    proj = tmp_path / "QuickFixe"
    (proj / "scripts").mkdir(parents=True)
    (proj / "package.json").write_text(json.dumps({"name": "quickfixe", "scripts": {"dev": "node scripts/dev-app.mjs"}}), encoding="utf-8")

    # Spin up real localhost HTTP server on an ephemeral port and reference that exact port in scripts/dev-app.mjs
    class _OkHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            body = b"<html><title>QuickFixe</title><body>QuickFixe App</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: object) -> None:
            return

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _OkHandler)
    real_port = httpd.server_address[1]
    srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    srv_thread.start()

    try:
        (proj / "scripts" / "dev-app.mjs").write_text(f"const PORT = {real_port};\nhttpServer.listen(PORT);\n", encoding="utf-8")
        spawned: list[object] = []
        tps = TerminalProjectService(
            extra_search_roots=[tmp_path],
            process_spawner=lambda *a, **kw: spawned.append((a, kw)) or SimpleNamespace(pid=777, poll=lambda: None),
        )
        spec = tps.detect_project_startup(proj)
        assert spec is not None and spec.port_hint == real_port

        # Reuses existing running HTTP server instead of spawning a duplicate terminal!
        res_reuse = tps.run_project("QuickFixe", wait_sec=1.0)
        assert res_reuse.success is True
        assert res_reuse.details["already_running"] is True
        assert res_reuse.details["port"] == real_port
        assert res_reuse.details["url"] == f"http://localhost:{real_port}"
        assert res_reuse.details["action_status"] == "SUCCESS_VERIFIED"
        assert spawned == []

        # Stop server cleanly and verify port not open triggers real terminal launch without faking SUCCESS_VERIFIED
    finally:
        httpd.shutdown()
        httpd.server_close()

    with patch("services.terminal_project_service._probe_local_port", return_value=False), patch.object(
        TerminalProjectService, "_find_running_project_processes", return_value=[]
    ):
        res_launch = tps.run_project("QuickFixe", wait_sec=0.6)
    assert res_launch.success is True
    assert res_launch.details["already_running"] is False
    assert res_launch.details["action_status"] == "ACTION_SENT_NOT_VERIFIED"
    assert len(spawned) == 1

    # 12. Chrome localhost navigation honors ERR_CONNECTION_REFUSED honestly
    driver = _Part75ChromeDriver()
    driver.window_texts = ["This site can’t be reached", "localhost refused to connect.", "ERR_CONNECTION_REFUSED"]
    auto = DesktopAutomationService(QuickActionsService(tmp_path), driver=driver)
    nav_err = auto.navigate_browser("http://localhost:5173", use_chrome=True, wait_for_load=True, timeout_sec=1.0)
    assert nav_err.success is False
    assert nav_err.details["connection_error"] is True
    assert nav_err.resolved_status == ActionStatus.ACTION_FAILED


def test_13_to_17_mobile_field_que_no_safety_and_accidental_click_prevention(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    driver = _Part75ChromeDriver()
    qa = QuickActionsService(tmp_path)
    auto = DesktopAutomationService(qa, driver=driver)
    db = DatabaseManager(tmp_path / "safety.sqlite")
    db.initialize()
    ctrl = AppController(settings=load_settings(tmp_path), db_manager=db, event_manager=EventManager())

    # 13 & 14. Customer login mobile field finding & digits entry (never invents number, never clicks Continue)
    find_cmd = ctrl._try_match_local_command("Find the customer login mobile number field")
    assert find_cmd == ("ui_inspect", {"action": "find", "window_title": "Chrome", "control_type": "EditControl", "name": "mobile"})
    assert extract_dictated_mobile_number("my number is 98765 43210") == "9876543210"
    assert extract_dictated_mobile_number("open mobile field") == ""  # Never invents digits!

    type_mobile_cmd = ctrl._try_match_local_command("type 9876543210 into the mobile number field")
    assert type_mobile_cmd == (
        "desktop_interact",
        {"window_title": "Chrome", "action": "type", "control_name": "mobile", "text": "9876543210", "press_enter": False},
    )
    m_res = auto.interact(**type_mobile_cmd[1])  # type: ignore[arg-type]
    assert m_res.success is True
    assert m_res.details["sent"] is False
    assert m_res.resolved_status == ActionStatus.SUCCESS_VERIFIED

    # 15 & 16. Ambiguous "Qué no" speech safety + Continue click protection
    is_unc, prompt = is_unclear_or_non_command_speech("Qué no")
    assert is_unc is True
    assert "repeat" in prompt.lower()

    corr = correct_domain_entities("Qué no")
    assert corr.needs_clarification is True

    intent = IntentDetector().analyze("Qué no")
    assert intent.intent == IntentType.UNKNOWN
    assert intent.requires_tool is False
    assert intent.suggested_tools == ()

    # Even with Session Desktop Control active, clicking "Continue" / "Submit" / "Send OTP" / "Pay" is ALWAYS restricted!
    pol = ToolPermissionPolicy()
    pol.grant_session_desktop_control()
    assert pol.evaluate("desktop_interact", known_tool=True, arguments={"window_title": "Chrome", "action": "scroll", "direction": "down"}).needs_confirmation is False
    for dangerous_btn in ("Continue", "Submit", "Send OTP", "Pay Now"):
        assert is_restricted_operation("desktop_interact", {"action": "click", "control_name": dangerous_btn}) is True
        dec = pol.evaluate("desktop_interact", known_tool=True, arguments={"window_title": "Chrome", "action": "click", "control_name": dangerous_btn})
        assert dec.restricted is True
        assert dec.needs_confirmation is True

    # Live Gemini tool safety blocks "desktop_interact(click, Continue)" when last utterance was "Qué no"
    submitted: list[tuple[str, dict[str, object]]] = []
    ctrl.gemini_live = SimpleNamespace(
        is_active=True,
        submit_tool_result=lambda cid, payload: submitted.append((cid, dict(payload))),
        stop_session=lambda *_args, **_kw: None,
    )
    ctrl._on_live_user_transcript("Qué no")
    ctrl._on_live_tool_requested("call-que-no", "desktop_interact", {"window_title": "Chrome", "action": "click", "control_name": "Continue"})
    assert submitted and submitted[0][0] == "call-que-no"
    assert submitted[0][1]["success"] is False
    assert submitted[0][1]["action_status"] == "PERMISSION_DENIED"
    assert "Qué no" in str(submitted[0][1]["error"])

    # 17. AppController also stops "Qué no" locally with clarification instead of calling tools/AI
    replies: list[str] = []
    ctrl.events.conversation_updated.connect(lambda msg: replies.append(msg["content"]) if msg.get("role") == "orbit" else None)
    assert ctrl.submit_command("Qué no", source="voice") is True
    app.processEvents()
    assert replies and "unclear" in replies[-1].lower()

    ctrl.shutdown()
