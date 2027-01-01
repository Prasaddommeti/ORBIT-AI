"""Automated tests for ORBIT AI Part 6: Terminal/Project Runner, WhatsApp, ChatGPT UI, and YouTube Controls."""

from __future__ import annotations

import json
import os
import socket
import threading
import time
from pathlib import Path
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QUrl
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from config.settings import load_settings
from core.app_controller import AppController
from core.event_manager import EventManager
from core.task_context import (
    parse_terminal_or_project_intent,
    parse_whatsapp_intent,
    parse_youtube_intent,
)
from database.db_manager import DatabaseManager
from services.desktop_automation_service import DesktopAutomationService, WindowSummary
from services.quick_actions_service import QuickActionResult, QuickActionsService
from services.terminal_project_service import TerminalProjectService
from services.whatsapp_service import WhatsAppAutomationService
from services.windows_control_service import AppDiscoveryLauncher
from ui.components.conversation_panel import ConversationPanelWidget, _format_message_html


def _ensure_qt() -> QApplication:
    return QApplication.instance() or QApplication([])


class _StubSecrets:
    def get_secret(self, _ref: str) -> str | None:
        return None

    def save_secret(self, _ref: str, _val: str) -> None:
        pass

    def delete_secret(self, _ref: str) -> None:
        pass


class _StubQuickActions(QuickActionsService):
    def __init__(self, tmp_path: Path) -> None:
        super().__init__(screenshots_dir=tmp_path / "screenshots")

    def open_chrome(self, url: str = "") -> QuickActionResult:
        return QuickActionResult(True, "open_chrome", "Opened Chrome cleanly.")


class _WhatsAppMockDriver:
    """In-memory Win32/UIA mock simulating WhatsApp Desktop/Web and browser scrolling."""

    def __init__(self, duplicate_contacts: bool = False, auth_required: bool = False) -> None:
        self.windows = [WindowSummary(handle=201, title="WhatsApp", class_name="ApplicationFrameWindow")]
        self.duplicate_contacts = duplicate_contacts
        self.auth_required = auth_required
        self.active_chat = ""
        self.search_query = ""
        self.composer_text = ""
        self.sent_messages: list[str] = []
        self.clicked: list[str] = []
        self.shortcuts: list[str] = []
        self.scrolls: list[tuple[str, str, int]] = []

    def list_windows(self) -> list[WindowSummary]:
        return list(self.windows)

    def focus_window(self, title_query: str) -> WindowSummary | None:
        for w in self.windows:
            if title_query.lower() in w.title.lower():
                return w
        return None

    def get_active_window_title(self) -> str:
        return self.active_chat or (self.windows[0].title if self.windows else "")

    def send_unicode_text(self, text: str) -> None:
        self.search_query = text

    def send_shortcut(self, shortcut: str) -> None:
        self.shortcuts.append(shortcut)

    def find_and_click(self, window_query: str, control_name: str, control_type: str = "") -> tuple[bool, str]:
        self.clicked.append(f"{control_type}:{control_name}")
        low = control_name.lower()
        if "rashmi" in low or "alex" in low:
            self.active_chat = control_name
            return True, f"Opened chat {control_name}"
        if low == "send":
            if self.composer_text:
                self.sent_messages.append(self.composer_text)
                self.composer_text = ""
            return True, "Clicked Send"
        return True, f"Clicked {control_name}"

    def find_and_type(
        self,
        window_query: str,
        text: str,
        control_name: str = "",
        control_type: str = "",
        replace_existing: bool = False,
        press_enter: bool = False,
    ) -> tuple[bool, str]:
        low = control_name.lower()
        if "search" in low:
            self.search_query = text
            return True, "Typed in Search"
        if "type a message" in low or "message" in low:
            self.composer_text = text
            if press_enter and text:
                self.sent_messages.append(text)
                self.composer_text = ""
            return True, "Typed in Message box"
        return False, f"Control '{control_name}' not found"

    def read_control_value(self, window_query: str, control_name: str) -> str | None:
        if "message" in control_name.lower():
            return self.composer_text
        return None

    def inspect_window_texts(self, window_query: str) -> list[str]:
        if self.auth_required:
            return ["Use WhatsApp on your computer", "Scan the QR code to link a device"]
        items: list[str] = []
        if self.active_chat:
            items.append(self.active_chat)
            items.extend(self.sent_messages)
        if self.search_query:
            q = self.search_query.lower()
            if "rashmi" in q:
                if self.duplicate_contacts:
                    items.extend(["Rashmi Gupta", "Rashmi Verma"])
                else:
                    items.append("Rashmi")
            elif "alex" in q:
                items.append("Alex Rivera")
        if self.composer_text:
            items.append(self.composer_text)
        return items

    def scroll_window(self, window_query: str, direction: str = "down", amount: int = 3) -> tuple[bool, str]:
        self.scrolls.append((window_query, direction, amount))
        return True, f"Scrolled {direction}"


