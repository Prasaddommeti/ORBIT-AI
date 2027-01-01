"""Regression tests for ORBIT AI v0.5.2 automation fixes, states, and terminal execution."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from config.settings import APP_VERSION
from core.app_controller import AppController
from core.event_manager import EventManager
from core.state import AutomationState
from database.db_manager import DatabaseManager
from services.clipboard_service import WindowsClipboardService
from services.desktop_automation_service import (
    ActionStatus,
    DesktopAutomationService,
    Win32UIADriver,
    WindowSummary,
    _dispatch_inputs,
    _get_kernel32,
    _get_user32,
)
from services.permission_service import ToolPermissionPolicy, is_restricted_operation
from services.quick_actions_service import QuickActionsService
from services.terminal_project_service import TerminalProjectService
from services.tool_registry import ToolRegistry

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_v052_version_metadata() -> None:
    assert APP_VERSION == "0.5.3"
    iss = (REPO_ROOT / "packaging" / "installer.iss").read_text(encoding="utf-8")
    assert f"AppVersion={APP_VERSION}" in iss
    assert f"VersionInfoVersion={APP_VERSION}.0" in iss
    assert f"VersionInfoProductVersion={APP_VERSION}" in iss
    assert f"OutputBaseFilename=ORBIT-AI-Setup-{APP_VERSION}-win64" in iss
    stt = (REPO_ROOT / "services" / "speech_to_text.py").read_text(encoding="utf-8")
    assert f'User-Agent": "ORBIT-AI/{APP_VERSION}"' in stt


def test_automation_state_enum_values() -> None:
    assert [s.value for s in AutomationState] == ["IDLE", "EXECUTING", "SUCCESS", "FAILED"]


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 ctypes prototypes only apply on Windows")
def test_win32_ctypes_prototypes_configured() -> None:
    u = _get_user32()
    k = _get_kernel32()
    assert u.SendInput.argtypes is not None and len(u.SendInput.argtypes) == 3
    assert u.SetForegroundWindow.argtypes is not None and len(u.SetForegroundWindow.argtypes) == 1
    assert u.MapVirtualKeyW.argtypes is not None and len(u.MapVirtualKeyW.argtypes) == 2
    assert k.OpenProcess.argtypes is not None and len(k.OpenProcess.argtypes) == 3


def test_dispatch_inputs_raises_on_short_send() -> None:
    fake_u = MagicMock()
    fake_u.SendInput.return_value = 0
    with patch("services.desktop_automation_service._get_user32", return_value=fake_u):
        with pytest.raises(OSError, match="SendInput failed"):
            _dispatch_inputs(MagicMock(), 2, context="unit test")


def test_send_unicode_text_normalizes_newlines_tabs_and_surrogates() -> None:
    driver = Win32UIADriver()
    shortcuts: list[str] = []
    dispatched: list[int] = []

    def _fake_dispatch(arr: Any, count: int, context: str = "") -> int:
        # Record emitted UTF-16 code units from down event ki.wScan
        dispatched.append(int(arr[0].union.ki.wScan))
        return count

    with (
        patch.object(driver, "send_shortcut", side_effect=lambda k, **_: shortcuts.append(k)),
        patch("services.desktop_automation_service._dispatch_inputs", side_effect=_fake_dispatch),
    ):
        driver.send_unicode_text("A\r\nB\t🚀")

    assert shortcuts == ["enter", "tab"]
    # 'A' (0x41), 'B' (0x42), plus 2 UTF-16 surrogate code units for 🚀
    expected_rocket = [
        int.from_bytes("🚀".encode("utf-16-le")[0:2], "little"),
        int.from_bytes("🚀".encode("utf-16-le")[2:4], "little"),
    ]
    assert dispatched == [ord("A"), ord("B"), *expected_rocket]


def test_send_vk_event_populates_scan_code() -> None:
    fake_u = MagicMock()
    fake_u.MapVirtualKeyW.return_value = 0x1F  # 'S' scan code
    captured: list[int] = []

    def _fake_dispatch(arr: Any, count: int, context: str = "") -> int:
        captured.append(int(arr[0].union.ki.wScan))
        return count

    with (
        patch("services.desktop_automation_service._get_user32", return_value=fake_u),
        patch("services.desktop_automation_service._dispatch_inputs", side_effect=_fake_dispatch),
    ):
        Win32UIADriver._send_vk_event(ord("S"), is_up=False)

    fake_u.MapVirtualKeyW.assert_called_once_with(ord("S"), 0)
    assert captured == [0x1F]


def test_navigate_browser_does_not_false_match_ip_digits(tmp_path: Path) -> None:
    """For http://127.0.0.1:8000, title 'New Tab 1' must NOT verify navigation."""

    class _StubChromeDriver:
        def __init__(self, url_value: str, title_value: str) -> None:
            self.url_value = url_value
            self.title_value = title_value

        def list_windows(self) -> list[WindowSummary]:
            return [WindowSummary(handle=1, title=self.title_value, class_name="Chrome_WidgetWin_1", process_name="chrome.exe")]

        def focus_window(self, q: str) -> WindowSummary | None:
            return self.list_windows()[0]

        def get_active_window_title(self) -> str:
            return self.title_value

        def get_browser_url(self, window_query: str = "Chrome") -> str:
            return self.url_value

        def send_unicode_text(self, text: str) -> None:
            pass

        def send_shortcut(self, shortcut: str) -> None:
            pass

        def find_and_click(self, window_query: str, control_name: str, control_type: str = "") -> tuple[bool, str]:
            return True, "ok"

        def find_and_type(self, *args: Any, **kwargs: Any) -> tuple[bool, str]:
            return True, "ok"

        def inspect_window_texts(self, window_query: str) -> list[str]:
            return [self.title_value]

    qa = QuickActionsService(tmp_path / "shots", chrome_locator=lambda: "chrome.exe", process_launcher=lambda _c: None)
    states: list[str] = []

    # 1. Wrong page containing '1' -> MUST NOT falsely verify!
    svc_bad = DesktopAutomationService(qa, driver=_StubChromeDriver("https://example.com/1", "New Tab 1 - Google Chrome"))
    svc_bad.set_state_listener(lambda st, _d: states.append(st))
    assert svc_bad.automation_state == AutomationState.IDLE
    res_bad = svc_bad.navigate_browser("http://127.0.0.1:8000", use_chrome=True, timeout_sec=0.6)
    assert res_bad.details["website_loaded"] is False
    assert res_bad.resolved_status == ActionStatus.ACTION_SENT_NOT_VERIFIED
    assert res_bad.resolved_automation_state == AutomationState.FAILED
    assert svc_bad.automation_state == AutomationState.FAILED
    assert states[0] == "EXECUTING" and states[-1] == "FAILED"

    # 2. Matching observed URL in Chrome address bar -> VERIFIED & SUCCESS!
    svc_ok = DesktopAutomationService(qa, driver=_StubChromeDriver("http://127.0.0.1:8000/", "Local Server - Google Chrome"))
    res_ok = svc_ok.navigate_browser("http://127.0.0.1:8000", use_chrome=True, timeout_sec=0.6)
    assert res_ok.success is True
    assert res_ok.details["website_loaded"] is True
    assert res_ok.details["observed_url"] == "http://127.0.0.1:8000/"
    assert res_ok.resolved_status == ActionStatus.SUCCESS_VERIFIED
    assert res_ok.resolved_automation_state == AutomationState.SUCCESS
    assert svc_ok.automation_state == AutomationState.SUCCESS


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell execution test targets Windows")
def test_terminal_execute_command_output_error_timeout_and_safety(tmp_path: Path) -> None:
    tps = TerminalProjectService()
    assert tps.automation_state == AutomationState.IDLE

    # 1. Harmless file creation command + real stdout capture + verification
    target = tmp_path / "orbit_ps_unit.txt"
    cmd = (
        f"Set-Content -LiteralPath '{target}' -Value 'ORBIT_PS_VERIFIED' -Encoding UTF8; "
        f"Write-Output 'CREATED_OK'"
    )
    res = tps.execute_command(cmd, shell="powershell", cwd=str(tmp_path), timeout_sec=15.0)
    assert res.success is True
    assert res.resolved_automation_state == AutomationState.SUCCESS
    assert tps.automation_state == AutomationState.SUCCESS
    assert res.details["exit_code"] == 0
    assert "CREATED_OK" in res.details["stdout"]
    assert target.is_file()
    assert target.read_text(encoding="utf-8-sig").strip() == "ORBIT_PS_VERIFIED"

    # 2. Non-zero exit code -> FAILED with actual exit code & stderr/stdout
    bad = tps.execute_command("Write-Error 'SIMULATED_FAILURE'; exit 7", timeout_sec=15.0)
    assert bad.success is False
    assert bad.resolved_automation_state == AutomationState.FAILED
    assert bad.details["exit_code"] == 7
    assert "SIMULATED_FAILURE" in (bad.details["stderr"] + bad.details["stdout"])

    # 3. Timeout enforcement
    to_res = tps.execute_command("Start-Sleep -Seconds 10; Write-Output 'TOO_LATE'", timeout_sec=0.8)
    assert to_res.success is False
    assert to_res.details["timed_out"] is True
    assert to_res.resolved_automation_state == AutomationState.FAILED
    assert "timed out" in to_res.message.lower()

    # 4. Destructive command blocked before execution
    for dangerous in ("format C:", "diskpart", "shutdown /r /t 0", "reg delete HKLM\\Software\\Test"):
        blocked = tps.execute_command(dangerous, timeout_sec=5.0)
        assert blocked.success is False
        assert blocked.details["action_status"] == "PERMISSION_DENIED"
        assert blocked.resolved_automation_state == AutomationState.FAILED


