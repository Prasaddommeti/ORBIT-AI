"""Part 2 tests for futuristic UI, AI core states, quick actions, and settings persistence."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

import main as orbit_main
from config.settings import AppSettings
from core.app_controller import AppController
from core.event_manager import EventManager
from core.state import AppState
from database.db_manager import DatabaseManager
from services.quick_actions_service import QuickActionsService, StartupPreferenceService


class _FakeStartupService(StartupPreferenceService):
    """In-memory stub so tests never modify the Windows host registry."""

    def __init__(self) -> None:
        self.calls: list[bool] = []

    def set_enabled(self, enabled: bool, launch_command: str | None = None) -> bool:
        self.calls.append(enabled)
        return True


def test_all_ai_core_visual_states_render(qapp: QApplication, isolated_settings: AppSettings) -> None:
    app, window, controller, guard = orbit_main.create_application(
        settings=isolated_settings,
        enforce_single_instance=False,
    )
    try:
        assert app is qapp
        assert not window.windowIcon().isNull()

        required_states = [
            AppState.IDLE,
            AppState.LISTENING,
            AppState.THINKING,
            AppState.EXECUTING,
            AppState.WAITING_FOR_APPROVAL,
            AppState.COMPLETED,
            AppState.ERROR,
        ]
        for state in required_states:
            controller.set_state(state)
            qapp.processEvents()
            assert window.ai_core.canvas.state == state
            pixmap = window.ai_core.grab()
            assert not pixmap.isNull()
    finally:
        window.close()
        guard.release()


def test_navigation_command_bar_and_conversation_clear(
    qapp: QApplication,
    isolated_settings: AppSettings,
) -> None:
    _app, window, controller, guard = orbit_main.create_application(
        settings=isolated_settings,
        enforce_single_instance=False,
    )
    try:
        # Verify every navigation item opens a distinct page
        seen_indices: set[int] = set()
        for section in ("dashboard", "conversation", "activity", "integrations", "settings"):
            window.navigate_to(section)
            qapp.processEvents()
            seen_indices.add(window.stack.currentIndex())
        assert len(seen_indices) == 5

        # Verify command bar placeholder, clear button, and simplified 2-button voice controls
        cmd = window.dashboard_command
        assert cmd.input_field.placeholderText() == "Ask ORBIT anything or give a desktop command..."
        assert cmd.start_talking_button.text() == "Start Talking"
        assert cmd.stop_button.text() == "Stop"
        for removed_attr in (
            "mic_button",
            "cancel_recording_button",
            "voice_mode_button",
            "wake_word_button",
            "stop_speaking_button",
            "cancel_ai_button",
        ):
            assert not hasattr(cmd, removed_attr)
        cmd.input_field.setText("Temporary draft")
        cmd.clear_button.click()
        assert cmd.input_field.text() == ""

        # Submit message, verify timestamps & persistence, then clear
        assert controller.submit_command("Test Part 2 message") is True
        qapp.processEvents()
        assert window.dashboard_conversation.message_count == 2
        assert window.full_conversation.message_count == 2

        removed = controller.clear_conversations()
        qapp.processEvents()
        assert removed == 2
        assert window.dashboard_conversation.message_count == 0
        assert window.full_conversation.message_count == 0
        assert controller.db_manager.get_conversation_history() == []
    finally:
        window.close()
        guard.release()


def test_settings_persistence_and_animation_toggle(
    qapp: QApplication,
    isolated_settings: AppSettings,
) -> None:
    fake_startup = _FakeStartupService()
    db1 = DatabaseManager(isolated_settings.db_path)
    ctrl1 = AppController(
        settings=isolated_settings,
        db_manager=db1,
        event_manager=EventManager(),
        startup_service=fake_startup,
    )
    ctrl1.initialize()

    from ui.main_window import MainWindow

    win1 = MainWindow(ctrl1)
    try:
        assert win1.ai_core.canvas.is_animating is True
        ctrl1.update_settings(
            {
                "theme": "midnight_cyan",
                "launch_on_startup": True,
                "sound_effects_enabled": False,
                "animations_enabled": False,
            }
        )
        qapp.processEvents()
        assert fake_startup.calls == [True]
        assert win1.ai_core.canvas.is_animating is False
    finally:
        win1.close()

    # Reload in a fresh controller to verify SQLite persistence
    db2 = DatabaseManager(isolated_settings.db_path)
    ctrl2 = AppController(
        settings=isolated_settings,
        db_manager=db2,
        event_manager=EventManager(),
        startup_service=_FakeStartupService(),
    )
    ctrl2.initialize()
    try:
        assert ctrl2.settings.theme == "midnight_cyan"
        assert ctrl2.settings.launch_on_startup is True
        assert ctrl2.settings.sound_effects_enabled is False
        assert ctrl2.settings.animations_enabled is False
    finally:
        ctrl2.shutdown()


def test_quick_actions_execution_and_system_health(
    qapp: QApplication,
    isolated_settings: AppSettings,
    tmp_path: Path,
) -> None:
    opened_urls: list[str] = []
    opened_folders: list[Path] = []
    launched_cmds: list[list[str]] = []

    def _fake_grab(dest: Path) -> bool:
        img = QImage(32, 32, QImage.Format.Format_ARGB32)
        img.fill(0xFF080D18)
        return img.save(str(dest), "PNG")

    qa = QuickActionsService(
        screenshots_dir=tmp_path / "shots",
        url_opener=lambda url: opened_urls.append(url.toString()) or True,
        explorer_launcher=lambda p: opened_folders.append(p),
        process_launcher=lambda cmd: launched_cmds.append(cmd),
        screenshot_grabber=_fake_grab,
    )
    qa._find_vscode_executable = lambda: "Code.exe"  # type: ignore[method-assign]

    db = DatabaseManager(isolated_settings.db_path)
    ctrl = AppController(
        settings=isolated_settings,
        db_manager=db,
        event_manager=EventManager(),
        quick_actions=qa,
        startup_service=_FakeStartupService(),
    )
    ctrl.initialize()
    try:
        r_browser = ctrl.execute_quick_action("open_browser")
        assert r_browser.success is True
        assert opened_urls == ["https://www.google.com"]

        r_explorer = ctrl.execute_quick_action("open_explorer")
        assert r_explorer.success is True
        assert len(opened_folders) == 1

        r_vscode = ctrl.execute_quick_action("open_vscode")
        assert r_vscode.success is True
        assert launched_cmds == [["Code.exe"]]

        r_shot = ctrl.execute_quick_action("take_screenshot")
        assert r_shot.success is True
        assert r_shot.data is not None
        assert Path(r_shot.data["path"]).exists()

        r_info = ctrl.execute_quick_action("system_info")
        assert r_info.success is True
        assert r_info.data is not None
        assert r_info.data["cpu_cores"] >= 1
        assert r_info.data["ram_total_gb"] > 0
        assert ctrl.state == AppState.COMPLETED
    finally:
        ctrl.shutdown()