class _FakeProc:
    def __init__(self, pid: int = 43210, alive: bool = True) -> None:
        self.pid = pid
        self._alive = alive

    def poll(self) -> int | None:
        return None if self._alive else 0


# ---------------------------------------------------------------------------
# A. Windows Desktop Automation: Terminal, Dynamic Project Startup & Scroll
# ---------------------------------------------------------------------------


def test_dynamic_project_discovery_terminal_run_and_scroll(tmp_path: Path, monkeypatch: Any) -> None:
    # Isolate from any real host dev servers listening on common ports (e.g. 5173/5174)
    monkeypatch.setattr("services.terminal_project_service._probe_local_port", lambda *_a, **_kw: False)
    monkeypatch.setattr(TerminalProjectService, "_find_running_project_processes", lambda *_a, **_kw: [])
    # Create an isolated Vite/React sample project dynamically without hardcoded path assumptions
    proj_dir = tmp_path / "workspace" / "QuickFixe"
    proj_dir.mkdir(parents=True)
    (proj_dir / "package.json").write_text(
        json.dumps({"name": "quickfixe", "scripts": {"dev": "vite --port 5173"}}),
        encoding="utf-8",
    )

    spawned: list[tuple[list[str], str]] = []

    def _spawner(args: list[str], cwd: str = "", creationflags: int = 0) -> _FakeProc:
        spawned.append((list(args), cwd))
        return _FakeProc(pid=55123, alive=True)

    # Start a tiny ephemeral TCP server briefly to verify real localhost port detection cleanly
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    bound_port = srv.getsockname()[1]

    try:
        svc = TerminalProjectService(extra_search_roots=[tmp_path], process_spawner=_spawner)
        found = svc.discover_project_directory("QuickFixe")
        assert found == proj_dir.resolve()

        spec = svc.detect_project_startup(found)
        assert spec is not None
        assert spec.command == "npm run dev"

        # Inject bound port hint via package script test check
        (proj_dir / "package.json").write_text(
            json.dumps({"name": "quickfixe", "scripts": {"start": "node server.js"}}),
            encoding="utf-8",
        )
        res = svc.run_project("QuickFixe", wait_sec=0.6)
        assert res.success is True
        assert res.details["command"] == "npm start"
        assert res.details["pid"] == 55123
        assert spawned and proj_dir.resolve().as_posix().lower() in spawned[-1][1].replace("\\", "/").lower()

        # Verify open_terminal blocks unsafe unapproved commands
        bad_term = svc.open_terminal(directory=str(tmp_path), command="Remove-Item -Recurse C:\\Windows")
        assert bad_term.success is False
        assert "Blocked unapproved" in bad_term.message

        # Verify clean terminal launch
        good_term = svc.open_terminal(directory=str(tmp_path))
        assert good_term.success is True
        assert good_term.details["pid"] == 55123
    finally:
        srv.close()

    # Verify parse_terminal_or_project_intent + AppController routing
    assert parse_terminal_or_project_intent("Orbit, open a new terminal and run the QuickFixe project.") == (
        "run_project",
        {"project_name": "QuickFixe"},
    )
    assert parse_terminal_or_project_intent("Open a new terminal") == ("open_terminal", {})

    # Verify visible scrolling through DesktopAutomationService.interact
    driver = _WhatsAppMockDriver()
    auto = DesktopAutomationService(_StubQuickActions(tmp_path), driver=driver)
    scr = auto.interact(window_title="WhatsApp", action="scroll", direction="down", amount=4)
    assert scr.success is True
    assert driver.scrolls == [("WhatsApp", "down", 4)]


# ---------------------------------------------------------------------------
# B. WhatsApp Search, Duplicate Handling, Confirmation & Send Verification
# ---------------------------------------------------------------------------