def test_tool_registry_execute_command_is_restricted(tmp_path: Path) -> None:
    qa = QuickActionsService(tmp_path / "shots")
    db = DatabaseManager(tmp_path / "orbit.db")
    db.initialize()
    from services.memory_manager import MemoryManager

    reg = ToolRegistry(qa, MemoryManager(db), ToolPermissionPolicy(trusted_desktop_mode=True))
    assert "execute_command" in reg.list_tool_names()
    assert is_restricted_operation("execute_command", {"command": "Write-Output hi"}) is True
    dec = reg.evaluate_permission("execute_command", {"command": "Write-Output hi"})
    assert dec.allowed is True
    assert dec.needs_confirmation is True
    assert dec.restricted is True


def test_app_controller_local_routing_v052(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from config.settings import load_settings
    from services.security_service import CredentialStoreInterface

    class _NoopCred(CredentialStoreInterface):
        def get_secret(self, reference: str) -> str | None:
            return None

        def set_secret(self, reference: str, secret: str) -> bool:
            return True

        def delete_secret(self, reference: str) -> bool:
            return True

    monkeypatch.setenv("ORBIT_AI_DATA_DIR", str(tmp_path / "data"))
    settings = load_settings()
    db = DatabaseManager(settings.db_path)
    ctrl = AppController(
        settings=settings,
        db_manager=db,
        event_manager=EventManager(),
        credential_store=_NoopCred(),
        connectivity_checker=lambda: False,
    )
    try:
        assert ctrl._try_match_local_command("open notepad") == ("app_control", {"action": "launch", "app_name": "notepad"})
        assert ctrl._try_match_local_command("switch to notepad") == ("app_control", {"action": "activate", "app_name": "notepad"})
        assert ctrl._try_match_local_command("type HELLO in notepad") == (
            "desktop_interact",
            {"window_title": "Notepad", "action": "type", "control_name": "", "text": "HELLO", "press_enter": False},
        )
        assert ctrl._try_match_local_command("type text: HELLO") == (
            "desktop_interact",
            {"window_title": "", "action": "type", "control_name": "selected field", "text": "HELLO", "press_enter": False},
        )
        assert ctrl._try_match_local_command("run powershell command Write-Output hi") == (
            "execute_command",
            {"command": "Write-Output hi", "shell": "powershell"},
        )
        assert ctrl._try_match_local_command("execute command Get-Date") == (
            "execute_command",
            {"command": "Get-Date", "shell": "powershell"},
        )
    finally:
        ctrl.shutdown()


def test_clipboard_service_has_snapshot_methods_used_by_strategy4() -> None:
    cb = WindowsClipboardService()
    assert hasattr(cb, "save_clipboard_snapshot")
    assert hasattr(cb, "restore_clipboard_snapshot")
    assert hasattr(cb, "get_clipboard_text")
    src = (REPO_ROOT / "services" / "desktop_automation_service.py").read_text(encoding="utf-8")
    assert "cb.snapshot()" not in src
    assert "cb.restore(" not in src
    assert "cb.get_text()" not in src


def test_discover_project_directory_ignores_permission_error(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    proj = root / "SampleApp"
    proj.mkdir()
    (proj / "package.json").write_text('{"scripts":{"dev":"vite"}}', encoding="utf-8")
    blocked = root / "RestrictedJunction"
    blocked.mkdir()

    tps = TerminalProjectService(extra_search_roots=[root])
    orig_is_dir = Path.is_dir

    def _guarded_is_dir(self: Path) -> bool:
        if self.name == "RestrictedJunction":
            raise PermissionError("Access is denied")
        return orig_is_dir(self)

    with patch.object(Path, "is_dir", _guarded_is_dir):
        found = tps.discover_project_directory("SampleApp")
    assert found is not None and found.name == "SampleApp"


def test_window_matching_allows_chrome_tab_mentioning_orbit_ai() -> None:
    """Chrome tabs mentioning 'ORBIT AI' must not be ignored as ORBIT's own window."""
    driver = Win32UIADriver()
    chrome_orbit_tab = WindowSummary(
        handle=501,
        title="ORBIT AI Documentation - Google Chrome",
        class_name="Chrome_WidgetWin_1",
        pid=999999,
        process_name="chrome.exe",
        width=1280,
        height=720,
    )
    assert driver._window_matches_query(chrome_orbit_tab, "Chrome") > 0

    import os

    own_window = WindowSummary(
        handle=502,
        title="ORBIT AI",
        class_name="Qt6Window",
        pid=os.getpid(),
        process_name="python.exe",
        width=1280,
        height=720,
    )
    assert driver._window_matches_query(own_window, "Chrome") == 0
    assert driver._window_matches_query(own_window, "Notepad") == 0


def test_navigate_browser_ignores_electron_chrome_widgetwin(tmp_path: Path) -> None:
    """navigate_browser must not match Electron apps (Antigravity.exe) sharing Chrome_WidgetWin_1."""

    class _MixedDriver:
        def list_windows(self) -> list[WindowSummary]:
            return [
                WindowSummary(
                    handle=10,
                    title="Orbit AI v0.5.2 Upgrade - Antigravity",
                    class_name="Chrome_WidgetWin_1",
                    pid=100,
                    process_name="Antigravity.exe",
                ),
                WindowSummary(
                    handle=20,
                    title="Local Test - Google Chrome",
                    class_name="Chrome_WidgetWin_1",
                    pid=200,
                    process_name="chrome.exe",
                ),
            ]

        def focus_window(self, q: str) -> WindowSummary | None:
            return self.list_windows()[1]

        def get_active_window_title(self) -> str:
            return "Local Test - Google Chrome"

        def get_browser_url(self, window_query: str = "Chrome") -> str:
            return "127.0.0.1:8000"

        def send_unicode_text(self, text: str) -> None:
            pass

        def send_shortcut(self, shortcut: str) -> None:
            pass

        def find_and_click(self, *args: Any, **kwargs: Any) -> tuple[bool, str]:
            return True, "ok"

        def find_and_type(self, *args: Any, **kwargs: Any) -> tuple[bool, str]:
            return True, "ok"

        def inspect_window_texts(self, window_query: str) -> list[str]:
            return ["Local Test"]

    qa = QuickActionsService(tmp_path / "shots", chrome_locator=lambda: "chrome.exe", process_launcher=lambda _c: None)
    svc = DesktopAutomationService(qa, driver=_MixedDriver())
    res = svc.navigate_browser("http://127.0.0.1:8000", use_chrome=True, timeout_sec=1.0)
    assert res.success is True
    assert res.details["window_title"] == "Local Test - Google Chrome"
    assert res.resolved_status == ActionStatus.SUCCESS_VERIFIED
    assert res.resolved_automation_state == AutomationState.SUCCESS
