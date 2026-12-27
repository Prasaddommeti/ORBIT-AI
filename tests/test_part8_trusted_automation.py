"""Automated verification tests for ORBIT AI Part 8: Trusted Automation Mode & Permission Simplification."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QPushButton

from config.settings import load_settings
from core.app_controller import AppController
from core.event_manager import EventManager
from database.db_manager import DatabaseManager
from services.desktop_automation_service import DesktopAutomationService, WindowSummary
from services.permission_service import (
    TRUSTED_AUTOMATION_TOOLS,
    ToolPermissionPolicy,
    is_restricted_operation,
)
from services.quick_actions_service import QuickActionResult, QuickActionsService
from services.security_service import CredentialStoreInterface
from services.terminal_project_service import TerminalActionResult, TerminalProjectService
from services.windows_control_service import AppDiscoveryLauncher, AppEntry, ControlActionResult, SafeFileManager
from ui.main_window import MainWindow


class _StubCredStore(CredentialStoreInterface):
    def get_secret(self, reference: str) -> str | None:
        return None

    def set_secret(self, reference: str, secret: str) -> bool:
        return True

    def delete_secret(self, reference: str) -> bool:
        return True


class _FakeQuickActions(QuickActionsService):
    def __init__(self, tmp_path: Path) -> None:
        super().__init__(screenshots_dir=tmp_path / "shots")

    def open_chrome(self, url: str = "") -> QuickActionResult:
        return QuickActionResult(True, "open_chrome", f"Opened Chrome {url}".strip())

    def open_browser(self, url: str = "https://www.google.com") -> QuickActionResult:
        return QuickActionResult(True, "open_browser", f"Opened browser at {url}")

    def open_file_explorer(self) -> QuickActionResult:
        return QuickActionResult(True, "open_file_explorer", "Opened File Explorer.")

    def take_screenshot(self) -> QuickActionResult:
        shot = self.screenshots_dir / "shot.png"
        shot.parent.mkdir(parents=True, exist_ok=True)
        shot.write_bytes(b"PNG")
        return QuickActionResult(True, "take_screenshot", f"Saved screenshot to {shot}.")


class _FakeDesktopDriver:
    def __init__(self) -> None:
        self.windows = [
            WindowSummary(handle=101, title="ORBIT-AI - Antigravity", class_name="Chrome_WidgetWin_1", process_name="Antigravity.exe"),
            WindowSummary(handle=202, title="New Tab - Google Chrome", class_name="Chrome_WidgetWin_1", process_name="chrome.exe"),
        ]
        self.active = "New Tab - Google Chrome"

    def list_windows(self) -> list[WindowSummary]:
        return list(self.windows)

    def focus_window(self, title_query: str) -> WindowSummary | None:
        for w in self.windows:
            if title_query.lower() in w.title.lower():
                self.active = w.title
                return w
        return None

    def get_active_window_title(self) -> str:
        return self.active

    def get_focused_element_info(self, window_query: str = "") -> dict[str, Any]:
        return {"found": True, "window_title": self.active, "name": "Prompt Box", "control_type": "EditControl"}

    def navigate_browser(self, url: str, target_window: str = "Chrome", new_tab: bool = False, **_kw) -> tuple[bool, str, dict[str, Any]]:
        self.active = f"{url} - Google Chrome"
        return True, f"Opened {url} in Chrome.", {"verified": True, "action_status": "SUCCESS_VERIFIED", "url": url}

    def browser_tab_action(self, action: str, **_kw) -> tuple[bool, str, dict[str, Any]]:
        return True, f"Completed tab action: {action}", {"verified": True, "action_status": "SUCCESS_VERIFIED"}

    def scroll_container(self, window_query: str = "", direction: str = "down", **_kw) -> tuple[bool, str, dict[str, Any]]:
        return True, f"Scrolled {direction}.", {"verified": True, "action_status": "SUCCESS_VERIFIED"}

    def find_and_click(self, window_query: str, control_name: str, **_kw) -> tuple[bool, str]:
        return True, f"Clicked {control_name}."

    def find_and_type(self, window_query: str, text: str, **_kw) -> tuple[bool, str]:
        return True, f"Typed {text}."


class _FakeAppLauncher(AppDiscoveryLauncher):
    def __init__(self) -> None:
        super().__init__()

    def launch(self, app_name: str) -> ControlActionResult:
        return ControlActionResult(True, "launch_app", f"Launched {app_name}.", {"app": app_name, "action_status": "SUCCESS_VERIFIED"})

    def activate_or_launch(self, app_name: str) -> ControlActionResult:
        return ControlActionResult(True, "app_control", f"Activated {app_name}.", {"app": app_name, "action_status": "SUCCESS_VERIFIED"})


class _FakeTerminalProject(TerminalProjectService):
    def __init__(self, tmp_path: Path) -> None:
        super().__init__(file_manager=SafeFileManager(allowed_roots=[tmp_path]))
        self.ran: list[str] = []

    def run_project(self, project_name: str, wait_sec: float = 12.0) -> TerminalActionResult:
        self.ran.append(project_name)
        return TerminalActionResult(
            True,
            "run_project",
            f"Started {project_name} at http://localhost:5173.",
            {"project_name": project_name, "url": "http://localhost:5173", "action_status": "SUCCESS_VERIFIED"},
        )


def _build_controller(tmp_path: Path, approval_fn: Any = None) -> tuple[AppController, list[str]]:
    QApplication.instance() or QApplication([])
    settings = load_settings(data_dir=tmp_path)
    db = DatabaseManager(settings.db_path)
    db.initialize()
    prompts: list[str] = []

    def _default_handler(tool_name: str, _args: dict[str, Any]) -> bool:
        prompts.append(tool_name)
        return approval_fn(tool_name, _args) if approval_fn is not None else False

    drv = _FakeDesktopDriver()
    qa = _FakeQuickActions(tmp_path)
    desktop = DesktopAutomationService(quick_actions=qa, driver=drv)
    desktop._driver_factory = lambda: drv  # type: ignore[method-assign]
    ctrl = AppController(
        settings=settings,
        db_manager=db,
        event_manager=EventManager(),
        credential_store=_StubCredStore(),
        quick_actions=qa,
        desktop_automation=desktop,
    )
    ctrl.tool_registry.desktop_automation = desktop
    ctrl.tool_registry.app_launcher = _FakeAppLauncher()
    ctrl.tool_registry.file_manager = SafeFileManager(allowed_roots=[tmp_path])
    ctrl.tool_registry.terminal_project = _FakeTerminalProject(tmp_path)
    ctrl.set_approval_handler(_default_handler)
    ctrl.initialize()
    return ctrl, prompts


def test_part8_ordinary_desktop_commands_run_without_prompts(tmp_path: Path) -> None:
    ctrl, prompts = _build_controller(tmp_path)
    try:
        assert ctrl.settings.trusted_desktop_mode is True

        commands = [
            "Open Chrome",
            "Open YouTube",
            "Open Antigravity",
            "Search Google for Prasad Dommeti",
            "Open a new Chrome tab",
            "Refresh page",
            "Scroll down",
            "Click Recents",
            "Type Hello ORBIT into the selected field",
            "Take a screenshot",
            "Which application is currently active",
            "Run QuickFixe project",
        ]
        for cmd in commands:
            assert ctrl.submit_command(cmd) is True

        # Ordinary automation MUST execute cleanly with zero confirmation dialogs
        assert prompts == []

        # Additional trusted automation tools evaluate cleanly with grant_source="trusted_mode"
        proj_dir = tmp_path / "QuickFixe"
        proj_dir.mkdir()
        for tool_name, args in (
            ("open_path", {"path": str(proj_dir)}),
            ("prepare_email_draft", {"recipient": "a@example.com", "body": "Hi"}),
            ("whatsapp_prepare_message", {"contact_name": "Rashmi", "message": "Hi"}),
            ("youtube_control", {"action": "play_song", "query": "Believer"}),
            ("open_terminal", {"directory": str(proj_dir)}),
            ("keyboard_action", {"shortcut": "ctrl+v"}),
            ("clipboard_action", {"action": "paste", "window_title": "Antigravity", "text": "hello"}),
            ("manage_window", {"action": "focus", "window_title": "Chrome"}),
        ):
            dec = ctrl.tool_registry.evaluate_permission(tool_name, arguments=args)
            assert dec.allowed is True
            assert dec.needs_confirmation is False
            assert dec.restricted is False
    finally:
        ctrl.shutdown()


def test_part8_protected_actions_still_require_explicit_confirmation() -> None:
    policy = ToolPermissionPolicy(trusted_desktop_mode=True)
    assert len(TRUSTED_AUTOMATION_TOOLS) >= 20

    # Protected tools & consequential operations MUST NEVER bypass confirmation
    protected_cases: list[tuple[str, dict[str, Any]]] = [
        ("send_email", {"recipient": "user@example.com", "body": "Hello"}),
        ("whatsapp_send_message", {"contact_name": "Rashmi", "message": "Hello"}),
        ("send_message", {"target": "user", "text": "hi"}),
        ("save_memory", {"content": "My name is Prasad", "category": "profile"}),
        ("delete_file", {"path": "C:/temp/a.txt"}),
        ("delete_folder", {"path": "C:/temp/folder"}),
        ("install_software", {"name": "tool"}),
        ("change_security_settings", {"setting": "uac"}),
        ("git_commit", {"message": "test"}),
        ("git_push", {"remote": "origin"}),
        ("execute_command", {"command": "whoami"}),
        ("run_shell", {"command": "dir"}),
        ("copy_file", {"source": "a", "destination": "b", "overwrite": True}),
        ("move_file", {"source": "a", "destination": "b", "overwrite": True}),
        ("manage_window", {"action": "close", "window_title": "Chrome"}),
        ("keyboard_action", {"shortcut": "alt+f4"}),
        ("desktop_interact", {"window_title": "Chrome", "action": "type", "text": "hi", "press_enter": True}),
        ("clipboard_action", {"action": "paste", "window_title": "Chrome", "text": "hi", "auto_submit": True}),
    ]
    for tool_name, args in protected_cases:
        assert is_restricted_operation(tool_name, args) is True, f"{tool_name} {args} must be restricted"

    for known_protected, args in (
        ("send_email", {"recipient": "a@b.com"}),
        ("whatsapp_send_message", {"contact_name": "Rashmi"}),
        ("save_memory", {"content": "Name"}),
        ("copy_file", {"source": "a", "destination": "b", "overwrite": True}),
        ("manage_window", {"action": "close", "window_title": "Chrome"}),
        ("keyboard_action", {"shortcut": "alt+f4"}),
        ("desktop_interact", {"window_title": "Chrome", "action": "type", "text": "hi", "press_enter": True}),
        ("clipboard_action", {"action": "paste", "window_title": "Chrome", "text": "hi", "auto_submit": True}),
    ):
        dec = policy.evaluate(known_protected, known_tool=True, arguments=args)
        assert dec.allowed is True
        assert dec.needs_confirmation is True
        assert dec.restricted is True

    # Consequential UI clicks (payments, submit, delete, install, publish, commit, push, security)
    for label in (
        "Pay Now",
        "Place Order",
        "Checkout",
        "Purchase",
        "Buy Now",
        "Submit",
        "Publish",
        "Delete",
        "Install",
        "Commit",
        "Push",
        "Share",
        "Windows Defender",
        "Send OTP",
        "Continue",
    ):
        dec = policy.evaluate(
            "desktop_interact",
            known_tool=True,
            arguments={"window_title": "Chrome", "action": "click", "control_name": label},
        )
        assert dec.restricted is True
        assert dec.needs_confirmation is True

    # Permission validation still blocks unknown tools and explicit deny policies
    assert policy.evaluate("unlisted_tool", known_tool=False).allowed is False
    policy.set_policy("take_screenshot", "deny")
    assert policy.evaluate("take_screenshot", known_tool=True).allowed is False


def test_part8_trusted_mode_persistence_migration_and_disable_toggle(tmp_path: Path) -> None:
    # Simulate an existing pre-Part-8 SQLite database that previously persisted trusted_desktop_mode="false"
    settings0 = load_settings(data_dir=tmp_path)
    db0 = DatabaseManager(settings0.db_path)
    db0.initialize()
    db0.set_setting("trusted_desktop_mode", "false")

    # 1. First launch under Part 8 upgrades cleanly to Trusted Automation Mode once
    ctrl1, prompts1 = _build_controller(tmp_path)
    try:
        assert ctrl1.settings.trusted_desktop_mode is True
        assert ctrl1.db_manager.get_setting("trusted_automation_migrated_v8") == "true"
        assert ctrl1.tool_registry.evaluate_permission("open_chrome").needs_confirmation is False

        # 2. Disable via voice/text command -> prompts return & stay persisted as "false"
        assert ctrl1.submit_command("Disable trusted automation mode") is True
        assert ctrl1.settings.trusted_desktop_mode is False
        assert ctrl1.db_manager.get_setting("trusted_desktop_mode") == "false"
        assert ctrl1.tool_registry.evaluate_permission("open_chrome").needs_confirmation is True

        # Declining approval when Trusted Mode is disabled blocks execution cleanly
        assert ctrl1.submit_command("Open Chrome") is True
        assert prompts1 == ["open_chrome"]
    finally:
        ctrl1.shutdown()

    # 3. Restart -> disabled preference MUST persist without getting overwritten back to True
    ctrl2, prompts2 = _build_controller(tmp_path)
    try:
        assert ctrl2.settings.trusted_desktop_mode is False
        assert ctrl2.tool_registry.evaluate_permission("open_chrome").needs_confirmation is True
        assert ctrl2.tool_registry.evaluate_permission("desktop_interact", {"action": "navigate", "url": "https://youtube.com"}).needs_confirmation is True

        # 4. Re-enable cleanly via command -> persists True across restart
        assert ctrl2.submit_command("Enable trusted automation mode") is True
        assert ctrl2.settings.trusted_desktop_mode is True
        assert ctrl2.tool_registry.evaluate_permission("desktop_interact", {"action": "navigate", "url": "https://youtube.com"}).needs_confirmation is False
    finally:
        ctrl2.shutdown()

    ctrl3, _ = _build_controller(tmp_path)
    try:
        assert ctrl3.settings.trusted_desktop_mode is True
        assert prompts2 == []
    finally:
        ctrl3.shutdown()


def test_part8_main_ui_stays_minimal_and_settings_simplified(tmp_path: Path) -> None:
    ctrl, _ = _build_controller(tmp_path)
    win = MainWindow(controller=ctrl)
    try:
        cmd_btns = sorted([b.text().strip() for b in win.dashboard_command.findChildren(QPushButton) if b.text().strip()])
        conv_btns = sorted([b.text().strip() for b in win.dashboard_conversation.findChildren(QPushButton) if b.text().strip()])
        assert cmd_btns == ["Clear", "Send", "Start Talking", "Stop"]
        assert conv_btns == ["Clear Chat", "Copy Last", "New Chat", "↓ Scroll to Bottom"]
        assert win.settings_page.trusted_mode_checkbox.isChecked() is True
        assert win.settings_page._tool_policy_combos == {}

        # Disabling via Settings checkbox persists to DB
        win.settings_page.trusted_mode_checkbox.setChecked(False)
        assert ctrl.settings.trusted_desktop_mode is False
        assert ctrl.db_manager.get_setting("trusted_desktop_mode") == "false"
    finally:
        ctrl.shutdown()
        win.close()