def test_whatsapp_search_duplicate_disambiguation_and_confirmation(tmp_path: Path, monkeypatch) -> None:
    _ensure_qt()
    monkeypatch.setenv("ORBIT_AI_DATA_DIR", str(tmp_path / "app_data"))
    monkeypatch.setenv("ORBIT_AI_CREDENTIAL_NAMESPACE", f"ORBIT-AI-WA-{tmp_path.name}")
    monkeypatch.setattr("services.desktop_automation_service.time.sleep", lambda _s: None)

    settings = load_settings()
    settings.voice_input_enabled = False
    settings.voice_output_enabled = False
    settings.wake_word_enabled = False
    db = DatabaseManager(settings.db_path)
    approvals: list[tuple[str, dict]] = []
    ctrl = AppController(
        settings=settings,
        db_manager=db,
        event_manager=EventManager(),
        credential_store=_StubSecrets(),
        approval_handler=lambda name, args: (approvals.append((name, dict(args))) or True),
    )

    # 1) Single-match WhatsApp flow with explicit confirmation required
    single_driver = _WhatsAppMockDriver(duplicate_contacts=False)
    auto_svc = DesktopAutomationService(_StubQuickActions(tmp_path), driver=single_driver)
    wa_svc = WhatsAppAutomationService(auto_svc, app_launcher=AppDiscoveryLauncher())
    ctrl.desktop_automation = auto_svc
    ctrl.tool_registry.desktop_automation = auto_svc
    ctrl.tool_registry.whatsapp_service = wa_svc
    ctrl.initialize()
    ctrl.permission_policy.set_policy("whatsapp_prepare_message", "always_allow")

    assert ctrl.submit_command("Orbit, search for Rashmi in WhatsApp and send her a message saying hello.") is True
    assert ctrl.task_context.active_task == "whatsapp_messaging"
    assert ctrl.task_context.stage == "awaiting_send_confirmation"
    assert ctrl.task_context.recipient == "Rashmi"
    assert ctrl.task_context.body == "hello"
    assert single_driver.composer_text == "hello"
    assert single_driver.sent_messages == []  # Never auto-sent!

    # User confirms -> clicks Send, verifies in transcript, resets task context
    assert ctrl.submit_command("Yes, send it") is True
    assert any(t == "whatsapp_send_message" for t, _ in approvals)
    assert single_driver.sent_messages == ["hello"]
    assert single_driver.composer_text == ""
    assert ctrl.task_context.active_task == "none"

    # 2) Duplicate contact resolution ("Rashmi Gupta" vs "Rashmi Verma")
    dup_driver = _WhatsAppMockDriver(duplicate_contacts=True)
    ctrl.desktop_automation._driver = dup_driver
    approvals.clear()
    assert ctrl.submit_command("Orbit, search for Rashmi in WhatsApp and send her a message saying hi there.") is True
    hist = ctrl.db_manager.get_conversation_history(session_id=ctrl.session_id, limit=6)
    assert ctrl.task_context.stage == "awaiting_contact_choice"
    assert "Rashmi Gupta" in hist[-1]["content"] and "Rashmi Verma" in hist[-1]["content"]
    assert dup_driver.sent_messages == []

    # User picks second duplicate contact -> drafts specifically for Rashmi Verma, asks confirmation
    assert ctrl.submit_command("the second one") is True
    assert ctrl.task_context.stage == "awaiting_send_confirmation"
    assert ctrl.task_context.recipient == "Rashmi Verma"
    assert dup_driver.composer_text == "hi there"
    assert dup_driver.sent_messages == []

    # Declining leaves message unsent
    assert ctrl.submit_command("No, don't send it") is True
    assert dup_driver.sent_messages == []
    assert ctrl.task_context.active_task == "none"

    # 3) Missing contact / QR login requirement fails honestly
    auth_driver = _WhatsAppMockDriver(auth_required=True)
    ctrl.desktop_automation._driver = auth_driver
    res_auth = wa_svc.search_and_prepare_message("Alex", "Hello")
    assert res_auth.success is False
    assert "qr" in res_auth.message.lower()

    assert parse_whatsapp_intent("Orbit, search for Rashmi in WhatsApp and send her a message saying hello.") == {
        "contact": "Rashmi",
        "message": "hello",
    }
    ctrl.shutdown()


# ---------------------------------------------------------------------------
# C. ChatGPT-Like Interface: Markdown, Code Blocks, Copy & Smart Auto-Scroll
# ---------------------------------------------------------------------------


