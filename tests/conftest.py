"""Shared pytest fixtures for ORBIT AI tests."""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

import pytest
from PySide6.QtWidgets import QApplication

from config.settings import AppSettings, load_settings
from services.logging_service import shutdown_logging


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    """Provide a single QApplication instance across the test suite."""
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


@pytest.fixture()
def isolated_settings(tmp_path: Path) -> Iterator[AppSettings]:
    """Provide isolated per-test AppSettings in a temporary directory."""
    settings = load_settings(data_dir=tmp_path / "orbit_test_data", create_dirs=True)
    yield settings
    shutdown_logging()
