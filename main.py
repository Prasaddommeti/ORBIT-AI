"""Application entry point for ORBIT AI Windows desktop assistant."""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication, QMessageBox

from config.settings import AppSettings, load_settings
from core.app_controller import AppController
from core.event_manager import EventManager
from database.db_manager import DatabaseManager
from services.logging_service import (
    get_logger,
    initialize_logging,
    install_exception_hook,
    shutdown_logging,
)
from services.security_service import SingleInstanceGuard
from ui.main_window import MainWindow


def create_application(
    settings: AppSettings | None = None,
    enforce_single_instance: bool | None = None,
) -> tuple[QApplication, MainWindow, AppController, SingleInstanceGuard]:
    """Build and initialize ORBIT AI application components without entering the event loop."""
    resolved_settings = settings or load_settings()
    initialize_logging(resolved_settings.log_file, resolved_settings.log_level)
    logger = get_logger("main")
    logger.info("Starting %s v%s...", resolved_settings.app_name, resolved_settings.version)

    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)
    app.setApplicationName(resolved_settings.app_name)
    app.setApplicationVersion(resolved_settings.version)
    app.setQuitOnLastWindowClosed(True)

    guard = SingleInstanceGuard()
    should_check_instance = (
        resolved_settings.single_instance_enabled
        if enforce_single_instance is None
        else enforce_single_instance
    )
    if should_check_instance and not guard.acquire():
        logger.warning("Duplicate ORBIT AI instance detected; aborting secondary launch.")
        raise RuntimeError("ORBIT AI is already running.")

    events = EventManager()
    db_manager = DatabaseManager(resolved_settings.db_path)
    controller = AppController(
        settings=resolved_settings,
        db_manager=db_manager,
        event_manager=events,
    )
    install_exception_hook(on_unhandled=controller.report_unhandled_error)

    assets_dir = Path(__file__).resolve().parent / "assets"
    window = MainWindow(controller=controller, assets_dir=assets_dir)

    app.aboutToQuit.connect(controller.shutdown)
    app.aboutToQuit.connect(guard.release)

    controller.initialize()
    return app, window, controller, guard


def main() -> int:
    """Launch ORBIT AI as a visible Windows desktop application."""
    guard: SingleInstanceGuard | None = None
    try:
        app, window, _controller, guard = create_application()
    except RuntimeError as exc:
        qt_app = QApplication.instance() or QApplication(sys.argv)
        QMessageBox.information(None, "ORBIT AI", str(exc))
        shutdown_logging()
        return 0
    except Exception as exc:
        qt_app = QApplication.instance() or QApplication(sys.argv)
        QMessageBox.critical(None, "ORBIT AI Startup Error", f"Failed to start ORBIT AI:\n{exc}")
        shutdown_logging()
        return 1

    window.show()
    window.raise_()
    window.activateWindow()

    try:
        return app.exec()
    finally:
        if guard is not None:
            guard.release()
        shutdown_logging()


if __name__ == "__main__":
    sys.exit(main())
