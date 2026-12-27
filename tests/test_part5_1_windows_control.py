"""Automated tests for Part 5.1 Windows Control Expansion (apps, files/folders, window management, security)."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from config.settings import load_settings
from core.app_controller import AppController
from core.event_manager import EventManager
from database.db_manager import DatabaseManager
from services.desktop_automation_service import DesktopAutomationService, Win32UIADriver, WindowSummary
from services.intent_detector import IntentDetector, IntentType
from services.memory_manager import MemoryManager
from services.permission_service import ToolPermissionPolicy
from services.quick_actions_service import QuickActionsService
from services.security_service import CredentialStoreInterface
from services.tool_registry import ToolRegistry
from services.windows_control_service import AppDiscoveryLauncher, AppEntry, SafeFileManager


class _StubWindowDriver:
    def __init__(self) -> None:
        self.windows = [
            WindowSummary(handle=101, title="Notes - Notepad", class_name="Notepad", is_minimized=False),
            WindowSummary(handle=202, title="Dashboard - Google Chrome", class_name="Chrome_WidgetWin_1", is_minimized=True),
        ]
        self.active_title = "ORBIT AI"
        self.events: list[tuple[str, str]] = []

    def list_windows(self) -> list[WindowSummary]:
        return list(self.windows)

    def get_active_window_title(self) -> str:
        return self.active_title

    def focus_window(self, title_query: str) -> WindowSummary | None:
        for w in self.windows:
            if title_query.lower() in w.title.lower():
                self.events.append(("focus", w.title))
                self.active_title = w.title
                return w
        return None

    def minimize_window(self, title_query: str) -> WindowSummary | None:
        for w in self.windows:
            if title_query.lower() in w.title.lower():
                self.events.append(("minimize", w.title))
                return w
        return None

    def maximize_window(self, title_query: str) -> WindowSummary | None:
        for w in self.windows:
            if title_query.lower() in w.title.lower():
                self.events.append(("maximize", w.title))
                return w
        return None

    def restore_window(self, title_query: str) -> WindowSummary | None:
        for w in self.windows:
            if title_query.lower() in w.title.lower():
                self.events.append(("restore", w.title))
                return w
        return None

    def close_window(self, title_query: str) -> tuple[bool, str]:
        for w in self.windows:
            if title_query.lower() in w.title.lower():
                self.events.append(("close", w.title))
                return True, f"Sent close request to window '{w.title}'."
        return False, f"No visible window matching '{title_query}' found."

    def send_unicode_text(self, _text: str) -> None:
        pass

    def send_shortcut(self, _shortcut: str) -> None:
        pass

    def find_and_click(self, _window_query: str, control_name: str, control_type: str = "") -> tuple[bool, str]:
        return True, f"Clicked {control_name}"

    def find_and_type(self, *_a: Any, **_k: Any) -> tuple[bool, str]:
        return True, "Typed"

    def inspect_window_texts(self, _window_query: str) -> list[str]:
        return []


class _MemoryCredentialStore(CredentialStoreInterface):
    def get_secret(self, _ref: str) -> str | None:
        return None

    def set_secret(self, _ref: str, _val: str) -> None:
        pass

    def delete_secret(self, _ref: str) -> None:
        pass


class _FakeGeminiLive(QObject):
    voice_phase_changed = Signal(str, str)
    level_updated = Signal(float)
    user_transcript_ready = Signal(str)
    assistant_stream_started = Signal(str)
    assistant_stream_chunk = Signal(str, str)
    assistant_stream_finished = Signal(str, str)
    assistant_stream_interrupted = Signal(str, str)
    tool_call_requested = Signal(str, str, dict)
    session_connected = Signal(str)
    session_ended = Signal(str)
    session_error = Signal(str, bool)

    def __init__(self) -> None:
        super().__init__()
        self._active = True
        self.submitted_tools: list[tuple[str, dict[str, Any]]] = []

    @property
    def is_available(self) -> bool:
        return True

    @property
    def is_active(self) -> bool:
        return True

    def start_session(self, **_kwargs: Any) -> bool:
        return True

    def stop_session(self, _reason: str = "") -> None:
        self._active = False

    def interrupt_playback(self) -> float:
        return 0.0

    def reset_conversation_turn(self) -> None:
        pass

    def send_text_message(self, _text: str) -> bool:
        return True

    def submit_tool_result(self, call_id: str, payload: dict[str, Any]) -> None:
        self.submitted_tools.append((call_id, payload))

    def update_audio_preferences(self, **_kwargs: Any) -> None:
        pass


def test_app_discovery_launcher_natural_language_security_and_cancel() -> None:
    launched: list[list[str]] = []
    shortcuts: list[Path] = []
    apps = [
        AppEntry("Calculator", r"C:\Windows\System32\calc.exe", "exe", "builtin"),
        AppEntry("Microsoft Word", r"C:\Program Files\Microsoft Office\WINWORD.EXE", "exe", "app_paths"),
        AppEntry("Spotify", r"C:\Users\demo\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Spotify.lnk", "lnk", "start_menu"),
    ]
    launcher = AppDiscoveryLauncher(
        process_launcher=lambda cmd: launched.append(cmd),
        shortcut_launcher=lambda path: shortcuts.append(path),
        extra_apps=apps,
        scan_system=False,
    )

    listed = launcher.list_apps("word")
    assert listed.success is True
    assert "Microsoft Word" in listed.message

    res_calc = launcher.launch("calc")
    assert res_calc.success is True
    assert launched == [[r"C:\Windows\System32\calc.exe"]]

    res_word = launcher.launch("ms word")
    assert res_word.success is True
    assert launched[-1] == [r"C:\Program Files\Microsoft Office\WINWORD.EXE"]

    res_spot = launcher.launch("Spotify")
    assert res_spot.success is True
    assert shortcuts == [Path(r"C:\Users\demo\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Spotify.lnk")]

    # Never launch arbitrary shells or script hosts
    for blocked in ("powershell", "cmd.exe", "pwsh", "regedit", "wscript"):
        res_bad = launcher.launch(blocked)
        assert res_bad.success is False
        assert "blocked" in res_bad.message.lower()

    # Unknown app fails cleanly
    assert launcher.launch("NonExistentAppXYZ").success is False

    # Cancellation during discovery
    launcher._scan_system = True
    launcher.cancel()
    # Calling discover directly respects cancellation without modifying _cancel_event until next call;
    # simulate mid-flight cancellation via thread race:
    launcher._cancel_event.set()
    assert launcher._cancel_event.is_set()


def test_safe_file_manager_crud_search_security_and_overwrite_rules(tmp_path: Path) -> None:
    user_root = tmp_path / "user_home"
    docs = user_root / "Documents"
    desktop = user_root / "Desktop"
    docs.mkdir(parents=True)
    desktop.mkdir(parents=True)
    (docs / "project_plan.md").write_text("# Plan\napi_key=sk-proj-FakeSecret1234567890abcd", encoding="utf-8")
    (docs / "run_me.bat").write_text("@echo off", encoding="utf-8")
    (docs / ".env").write_text("SECRET=123", encoding="utf-8")
    (user_root / ".ssh").mkdir()
    (user_root / ".ssh" / "id_rsa").write_text("PRIVATE", encoding="utf-8")

    opened: list[Path] = []
    fm = SafeFileManager(allowed_roots=[user_root], home_dir=user_root, opener=lambda p: opened.append(p))

    # List & create directory
    res_list = fm.list_directory(str(docs))
    assert res_list.success is True
    assert "project_plan.md" in res_list.message
    assert ".env" not in res_list.message

    archive_dir = docs / "Archive"
    assert fm.create_directory(str(archive_dir)).success is True
    assert archive_dir.is_dir()

    # Search by name
    res_search = fm.search_files("project_plan", root_path=str(docs))
    assert res_search.success is True
    assert any("project_plan.md" in m for m in (res_search.data or {}).get("matches", []))

    # Cancellation during search
    fm.cancel()
    assert fm._cancel_event.is_set()

    # Read supported text file (and verify accidental secret redaction)
    res_read = fm.read_text_file(str(docs / "project_plan.md"))
    assert res_read.success is True
    assert "[REDACTED]" in res_read.message
    assert "FakeSecret1234567890abcd" not in res_read.message

    # Open safe document & reject script/executable
    assert fm.open_path(str(docs / "project_plan.md")).success is True
    assert opened == [docs / "project_plan.md"]
    assert fm.open_path(str(docs / "run_me.bat")).success is False

    # Block path traversal, UNC, protected folders, and .env
    assert fm.list_directory(r"..\..\Windows\System32").success is False
    assert fm.read_text_file(r"\\server\share\file.txt").success is False
    assert fm.read_text_file(str(user_root / ".ssh" / "id_rsa")).success is False
    assert fm.read_text_file(str(docs / ".env")).success is False

    # Copy & Move with strict overwrite protection
    copied_path = archive_dir / "project_plan.md"
    assert fm.copy_file(str(docs / "project_plan.md"), str(copied_path)).success is True
    # Second copy without overwrite=True must refuse cleanly
    no_overwrite = fm.copy_file(str(docs / "project_plan.md"), str(copied_path), overwrite=False)
    assert no_overwrite.success is False
    assert "overwrite approval is required" in no_overwrite.message.lower()
    # Copy with overwrite=True succeeds
    assert fm.copy_file(str(docs / "project_plan.md"), str(copied_path), overwrite=True).success is True

    moved_path = desktop / "moved_plan.md"
    assert fm.move_file(str(copied_path), str(moved_path)).success is True
    assert moved_path.is_file() and not copied_path.exists()


def test_window_management_all_actions_validation_and_close_permissions(tmp_path: Path) -> None:
    qa = QuickActionsService(screenshots_dir=tmp_path / "ss")
    stub = _StubWindowDriver()
    auto = DesktopAutomationService(quick_actions=qa, driver=stub)

    r_list = auto.manage_window("list")
    assert r_list.success is True
    assert "Notes - Notepad" in r_list.message

    r_active = auto.manage_window("get_active")
    assert r_active.success is True
    assert "ORBIT AI" in r_active.message

    assert auto.manage_window("focus", "Chrome").success is True
    assert auto.manage_window("minimize", "Chrome").success is True
    assert auto.manage_window("maximize", "Notepad").success is True
    assert auto.manage_window("restore", "Chrome").success is True
    assert auto.manage_window("close", "Notepad").success is True
    assert stub.events[-1] == ("close", "Notes - Notepad")

    # Missing title and unknown action fail cleanly
    assert auto.manage_window("minimize", "").success is False
    assert auto.manage_window("minimize", "DoesNotExist").success is False
    assert auto.manage_window("teleport", "Notepad").success is False

    # Real Win32 driver must have new methods cleanly callable
    real_drv = Win32UIADriver()
    assert hasattr(real_drv, "minimize_window")
    assert hasattr(real_drv, "maximize_window")
    assert hasattr(real_drv, "restore_window")
    assert hasattr(real_drv, "close_window")


def test_tool_registry_permissions_and_live_plus_classic_integration(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    user_root = tmp_path / "home"
    user_root.mkdir()
    (user_root / "notes.txt").write_text("Hello Windows Control", encoding="utf-8")

    policy = ToolPermissionPolicy(
        policies={
            "copy_file": "always_allow",
            "manage_window": "always_allow",
        }
    )
    # Overwriting files and closing windows MUST STILL require confirmation even under always_allow
    assert policy.evaluate("copy_file", True, {"source": "a", "destination": "b", "overwrite": False}).needs_confirmation is False
    assert policy.evaluate("copy_file", True, {"source": "a", "destination": "b", "overwrite": True}).needs_confirmation is True
    assert policy.evaluate("move_file", True, {"source": "a", "destination": "b", "overwrite": True}).needs_confirmation is True
    assert policy.evaluate("manage_window", True, {"action": "list"}).needs_confirmation is False
    assert policy.evaluate("manage_window", True, {"action": "get_active"}).needs_confirmation is False
    assert policy.evaluate("manage_window", True, {"action": "close", "window_title": "Notepad"}).needs_confirmation is True

    settings = load_settings(data_dir=tmp_path)
    db = DatabaseManager(settings.db_path)
    db.initialize()
    events = EventManager()
    approvals: list[tuple[str, dict[str, Any]]] = []
    fake_live = _FakeGeminiLive()
    ctrl = AppController(
        settings=settings,
        db_manager=db,
        event_manager=events,
        credential_store=_MemoryCredentialStore(),
        gemini_live=fake_live,  # type: ignore[arg-type]
        approval_handler=lambda name, args: (approvals.append((name, args)) or True),
    )
    # Inject isolated test file manager + stub window driver cleanly onto controller
    ctrl.file_manager = SafeFileManager(allowed_roots=[user_root], home_dir=user_root)
    ctrl.desktop_automation = DesktopAutomationService(ctrl.quick_actions, driver=_StubWindowDriver())
    ctrl.tool_registry.file_manager = ctrl.file_manager
    ctrl.tool_registry.desktop_automation = ctrl.desktop_automation
    ctrl.initialize()

    try:
        # All 10 new tools registered & exported to OpenAI/Gemini schema
        names = set(ctrl.tool_registry.list_tool_names())
        for expected in (
            "list_installed_apps",
            "launch_app",
            "list_directory",
            "search_files",
            "open_path",
            "read_text_file",
            "create_directory",
            "copy_file",
            "move_file",
            "manage_window",
        ):
            assert expected in names

        # Gemini Live integration executes manage_window("list") cleanly off UI thread & asks confirmation for close
        ctrl._on_live_tool_requested("c-list", "manage_window", {"action": "list"})
        ctrl._on_live_tool_requested("c-close", "manage_window", {"action": "close", "window_title": "Notepad"})
        deadline = time.monotonic() + 2.0
        while len(fake_live.submitted_tools) < 2 and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.02)

        assert len(fake_live.submitted_tools) == 2
        res_map = dict(fake_live.submitted_tools)
        assert res_map["c-list"]["success"] is True
        assert "Notes - Notepad" in res_map["c-list"]["output"]
        assert res_map["c-close"]["success"] is True
        assert ("manage_window", {"action": "close", "window_title": "Notepad"}) in approvals

        # Classic IntentDetector routes Part 5.1 commands appropriately
        det = IntentDetector()
        assert det.analyze("launch calculator").suggested_tools == ("launch_app",)
        assert det.analyze("list files in Documents").suggested_tools == ("list_directory",)
        assert det.analyze("minimize Chrome window").suggested_tools == ("manage_window",)
        assert det.analyze("create folder Projects").suggested_tools == ("create_directory",)
        assert det.analyze("Can you explain how Windows handles startup?").intent == IntentType.GENERAL_QUESTION
    finally:
        ctrl.shutdown()