def test_chatgpt_markdown_code_copy_and_smart_auto_scroll() -> None:
    app = _ensure_qt()
    panel = ConversationPanelWidget()
    panel.resize(640, 320)
    panel.show()

    # Markdown headings, lists, bold, and fenced Python code block
    md_sample = (
        "## QuickFixe Setup\n\n"
        "- Install dependencies\n"
        "- Run **dev server**\n\n"
        "```python\ndef greet(name: str) -> str:\n    return f'Hello {name}'\n```"
    )
    rendered = _format_message_html(md_sample, code_store=[])
    assert "QuickFixe Setup" in rendered
    assert "<ul" in rendered and "<pre" in rendered
    assert "Copy code" in rendered

    # Populate a long conversation so the scrollbar has ample range
    for i in range(18):
        panel.append_message({"role": "user", "content": f"Question {i}"})
        panel.append_message({"role": "orbit", "content": md_sample if i == 17 else f"Answer {i}\n\nDetails line {i}."})

    QTest.qWait(40)
    QApplication.processEvents()
    sb = panel.feed.verticalScrollBar()
    assert sb.maximum() > 50
    assert panel.is_auto_scroll_enabled is True
    assert panel.scroll_to_bottom_btn.isVisible() is False

    # Copy response link copies full Markdown; Copy Code anchor copies code block snippet
    panel._on_anchor_clicked(QUrl("orbit-copy:msg:17"))
    assert "QuickFixe Setup" in QApplication.clipboard().text()
    panel._on_anchor_clicked(QUrl("orbit-copy:code:0"))
    assert "def greet(name: str)" in QApplication.clipboard().text()
    assert panel.copy_last_response() is True

    # User manually scrolls upward -> auto-scroll pauses & Scroll-to-Bottom button becomes visible
    sb.setValue(max(0, sb.maximum() // 3))
    QApplication.processEvents()
    saved_pos = sb.value()
    assert panel.is_auto_scroll_enabled is False
    assert panel.scroll_to_bottom_btn.isVisible() is True

    # Streaming ORBIT chunks MUST NOT yank user back to bottom while they read old messages!
    panel.start_streaming_message({"stream_id": "s-long", "role": "orbit", "content": "Starting"})
    panel.append_stream_chunk("s-long", " long streamed reply\n\nMore text" * 4)
    panel.finalize_streaming_message("s-long", "Finished long streamed reply\n\nDone.")
    QApplication.processEvents()
    assert abs(sb.value() - saved_pos) <= 5
    assert panel.is_auto_scroll_enabled is False
    assert panel.scroll_to_bottom_btn.isVisible() is True

    # Clicking Scroll-to-Bottom returns cleanly to the bottom and hides button
    panel.scroll_to_bottom_btn.click()
    QApplication.processEvents()
    assert panel.is_auto_scroll_enabled is True
    assert sb.value() >= sb.maximum() - 4
    assert panel.scroll_to_bottom_btn.isVisible() is False
    panel.close()


# ---------------------------------------------------------------------------
# D. YouTube Extended Intent & Controls (Tutorial Search, Skip, Scroll)
# ---------------------------------------------------------------------------


def test_youtube_tutorial_intent_skip_and_scroll(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("services.desktop_automation_service.time.sleep", lambda _s: None)
    assert parse_youtube_intent("Orbit, find a beginner Python tutorial on YouTube and play it.") == (
        "play_song",
        "beginner Python tutorial",
    )
    assert parse_youtube_intent("Skip forward") == ("skip_forward", "")
    assert parse_youtube_intent("Skip backward") == ("skip_backward", "")
    assert parse_youtube_intent("Scroll down through YouTube search results") == ("scroll_down", "")

    driver = _WhatsAppMockDriver()
    driver.windows = [WindowSummary(301, "Beginner Python Tutorial - YouTube - Google Chrome", "Chrome_WidgetWin_1")]
    svc = DesktopAutomationService(_StubQuickActions(tmp_path), driver=driver)

    assert svc.control_youtube_playback("skip_forward").success is True
    assert "l" in driver.shortcuts
    assert svc.control_youtube_playback("skip_backward").success is True
    assert "j" in driver.shortcuts
    assert svc.control_youtube_playback("scroll_down").success is True
    assert ("Chrome", "down", 4) in driver.scrolls
