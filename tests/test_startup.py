"""Tests for ORBIT AI application import, window initialization, launch, and clean close."""

from __future__ import annotations

from PySide6.QtWidgets import QApplication

import main as orbit_main
from config.settings import AppSettings
from core.state import AppState


def test_application_initializes_launches_and_closes_cleanly(
    qapp: QApplication,
    isolated_settings: AppSettings,
) -> None:
    app, window, controller, guard = orbit_main.create_application(
        settings=isolated_settings,
        enforce_single_instance=False,
    )
    try:
        assert app is qapp
        assert controller.state == AppState.IDLE
        assert controller.db_manager.is_initialized is True
        assert "ORBIT AI" in window.windowTitle()

        window.show()
        qapp.processEvents()
        assert window.isVisible() is True

        # Verify window supports resize, minimize, maximize, and restore
        window.resize(1120, 700)
        qapp.processEvents()
        assert window.size().width() >= 1020
        assert window.size().height() >= 660

        window.showMaximized()
        qapp.processEvents()
        assert window.isMaximized() is True

        window.showMinimized()
        qapp.processEvents()
        assert window.isMinimized() is True

        window.showNormal()
        qapp.processEvents()

        # Verify all sidebar sections navigate cleanly
        for section in ("conversation", "activity", "integrations", "settings", "dashboard"):
            window.navigate_to(section)
            qapp.processEvents()

        # Verify voice input does not start when voice_input_enabled is False
        controller.update_settings({"voice_input_enabled": False})
        controller.request_voice_input()
        assert controller.state == AppState.IDLE
        controller.update_settings({"voice_input_enabled": True})

        # Verify command handling updates conversation and returns to IDLE
        handled = controller.submit_command("System check")
        assert handled is True
        assert controller.state == AppState.IDLE

        history = controller.db_manager.get_conversation_history(session_id=controller.session_id)
        assert len(history) == 2
        assert history[0]["role"] == "user"
        assert history[1]["role"] == "orbit"

        # Verify clean window close
        closed = window.close()
        qapp.processEvents()
        assert closed is True
    finally:
        guard.release()


def test_single_instance_guard_blocks_duplicate() -> None:
    from services.security_service import SingleInstanceGuard

    mutex_name = "Local\\ORBIT_AI_TEST_UNIQUE_MUTEX_01"
    first = SingleInstanceGuard(mutex_name=mutex_name)
    second = SingleInstanceGuard(mutex_name=mutex_name)
    try:
        assert first.acquire() is True
        assert second.acquire() is False
        assert second.already_running is True
    finally:
        second.release()
        first.release()
